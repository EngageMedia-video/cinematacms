# Chunked encoding, the merge lock, worker recovery and HLS dispatch

This page describes the protocol that `files/tasks/encoding.py` and `files/models/encoding.py` run for a long
video: it is split into chunks, each chunk is encoded, the chunks are merged into one
rendition, and the HLS package is rebuilt. Two checks verify it:

- `docs/technical/formal/ChunkedEncoding.tla`, a TLA+ model that TLC checks exhaustively for a
  small configuration. `.github/workflows/formal-checks.yml` runs it.
- `files/tests/test_encoding_simulation.py`, a deterministic simulation that runs the real task
  code on PostgreSQL through 60 seeded crash schedules on every pull request.

## The protocol

### One chunk row (an `Encoding` with `chunk=True`)

```mermaid
stateDiagram-v2
    [*] --> pending: chunkize_media creates the row and dispatches encode_media
    pending --> acked: a worker takes the message (Celery acks early)
    acked --> running: encode_media saves status 'running'
    running --> success: ffmpeg finishes and the chunk is saved
    running --> fail: ffmpeg fails, or EncodingTask.on_failure runs
    running --> dead: hard kill (SIGKILL, OOM, a stop timeout)
    acked --> lost: hard kill before the first 'running' save (#1242)
    dead --> deleted: check_running_states finds it silent for RUNNING_STATE_STALE and requeues chunkize_media
    success --> deleted: the group is merged, or _retire_superseded_encodings
    fail --> deleted: _finalize_failed_chunk_group once no chunk of the group is active
    lost --> [*]: holds a slot until fail_lost_encodings is run by hand
    deleted --> [*]
```

`pending` and `running` rows hold a `MAX_USER_CONCURRENT_ENCODES` slot. `acked` and `dead` are not
stored statuses: the row still reads `pending` or `running`, which is why a dead worker's slot
stays taken until a beat task notices.

### Merging a chunk group (`finalize_chunk_group`)

```mermaid
stateDiagram-v2
    [*] --> acquire: the save that completes the group, or recover_stalled_chunk_groups
    acquire --> [*]: lock held by another run (it, or recovery, finishes the merge)
    acquire --> check: cache.add(chunk_finalize_lock, token, CELERY_SOFT_TIME_LIMIT)
    check --> release: the group was already published, or is not complete
    check --> merge: every chunk is 'success' and none is active
    merge --> publish: concat produces the rendition
    merge --> release: warm shutdown stops ffmpeg (exit 255), a retryable concat_failed
    publish --> retire: merged Encoding saved, and its save() sends create_hls
    retire --> release: rows with a smaller pk are deleted
    release --> [*]: the finally block deletes the lock if it still holds our token
    merge --> killed: hard kill
    publish --> killed: hard kill
    killed --> [*]: lock stays until its TTL, then recover_stalled_chunk_groups merges
```

A retryable merge failure raised from the encode task's chunk save is logged and left to
`recover_stalled_chunk_groups`. A non-retryable failure still propagates to
`EncodingTask.on_failure`, which fails the group.

### Rebuilding HLS (`create_hls`)

```mermaid
stateDiagram-v2
    [*] --> acquire: a rendition is published, or a follow-up check fires
    acquire --> done: follow-up, and no request is pending
    acquire --> contended: cache.add(create_hls_lock, HLS_LOCK_TIMEOUT) fails
    contended --> done: set create_hls_pending and schedule a follow-up after HLS_LOCK_TIMEOUT
    acquire --> list: lock taken
    list --> generate: query the h264 renditions under the lock
    generate --> publish: mp4hls writes a new version directory
    publish --> release: media.hls_file points at the new version
    release --> rerun: the pending flag was set while we held the lock
    release --> done: no pending request
    rerun --> [*]: create_hls.delay
    generate --> killed: hard kill
    killed --> [*]: lock stays until its TTL, and a scheduled follow-up rebuilds if one was requested
    done --> [*]
```

