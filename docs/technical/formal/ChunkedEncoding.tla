--------------------------- MODULE ChunkedEncoding ---------------------------
(***************************************************************************)
(* Chunked encoding, its merge lock, worker deaths and HLS dispatch for    *)
(* one media and one chunked profile, as files/tasks/encoding.py and       *)
(* files/models.py implement them.                                         *)
(* docs/technical/statecharts/chunked-encoding.md explains the protocol,   *)
(* the abstractions and how to run TLC.                                    *)
(*                                                                         *)
(* Actors are tuples <<kind, group, chunk>> so TLC compares like with like: *)
(*   <<"task", g, i>>  the encode_media task of chunk i of group g, which   *)
(*                     merges the group when its chunk completes it        *)
(*   <<"rec", 0, 0>>   recover_stalled_chunk_groups                        *)
(*   <<"crs", 0, 0>>   check_running_states                                *)
(* A hard kill (SIGKILL, OOM, a stop timeout) runs no finally block and     *)
(* Celery does not redeliver the acked task, so the actor stops where it   *)
(* is and a lock it holds stays until its TTL.                             *)
(***************************************************************************)
EXTENDS Naturals, Sequences, FiniteSets

CONSTANTS
    NChunks,             \* chunks in a group
    MaxCrashes,          \* hard kills over the whole run; nothing is fair about them
    MaxSigterms,         \* warm shutdowns that stop a merge's concat (ffmpeg exits 255)
    MaxOtherHlsTriggers, \* create_hls runs sent when another h264 profile publishes
    HlsWorkers,          \* workers that run create_hls at the same time
    CrashBeforeRunning,  \* a kill may land between the early ack and the first 'running' save
    LiveExpiry,          \* a lock may lapse under a live holder (eviction, a holder past its TTL)
    FixRetryableMerge,   \* the merge a chunk save starts leaves a retryable failure to recovery
    FixHlsFollowUp,      \* a contended create_hls schedules a follow-up check
    FixHlsFreshRead      \* create_hls lists the renditions after it takes its lock

ASSUME NChunks \in Nat \ {0} /\ MaxCrashes \in Nat /\ MaxSigterms \in Nat
ASSUME MaxOtherHlsTriggers \in Nat /\ HlsWorkers \in Nat \ {0}

Gens == 0..MaxCrashes            \* a rebuilt group needs a killed encode, so this bounds groups
Chunks == 1..NChunks
Rows == Gens \X Chunks
Task(r) == <<"task", r[1], r[2]>>
Rec == <<"rec", 0, 0>>
Crs == <<"crs", 0, 0>>
Tasks == {Task(r) : r \in Rows}
Finalizers == Tasks \cup {Rec}
Actors == Finalizers \cup {Crs}
Nobody == <<"none", 0, 0>>
NoLock == [holder |-> Nobody, alive |-> FALSE]
Workers == 1..HlsWorkers
NoHlsLock == [holder |-> 0, alive |-> FALSE]
RowOf(a) == <<a[2], a[3]>>

\* Program counters. A finalizer runs finalize_chunk_group:
\*   f_acq      chunk_finalisation_cache.add(lock_key, token, timeout=CELERY_SOFT_TIME_LIMIT)
\*   f_check    _published_encoding_of_group, then _encoded_chunks_when_complete
\*   f_merge    the concat in _merge_chunks
\*   f_publish  encoding.save() of the merged row, which sends create_hls
\*   f_retire   _retire_superseded_encodings
\*   f_relget   finally: cache.get(lock_key) == token ...
\*   f_reldel   ... cache.delete(lock_key)
\*   f_out      the exception, if any, reaches EncodingTask.on_failure
TaskPcs == {"none", "queued", "acked", "encoding", "done", "dead"}
FinalizePcs == {"f_acq", "f_check", "f_merge", "f_publish", "f_retire", "f_relget", "f_reldel", "f_out"}
CrsPcs == {"idle", "c_act", "c_relget", "c_reldel"}
HlsPcs == {"idle", "h_start", "h_acq", "h_setpend", "h_gen", "h_fence", "h_publish", "h_relget", "h_reldel", "h_pend"}
RowStates == {"absent", "pending", "running", "success", "fail", "gone"}

VARIABLES
    row,        \* row[r]: status of chunk row r ("absent" before chunkize, "gone" once deleted)
    pc,         \* pc[a]: program counter of actor a
    fg,         \* fg[a]: the group finalizer a works on
    failing,    \* failing[a]: a merge exception will reach on_failure (unfixed path)
    lock,       \* chunk_finalize_lock_key(media, profile)
    merged,     \* groups whose merged row exists, in pk order
    pubs,       \* pubs[g]: merged rows ever published for group g
    torn,       \* torn[g]: check_running_states deleted group g's rows
    pubTorn,    \* a group was published after it was torn down
    gen,        \* newest group
    chunkize,   \* a chunkize_media task for a rebuild is queued
    lostEncode, \* a chunkize_media task was killed, so its rebuild never happens
    crashes,
    sigterms,
    rendition,  \* version of the set of published h264 renditions
    hls,        \* version that media.hls_file points at
    hlock,      \* create_hls_lock_<uid>
    pending,    \* create_hls_pending_<uid>
    hq,         \* queued create_hls runs
    fq,         \* queued create_hls follow-up checks
    hw,         \* hw[w]: the create_hls run on worker w
    otherLeft,
    hlsCrashes

vars == <<row, pc, fg, failing, lock, merged, pubs, torn, pubTorn, gen, chunkize, lostEncode,
          crashes, sigterms, rendition, hls, hlock, pending, hq, fq, hw, otherLeft, hlsCrashes>>
encodeVars == <<row, pc, fg, failing, lock, merged, pubs, torn, pubTorn, gen, chunkize, lostEncode, sigterms>>
hlsVars == <<rendition, hls, hlock, pending, hq, fq, hw, otherLeft, hlsCrashes>>

IdleRun == [pc |-> "idle", follow |-> FALSE, snap |-> 0, rel |-> FALSE]

-----------------------------------------------------------------------------
GroupRows(g) == {g} \X Chunks
Complete(g) == \A i \in Chunks : row[<<g, i>>] = "success"
Active(r) == row[r] \in {"pending", "running"}            \* holds a MAX_USER_CONCURRENT_ENCODES slot
Heartbeat(r) == row[r] = "running" /\ pc[Task(r)] = "encoding"
Stale(r) == row[r] = "running" /\ pc[Task(r)] = "dead"    \* silent past RUNNING_STATE_STALE
PublishedAt(g) == {k \in 1..Len(merged) : merged[k] = g}
AwaitsMerge(g) == Complete(g) /\ \A r \in Rows : ~Active(r) \* chunk_groups_awaiting_merge
After(a) == IF a = Rec THEN "idle" ELSE "done"
Holds(a) == lock.holder = a /\ lock.alive
Release(a) == IF lock.holder = a THEN [lock EXCEPT !.alive = FALSE] ELSE lock

\* Delete every row with a smaller pk than the merged row at position k of group g.
Retire(g, k) ==
    /\ merged' = SubSeq(merged, k, Len(merged))
    /\ row' = [r \in Rows |-> IF r[1] <= g /\ row[r] # "absent" THEN "gone" ELSE row[r]]

\* EncodingTask.on_failure marks the chunk failed, and _finalize_failed_chunk_group deletes the
\* group once none of its chunks is active, leaving a failed aggregate that holds no slot.
FailGroup(a) ==
    LET g == fg[a]
        failed == [row EXCEPT ![RowOf(a)] = "fail"]
    IN row' = IF \A i \in Chunks : failed[<<g, i>>] \notin {"pending", "running"}
              THEN [r \in Rows |-> IF r[1] = g THEN "gone" ELSE failed[r]]
              ELSE failed