## What the model checks

TLC checks the model with two chunks per group, one hard kill, one warm shutdown, one other
profile publishing a rendition, and two HLS workers. Safety:

| Name | Meaning |
| --- | --- |
| `NoConcurrentMerge` | No two live actors merge or rebuild the same profile's chunk group at once. |
| `NoDoublePublish` | A chunk group is merged into at most one rendition, and never after it was torn down. |
| `NoDuplicateHls` | No two `create_hls` runs generate and publish at once; only the lock holder publishes. |
| `HlsNeverRegresses` | `media.hls_file` never moves back to an older set of renditions. |

Liveness, under fairness for workers, beat and the cache's clock (kills are bounded and not fair):

| Name | Meaning |
| --- | --- |
| `SlotsReleased` | Every concurrency slot a killed encode held is eventually released. |
| `RenditionPublished` | The profile ends with exactly one merged rendition, unless a killed `chunkize_media` lost the rebuild. |
| `HlsCatchesUp` | HLS ends on the newest renditions, as long as no `create_hls` run was killed. |

Output of `ChunkedEncoding.cfg` (TLC 1.8.0, 2 workers on 2 cores):

```
Model checking completed. No error has been found.
  Estimates of the probability that TLC did not check all reachable states
  because two distinct states had the same fingerprint:
  calculated (optimistic):  val = 9.9E-8
  based on the actual fingerprints:  val = 5.7E-8
3168997 states generated, 757390 distinct states found, 0 states left on queue.
The depth of the complete state graph search is 66.
Finished in 11min 18s
```

Each file in `docs/technical/formal/variants/` turns off one fix or allows one fault. TLC must
find the violation named at the top of the file, which shows the property can fail:

| Variant | What changes | TLC reports |
| --- | --- | --- |
| `NoRetryableMergeFix` | A warm shutdown during the encode task's merge fails the group | `RenditionPublished` violated |
| `NoHlsFollowUp` | A contended `create_hls` schedules no follow-up | `HlsCatchesUp` violated |
| `NoHlsFreshRead` | `create_hls` lists renditions before it takes the lock | `HlsNeverRegresses` violated |
| `CrashBeforeRunning` | A kill may land between the early ack and the `running` save | `SlotsReleased` and `RenditionPublished` violated |
| `LiveExpiry` | A lock may lapse under a live holder | `NoConcurrentMerge` violated |

### Abstractions

- One media and one chunked profile. Other profiles appear only as "another h264 rendition was
  published", which sends `create_hls`.
- Encode and concat outputs are not modelled; a concat either succeeds or is stopped by a warm
  shutdown.
- Lock TTLs outlive every live holder: the merge runs inside a task whose soft time limit equals
  the merge lock's TTL, and mp4hls's subprocess timeout is shorter than the HLS lock's TTL. The
  `LiveExpiry` variant drops this assumption.
- The HLS pending marker outlives the delayed follow-up: it lasts a day, and the follow-up starts
  12 minutes after the request plus its wait in the queue.