-----------------------------------------------------------------------------
Init ==
    /\ row = [r \in Rows |-> IF r[1] = 0 THEN "pending" ELSE "absent"]
    /\ pc = [a \in Actors |-> CASE a = Rec -> "idle"
                                [] a = Crs -> "idle"
                                [] OTHER -> IF a[2] = 0 THEN "queued" ELSE "none"]
    /\ fg = [a \in Actors |-> a[2]]
    /\ failing = [a \in Actors |-> FALSE]
    /\ lock = NoLock
    /\ merged = <<>>
    /\ pubs = [g \in Gens |-> 0]
    /\ torn = [g \in Gens |-> FALSE]
    /\ pubTorn = FALSE
    /\ gen = 0
    /\ chunkize = FALSE
    /\ lostEncode = FALSE
    /\ crashes = 0
    /\ sigterms = 0
    /\ rendition = 0
    /\ hls = 0
    /\ hlock = NoHlsLock
    /\ pending = FALSE
    /\ hq = 0
    /\ fq = 0
    /\ hw = [w \in Workers |-> IdleRun]
    /\ otherLeft = MaxOtherHlsTriggers
    /\ hlsCrashes = 0

-----------------------------------------------------------------------------
(* encode_media for one chunk *)

\* A worker takes the message and Celery acks it. A row deleted meanwhile is skipped.
TaskStart(r) ==
    /\ pc[Task(r)] = "queued"
    /\ CASE row[r] = "gone" -> pc' = [pc EXCEPT ![Task(r)] = "done"] /\ UNCHANGED row
         [] CrashBeforeRunning -> pc' = [pc EXCEPT ![Task(r)] = "acked"] /\ UNCHANGED row
         [] OTHER -> /\ row' = [row EXCEPT ![r] = "running"]
                     /\ pc' = [pc EXCEPT ![Task(r)] = "encoding"]
    /\ UNCHANGED <<fg, failing, lock, merged, pubs, torn, pubTorn, gen, chunkize, lostEncode, crashes, sigterms>>
    /\ UNCHANGED hlsVars

TaskRunning(r) ==
    /\ pc[Task(r)] = "acked"
    /\ IF row[r] = "gone"
          THEN pc' = [pc EXCEPT ![Task(r)] = "done"] /\ UNCHANGED row
          ELSE row' = [row EXCEPT ![r] = "running"] /\ pc' = [pc EXCEPT ![Task(r)] = "encoding"]
    /\ UNCHANGED <<fg, failing, lock, merged, pubs, torn, pubTorn, gen, chunkize, lostEncode, crashes, sigterms>>
    /\ UNCHANGED hlsVars

\* ffmpeg finishes, the chunk is saved as success, and that save merges a complete group.
TaskEncoded(r) ==
    /\ pc[Task(r)] = "encoding"
    /\ row[r] = "running"
    /\ row' = [row EXCEPT ![r] = "success"]
    /\ pc' = [pc EXCEPT ![Task(r)] =
                IF \A i \in Chunks : row'[<<r[1], i>>] = "success" THEN "f_acq" ELSE "done"]
    /\ UNCHANGED <<fg, failing, lock, merged, pubs, torn, pubTorn, gen, chunkize, lostEncode, crashes, sigterms>>
    /\ UNCHANGED hlsVars

-----------------------------------------------------------------------------
(* finalize_chunk_group, run by the task of a completing chunk or by recovery *)

FAcq(a) ==
    /\ pc[a] = "f_acq"
    /\ IF lock = NoLock
          THEN lock' = [holder |-> a, alive |-> TRUE] /\ pc' = [pc EXCEPT ![a] = "f_check"]
          ELSE pc' = [pc EXCEPT ![a] = After(a)] /\ UNCHANGED lock
    /\ UNCHANGED <<row, fg, failing, merged, pubs, torn, pubTorn, gen, chunkize, lostEncode, crashes, sigterms>>
    /\ UNCHANGED hlsVars

FCheck(a) ==
    LET g == fg[a] IN
    /\ pc[a] = "f_check"
    /\ CASE PublishedAt(g) # {} ->
                 \* published before its cleanup ran: finish the cleanup, never merge again
                 /\ \E k \in PublishedAt(g) : Retire(g, k)
                 /\ pc' = [pc EXCEPT ![a] = "f_relget"]
         [] ~Complete(g) ->
                 /\ pc' = [pc EXCEPT ![a] = "f_relget"]
                 /\ UNCHANGED <<row, merged>>
         [] OTHER ->
                 /\ pc' = [pc EXCEPT ![a] = "f_merge"]
                 /\ UNCHANGED <<row, merged>>
    /\ UNCHANGED <<fg, failing, lock, pubs, torn, pubTorn, gen, chunkize, lostEncode, crashes, sigterms>>
    /\ UNCHANGED hlsVars

\* The concat either produces the full rendition or a warm shutdown stops it, which
\* _merge_rejection_reason reports as the retryable "concat_failed".
FMerge(a) ==
    /\ pc[a] = "f_merge"
    /\ \/ /\ pc' = [pc EXCEPT ![a] = "f_publish"]
          /\ UNCHANGED <<failing, sigterms>>
       \/ /\ sigterms < MaxSigterms
          /\ sigterms' = sigterms + 1
          /\ pc' = [pc EXCEPT ![a] = "f_relget"]
          /\ failing' = [failing EXCEPT ![a] = a # Rec /\ ~FixRetryableMerge]
    /\ UNCHANGED <<row, fg, lock, merged, pubs, torn, pubTorn, gen, chunkize, lostEncode, crashes>>
    /\ UNCHANGED hlsVars

FPublish(a) ==
    LET g == fg[a] IN
    /\ pc[a] = "f_publish"
    /\ merged' = Append(merged, g)
    /\ pubs' = [pubs EXCEPT ![g] = @ + 1]
    /\ pubTorn' = (pubTorn \/ torn[g])
    /\ rendition' = rendition + 1
    /\ hq' = hq + 1
    /\ pc' = [pc EXCEPT ![a] = "f_retire"]
    /\ UNCHANGED <<row, fg, failing, lock, torn, gen, chunkize, lostEncode, crashes, sigterms>>
    /\ UNCHANGED <<hls, hlock, pending, fq, hw, otherLeft, hlsCrashes>>

FRetire(a) ==
    /\ pc[a] = "f_retire"
    /\ Retire(fg[a], Len(merged))
    /\ pc' = [pc EXCEPT ![a] = "f_relget"]
    /\ UNCHANGED <<fg, failing, lock, pubs, torn, pubTorn, gen, chunkize, lostEncode, crashes, sigterms>>
    /\ UNCHANGED hlsVars

FRelGet(a) ==
    /\ pc[a] = "f_relget"
    /\ pc' = [pc EXCEPT ![a] = IF Holds(a) THEN "f_reldel" ELSE "f_out"]
    /\ UNCHANGED <<row, fg, failing, lock, merged, pubs, torn, pubTorn, gen, chunkize, lostEncode, crashes, sigterms>>
    /\ UNCHANGED hlsVars

FRelDel(a) ==
    /\ pc[a] = "f_reldel"
    /\ lock' = NoLock
    /\ pc' = [pc EXCEPT ![a] = "f_out"]
    /\ UNCHANGED <<row, fg, failing, merged, pubs, torn, pubTorn, gen, chunkize, lostEncode, crashes, sigterms>>
    /\ UNCHANGED hlsVars

FOut(a) ==
    /\ pc[a] = "f_out"
    /\ IF failing[a] THEN FailGroup(a) ELSE UNCHANGED row
    /\ failing' = [failing EXCEPT ![a] = FALSE]
    /\ pc' = [pc EXCEPT ![a] = After(a)]
    /\ UNCHANGED <<fg, lock, merged, pubs, torn, pubTorn, gen, chunkize, lostEncode, crashes, sigterms>>
    /\ UNCHANGED hlsVars

Finalize(a) == FAcq(a) \/ FCheck(a) \/ FMerge(a) \/ FPublish(a) \/ FRetire(a) \/ FRelGet(a) \/ FRelDel(a) \/ FOut(a)

-----------------------------------------------------------------------------
(* Beat tasks *)