- `CrashBeforeRunning` is off in the main configuration because the gap is known (#1242).

### Running TLC locally

Keep the jar outside the repository. The workflow pins the same version and checksum.

```sh
# from the repository root
curl -fsSL -o /tmp/tla2tools.jar https://github.com/tlaplus/tlaplus/releases/download/v1.8.0/tla2tools.jar
echo "b6cd3c359d6b9f5ee8af6699fb8e0e87606cbbff644954fbe79fd8f4b68da6f7  /tmp/tla2tools.jar" | sha256sum -c
docker run --rm -u "$(id -u):$(id -g)" -v /tmp/tla2tools.jar:/tla2tools.jar:ro \
  -v "$PWD/docs/technical/formal:/w" -w /w eclipse-temurin:21-jre \
  java -XX:+UseParallelGC -cp /tla2tools.jar tlc2.TLC -workers auto -metadir /tmp/tlcmeta ChunkedEncoding.tla
```

Add `-config variants/<Name>.cfg` to check a variant. TLC exits 12 on a safety violation and 13
on a liveness violation, and writes `ChunkedEncoding_TTrace_*` files next to the spec; delete them
rather than commit them.

## The simulation

`files/tests/test_encoding_simulation.py` runs the real `encode_media`, `chunkize_media`,
`create_hls`, `check_running_states`, `recover_stalled_chunk_groups` and
`dispatch_deferred_encodings` against PostgreSQL. Only the edges are simulated:

- ffmpeg, mp4hls and md5sum return canned output;
- the Celery broker is a queue that a seeded RNG drains;
- the clock is virtual, so beat schedules and lock TTLs run without `time.sleep`;
- Redis is a dictionary with TTLs that can also evict a key early.

Each schedule plans one or two hard kills and one warm shutdown at points the code reaches (an
encode, a chunkize, a concat, an mp4hls run). A hard kill stops the task where it is and drops its
later cache writes and enqueues. A warm shutdown makes ffmpeg exit 255. Another queued task can
run inside an edge call, which interleaves two workers without threads. After the run, beat keeps
going until the group settles, for at most three virtual days, and the end state must hold no slot, no leftover chunk row, exactly
one rendition per profile, and HLS on the published renditions.

The nesting cannot resume a suspended worker, so a race between the later steps of two workers
(for example a contender setting the pending flag after the holder's last look) is covered by the
model and by the unit tests in `files/tests/test_hls_encryption.py`, not by the simulation.

## Bugs found and fixed

1. A warm shutdown during the merge that a chunk save starts raised a retryable
   `ChunkMergeError` into `EncodingTask.on_failure`, which failed the whole group, so the profile
   ended with no rendition. `encoding_file_save` now logs a retryable failure and leaves the
   merge to `recover_stalled_chunk_groups`. Test:
   `test_a_merge_stopped_by_worker_shutdown_is_left_for_recovery`.
2. A `create_hls` request that met a held lock set the pending flag and returned. If the holder
   had already read the flag, or was killed, the request was lost and HLS stayed on old
   renditions. A contended run now schedules a follow-up check after `HLS_LOCK_TIMEOUT`, which
   rebuilds if the flag is still set.
3. `create_hls` listed the renditions before it took the lock, so a run that queried before an
   overlapping run committed could publish the older set after it. It now queries under the lock.

## Known gaps

Each of these needs a change larger than this work, so it is described here and left as is.

- A killed `create_hls` holder loses its own request when nobody else asked for a rebuild. Fixing
  it needs an HLS reconciler that compares `hls_file` with the published renditions (#1230).
- A kill between the early ack and the first `running` save leaks a slot until
  `fail_lost_encodings` is run by hand. Fixing it needs late acks or a sweep of old `pending`
  rows, which changes redelivery for every task (#1242). The `CrashBeforeRunning` variant shows
  it, and `SlotsReleased` holds only with that variant off.
- `MAX_USER_CONCURRENT_ENCODES` is a soft cap: two dispatches can read the count before either
  saves. A hard cap needs a row lock or an atomic counter in the dispatch path.
- The lock release reads, then deletes, so a lock that expired and was taken again between the
  two calls can be deleted by its old holder. With TTLs that outlive the holder this needs an
  eviction; the `LiveExpiry` variant shows two merges can then overlap, and their outputs
  converge. An atomic compare-and-delete needs a Lua script on the Redis client behind the shared
  `owned_cache` wrapper, which every lock in the project uses.
- A crash between a commit and `create_hls.delay`, or a killed `chunkize_media`, loses that
  dispatch or rebuild. Closing it needs a transactional outbox or a reconciler.
- `EncodingTask.on_failure` reads `self.encoding`, which a failure before `encode_media` binds
  the row can leave pointing at a previous task's row. It is minor and outside the merge path.