RecStart ==
    /\ pc[Rec] = "idle"
    /\ \E g \in Gens :
          /\ AwaitsMerge(g)
          /\ fg' = [fg EXCEPT ![Rec] = g]
          /\ pc' = [pc EXCEPT ![Rec] = "f_acq"]
    /\ UNCHANGED <<row, failing, lock, merged, pubs, torn, pubTorn, gen, chunkize, lostEncode, crashes, sigterms>>
    /\ UNCHANGED hlsVars

\* check_running_states claims the profile's merge lock for STALE_ENCODING_LOCK_SECONDS.
CrsStart ==
    /\ pc[Crs] = "idle"
    /\ \E r \in Rows : Stale(r)
    /\ lock = NoLock
    /\ lock' = [holder |-> Crs, alive |-> TRUE]
    /\ pc' = [pc EXCEPT ![Crs] = "c_act"]
    /\ UNCHANGED <<row, fg, failing, merged, pubs, torn, pubTorn, gen, chunkize, lostEncode, crashes, sigterms>>
    /\ UNCHANGED hlsVars

\* _reencode_dead_profiles: skip while any encode of the profile has a heartbeat; otherwise queue
\* one chunkize_media and delete the dead rows and every chunk row of the profile.
CrsAct ==
    /\ pc[Crs] = "c_act"
    /\ IF (\E r \in Rows : Heartbeat(r)) \/ ~(\E r \in Rows : Stale(r))
          THEN UNCHANGED <<row, torn, chunkize>>
          ELSE /\ chunkize' = TRUE
               /\ torn' = [g \in Gens |-> torn[g] \/ \E i \in Chunks : row[<<g, i>>] \notin {"absent", "gone"}]
               /\ row' = [r \in Rows |-> IF row[r] = "absent" THEN "absent" ELSE "gone"]
    /\ pc' = [pc EXCEPT ![Crs] = "c_relget"]
    /\ UNCHANGED <<fg, failing, lock, merged, pubs, pubTorn, gen, lostEncode, crashes, sigterms>>
    /\ UNCHANGED hlsVars

CrsRelGet ==
    /\ pc[Crs] = "c_relget"
    /\ pc' = [pc EXCEPT ![Crs] = IF Holds(Crs) THEN "c_reldel" ELSE "idle"]
    /\ UNCHANGED <<row, fg, failing, lock, merged, pubs, torn, pubTorn, gen, chunkize, lostEncode, crashes, sigterms>>
    /\ UNCHANGED hlsVars

CrsRelDel ==
    /\ pc[Crs] = "c_reldel"
    /\ lock' = NoLock
    /\ pc' = [pc EXCEPT ![Crs] = "idle"]
    /\ UNCHANGED <<row, fg, failing, merged, pubs, torn, pubTorn, gen, chunkize, lostEncode, crashes, sigterms>>
    /\ UNCHANGED hlsVars

\* chunkize_media splits the source again and dispatches the new group's chunks.
Chunkize ==
    /\ chunkize
    /\ gen < MaxCrashes
    /\ gen' = gen + 1
    /\ row' = [r \in Rows |-> IF r[1] = gen + 1 THEN "pending" ELSE row[r]]
    /\ pc' = [a \in Actors |-> IF a \in Tasks /\ a[2] = gen + 1 THEN "queued" ELSE pc[a]]
    /\ chunkize' = FALSE
    /\ UNCHANGED <<fg, failing, lock, merged, pubs, torn, pubTorn, lostEncode, crashes, sigterms>>
    /\ UNCHANGED hlsVars

\* The cache drops a key at its TTL. Without LiveExpiry the TTL outlives every live holder:
\* a merge runs inside a task whose soft time limit equals the merge lock's TTL, and
\* mp4hls's subprocess timeout is shorter than the HLS lock's TTL.
Expire ==
    /\ lock # NoLock
    /\ ~lock.alive \/ LiveExpiry
    /\ lock' = NoLock
    /\ UNCHANGED <<row, pc, fg, failing, merged, pubs, torn, pubTorn, gen, chunkize, lostEncode, crashes, sigterms>>
    /\ UNCHANGED hlsVars

-----------------------------------------------------------------------------
(* Hard kills *)

CrashablePcs == {"encoding"} \cup FinalizePcs \cup (IF CrashBeforeRunning THEN {"acked"} ELSE {})

CrashTask(a) ==
    /\ crashes < MaxCrashes
    /\ pc[a] \in CrashablePcs
    /\ crashes' = crashes + 1
    /\ pc' = [pc EXCEPT ![a] = "dead"]
    /\ failing' = [failing EXCEPT ![a] = FALSE]
    /\ lock' = Release(a)
    /\ UNCHANGED <<row, fg, merged, pubs, torn, pubTorn, gen, chunkize, lostEncode, sigterms>>
    /\ UNCHANGED hlsVars

\* Beat sends these again, so a killed run leaves only its lock behind.
CrashBeat(a) ==
    /\ crashes < MaxCrashes
    /\ pc[a] # "idle"
    /\ crashes' = crashes + 1
    /\ pc' = [pc EXCEPT ![a] = "idle"]
    /\ lock' = Release(a)
    /\ UNCHANGED <<row, fg, failing, merged, pubs, torn, pubTorn, gen, chunkize, lostEncode, sigterms>>
    /\ UNCHANGED hlsVars

CrashChunkize ==
    /\ crashes < MaxCrashes
    /\ chunkize
    /\ crashes' = crashes + 1
    /\ chunkize' = FALSE
    /\ lostEncode' = TRUE
    /\ UNCHANGED <<row, pc, fg, failing, lock, merged, pubs, torn, pubTorn, gen, sigterms>>
    /\ UNCHANGED hlsVars

-----------------------------------------------------------------------------
(* create_hls *)

SetRun(w, field, value) == hw' = [hw EXCEPT ![w][field] = value]

OtherProfilePublished ==
    /\ otherLeft > 0
    /\ otherLeft' = otherLeft - 1
    /\ rendition' = rendition + 1
    /\ hq' = hq + 1
    /\ UNCHANGED <<hls, hlock, pending, fq, hw, hlsCrashes>>
    /\ UNCHANGED <<encodeVars, crashes>>

\* A worker takes a queued run. Before the fix the renditions are listed here, before the lock.
HTake(w) ==
    /\ hw[w].pc = "idle"
    /\ \/ /\ hq > 0
          /\ hq' = hq - 1
          /\ hw' = [hw EXCEPT ![w] = [pc |-> "h_start", follow |-> FALSE, snap |-> rendition, rel |-> FALSE]]
          /\ UNCHANGED fq
       \/ /\ fq > 0
          /\ fq' = fq - 1
          /\ hw' = [hw EXCEPT ![w] = [pc |-> "h_start", follow |-> TRUE, snap |-> rendition, rel |-> FALSE]]
          /\ UNCHANGED hq
    /\ UNCHANGED <<rendition, hls, hlock, pending, otherLeft, hlsCrashes>>
    /\ UNCHANGED <<encodeVars, crashes>>

HStart(w) ==
    /\ hw[w].pc = "h_start"
    /\ IF hw[w].follow /\ ~pending THEN hw' = [hw EXCEPT ![w] = IdleRun] ELSE SetRun(w, "pc", "h_acq")
    /\ UNCHANGED <<rendition, hls, hlock, pending, hq, fq, otherLeft, hlsCrashes>>
    /\ UNCHANGED <<encodeVars, crashes>>

HAcq(w) ==
    /\ hw[w].pc = "h_acq"
    /\ IF hlock = NoHlsLock
          THEN /\ hlock' = [holder |-> w, alive |-> TRUE]
               /\ hw' = [hw EXCEPT ![w].pc = "h_gen",
                                   ![w].snap = IF FixHlsFreshRead THEN rendition ELSE @]
          ELSE /\ SetRun(w, "pc", "h_setpend")
               /\ UNCHANGED hlock
    /\ UNCHANGED <<rendition, hls, pending, hq, fq, otherLeft, hlsCrashes>>
    /\ UNCHANGED <<encodeVars, crashes>>

\* The add failed; the flag is set in a later call, so the holder can look at it in between.
HSetPending(w) ==
    /\ hw[w].pc = "h_setpend"
    /\ pending' = TRUE
    /\ fq' = IF FixHlsFollowUp THEN fq + 1 ELSE fq
    /\ hw' = [hw EXCEPT ![w] = IdleRun]
    /\ UNCHANGED <<rendition, hls, hlock, hq, otherLeft, hlsCrashes>>
    /\ UNCHANGED <<encodeVars, crashes>>

\* mp4hls runs; a kill here leaves an unpublished version directory and the lock.
HGen(w) ==
    /\ hw[w].pc = "h_gen"
    /\ SetRun(w, "pc", "h_fence")
    /\ UNCHANGED <<rendition, hls, hlock, pending, hq, fq, otherLeft, hlsCrashes>>
    /\ UNCHANGED <<encodeVars, crashes>>

HFence(w) ==
    /\ hw[w].pc = "h_fence"
    /\ IF hlock.holder = w /\ hlock.alive
          THEN SetRun(w, "pc", "h_publish") /\ UNCHANGED pending
          ELSE SetRun(w, "pc", "h_relget") /\ pending' = TRUE
    /\ UNCHANGED <<rendition, hls, hlock, hq, fq, otherLeft, hlsCrashes>>
    /\ UNCHANGED <<encodeVars, crashes>>

HPublish(w) ==
    /\ hw[w].pc = "h_publish"
    /\ hls' = hw[w].snap
    /\ SetRun(w, "pc", "h_relget")
    /\ UNCHANGED <<rendition, hlock, pending, hq, fq, otherLeft, hlsCrashes>>
    /\ UNCHANGED <<encodeVars, crashes>>

HRelGet(w) ==
    /\ hw[w].pc = "h_relget"
    /\ SetRun(w, "pc", IF hlock.holder = w /\ hlock.alive THEN "h_reldel" ELSE "h_pend")
    /\ UNCHANGED <<rendition, hls, hlock, pending, hq, fq, otherLeft, hlsCrashes>>
    /\ UNCHANGED <<encodeVars, crashes>>

HRelDel(w) ==
    /\ hw[w].pc = "h_reldel"
    /\ hlock' = NoHlsLock
    /\ hw' = [hw EXCEPT ![w].pc = "h_pend", ![w].rel = TRUE]
    /\ UNCHANGED <<rendition, hls, pending, hq, fq, otherLeft, hlsCrashes>>
    /\ UNCHANGED <<encodeVars, crashes>>

\* finally: a run that released, or finds the lock gone, sends the follow-up it saw requested.
HPend(w) ==
    /\ hw[w].pc = "h_pend"
    /\ IF pending /\ (hw[w].rel \/ hlock = NoHlsLock)
          THEN pending' = FALSE /\ hq' = hq + 1
          ELSE UNCHANGED <<pending, hq>>
    /\ hw' = [hw EXCEPT ![w] = IdleRun]
    /\ UNCHANGED <<rendition, hls, hlock, fq, otherLeft, hlsCrashes>>
    /\ UNCHANGED <<encodeVars, crashes>>

HExpire ==
    /\ hlock # NoHlsLock
    /\ ~hlock.alive \/ LiveExpiry
    /\ hlock' = NoHlsLock
    /\ UNCHANGED <<rendition, hls, pending, hq, fq, hw, otherLeft, hlsCrashes>>
    /\ UNCHANGED <<encodeVars, crashes>>

HCrash(w) ==
    /\ crashes < MaxCrashes
    /\ hw[w].pc # "idle"
    /\ crashes' = crashes + 1
    /\ hlsCrashes' = hlsCrashes + 1
    /\ hw' = [hw EXCEPT ![w] = IdleRun]
    /\ hlock' = IF hlock.holder = w THEN [hlock EXCEPT !.alive = FALSE] ELSE hlock
    /\ UNCHANGED <<rendition, hls, pending, hq, fq, otherLeft>>
    /\ UNCHANGED encodeVars

HlsStep(w) == HTake(w) \/ HStart(w) \/ HAcq(w) \/ HSetPending(w) \/ HGen(w) \/ HFence(w)
              \/ HPublish(w) \/ HRelGet(w) \/ HRelDel(w) \/ HPend(w)

-----------------------------------------------------------------------------
TaskStep(r) == TaskStart(r) \/ TaskRunning(r) \/ TaskEncoded(r)
CrsStep == CrsStart \/ CrsAct \/ CrsRelGet \/ CrsRelDel

Next ==
    \/ \E r \in Rows : TaskStep(r)
    \/ \E a \in Finalizers : Finalize(a)
    \/ RecStart \/ CrsStep \/ Chunkize \/ Expire
    \/ \E a \in Tasks : CrashTask(a)
    \/ \E a \in {Rec, Crs} : CrashBeat(a)
    \/ CrashChunkize
    \/ OtherProfilePublished
    \/ \E w \in Workers : HlsStep(w) \/ HCrash(w)
    \/ HExpire

\* Workers, beat and the cache's clock keep going; kills are not fair and stay bounded.
Fairness ==
    /\ \A r \in Rows : WF_vars(TaskStep(r))
    /\ \A a \in Finalizers : WF_vars(Finalize(a))
    /\ WF_vars(RecStart) /\ WF_vars(CrsStep) /\ WF_vars(Chunkize) /\ WF_vars(Expire)
    /\ WF_vars(OtherProfilePublished)
    /\ \A w \in Workers : WF_vars(HlsStep(w))
    /\ WF_vars(HExpire)

Spec == Init /\ [][Next]_vars /\ Fairness

-----------------------------------------------------------------------------
(* Safety *)

TypeOK ==
    /\ row \in [Rows -> RowStates]
    /\ pc \in [Actors -> TaskPcs \cup FinalizePcs \cup CrsPcs]
    /\ fg \in [Actors -> Gens]
    /\ lock.holder \in Actors \cup {Nobody} /\ lock.alive \in BOOLEAN
    /\ gen \in Gens /\ crashes \in 0..MaxCrashes /\ sigterms \in 0..MaxSigterms
    /\ hlock.holder \in Workers \cup {0} /\ pending \in BOOLEAN
    /\ \A w \in Workers : hw[w].pc \in HlsPcs
    /\ hls \in 0..rendition

InCritical(a) == pc[a] \in {"f_check", "f_merge", "f_publish", "f_retire"} \/ (a = Crs /\ pc[a] = "c_act")

\* No two live actors merge or rebuild the same profile's chunk group at once.
NoConcurrentMerge == \A a, b \in Actors : (InCritical(a) /\ InCritical(b)) => a = b

\* A chunk group is merged into at most one rendition, and never after it was torn down.
NoDoublePublish == (\A g \in Gens : pubs[g] <= 1) /\ ~pubTorn

\* No two create_hls runs generate and publish at once, and only the lock holder publishes.
NoDuplicateHls ==
    /\ \A v, w \in Workers : (hw[v].pc \in {"h_gen", "h_fence", "h_publish"}
                              /\ hw[w].pc \in {"h_gen", "h_fence", "h_publish"}) => v = w
    /\ \A w \in Workers : hw[w].pc = "h_publish" => (hlock.holder = w /\ hlock.alive)

\* media.hls_file never moves back to an older set of renditions.
HlsNeverRegresses == [][hls' >= hls]_hls

(* Liveness *)

\* Every MAX_USER_CONCURRENT_ENCODES slot a killed encode held is released.
SlotsReleased == <>[](\A r \in Rows : ~Active(r))

\* The profile ends with a merged rendition, unless a killed chunkize_media lost the rebuild.
RenditionPublished == <>[](lostEncode \/ Len(merged) = 1)

\* HLS ends on the newest renditions, as long as no create_hls run was killed.
HlsCatchesUp == <>[](hlsCrashes = 0 => hls = rendition)
=============================================================================
