# Resend lost encodes after a broker purge

A dispatch marks the `Encoding` row dispatched and sends one message to Redis.
Three events remove the message of an encode that no worker has started:

- A deliberate purge of the Celery queues.
- A Redis that stops uncleanly. Without the append-only file that
  [the deploy guide](../../deploy/README.md#keep-the-celery-queues-across-a-redis-restart)
  recommends, Redis loses the messages queued since its last snapshot. With
  it, Redis can lose its last second.
- A web or worker process that dies between the moment it marks a row
  dispatched and the moment the message reaches Redis.

Such an encode keeps its row `pending` and dispatched. The drain task skips
that row, and the row still counts toward `MAX_ENCODING_QUEUE_DEPTH` and
`MAX_USER_CONCURRENT_ENCODES`. `resend_lost_encodings` finds these rows and
sends them again.

The command leaves an encode that a worker had started to its own recovery.
Its row is `running`. The `check_running_states` task encodes the row again
once it has been silent for `RUNNING_STATE_STALE`, two hours by default.

## When the command runs

Run the command in a maintenance window, after the workers emptied every
queue, with every process that sends or takes encodes stopped on every host:
the web application (`mediacms`), Celery beat (`celery_beat`) and every Celery
worker.

The command does not match rows with messages. With the broker empty, every
`pending` and dispatched row has lost its message, so the command treats each
one as lost. It refuses to run while any Celery queue, at any priority, or the
`unacked` hash of Redis holds a message, and prints the count of each:

- A waiting message can still create rows that a resent encode deletes. A
  queued `chunkize_media`, for example, creates chunk encodes, and a resent
  encode of the whole file deletes them and their files.
- A waiting encode, or one a worker took and has not acknowledged, would run
  beside the resent copy.

A message stays in the `unacked` hash when a worker was killed, or when Redis
restarted, after the worker took it and before the encode started. A running
worker returns it to its queue after the visibility timeout of one day. Until
then the command refuses.

The command also cannot see whether the web application or beat run. It pings
the workers and refuses when one answers, but a busy worker does not answer,
and nothing answers for the web application or beat. So it refuses to run
until you pass `--web-beat-and-workers-stopped`.

The command changes a lost row only while the row still holds the status,
dispatch flag and `update_date` it read. A row that another process
saved in the meantime is left as it is and reported with the result
`skipped`.

## Procedure

1. Stop the web application and beat on every host. The workers keep running
   and empty the queues.

   ```bash
   sudo systemctl stop mediacms celery_beat
   ```

2. Purge the queues, if that is the reason for this procedure. Then wait until
   every worker reports no active task:

   ```bash
   sudo bash -c 'set -a; source /etc/cinematacms/app.env; set +a
   cd /home/cinemata/cinematacms
   runuser -u www-data -- /home/cinemata/venv/bin/celery -A cms inspect active'
   ```

   The command in step 4 checks that the queues are empty too.

3. Stop every Celery worker on every host:

   ```bash
   sudo systemctl stop celery_long celery_short celery_whisper celery_email
   systemctl is-active mediacms celery_beat celery_long celery_short celery_whisper celery_email
   ```

   The second command must print `inactive` six times. A worker that stops
   this way returns the messages it took and had not started to their queues.

4. List the lost encodes. Without `--resend` the command changes nothing. Run
   it with the settings of the services and the Python of the deployed
   application:

   ```bash
   sudo bash -c 'set -a; source /etc/cinematacms/app.env; set +a
   cd /home/cinemata/cinematacms
   runuser -u www-data -- /home/cinemata/venv/bin/python manage.py resend_lost_encodings --web-beat-and-workers-stopped'
   ```

   If the command refuses because the broker still holds messages, start the
   workers again (`sudo systemctl start celery_long celery_short
   celery_whisper celery_email`), let them empty the queues, and go back to
   step 3. A count under `unacked` that does not fall while the workers run is
   a message that returns only after one day. Wait for it, or skip the resend
   and leave the lost encodes pending until the next window.

5. Review the list, then resend them:

   ```bash
   sudo bash -c 'set -a; source /etc/cinematacms/app.env; set +a
   cd /home/cinemata/cinematacms
   runuser -u www-data -- /home/cinemata/venv/bin/python manage.py resend_lost_encodings --web-beat-and-workers-stopped --resend'
   ```

6. Start the workers, beat and the web application:

   ```bash
   sudo systemctl start celery_long celery_short celery_whisper celery_email celery_beat mediacms
   ```

## What the command does with each lost encode

The output marks each encode `dropped`, `resent`, `deferred` or `skipped`.
Each resent encode goes through the normal dispatch. An encode over a rate
limit stays deferred, and the drain task sends it when a slot frees up.

The row does not record the priority or the `force` choice of the first
dispatch, so the command works both out again:

- The priority follows from the profile, as it does when the drain sends a
  deferred encode: the `MINIMUM_RESOLUTIONS_TO_ENCODE` resolutions first,
  larger resolutions later. An upload of a long video sends its GIF preview
  first; a resent preview of another resolution goes out later.
- Every encode is resent with `force`, the default of every dispatch in the
  application. An encode with `force` deletes the other rows of its profile
  when it starts, a playing rendition included. So the command never resends
  the encode of a profile that already plays. It deletes that lost row
  instead, marks it `dropped` with the reason `rendition_plays`, and the
  rendition keeps playing. A rendition plays when its row is `success` and its
  output file exists. A lost encode of a replaced source file is dropped the
  same way, so the rendition of the old file keeps playing. To replace that
  rendition, encode the media again from its page.
- Only a missing output file counts as gone. When the command cannot check the
  file for any other reason, such as a permission error or an unreachable
  mount, it leaves every lost encode of that profile alone and reports it as
  `skipped` with the reason `rendition_unreadable`. Fix the access as the user
  the command runs as, then run the command again.
- A resent encode would delete the other lost rows of its profile when it
  starts. So the command resends only the newest lost encode of a profile and
  drops the older ones, with the reason `newer_lost_encode`. Lost chunks of one
  profile are each resent, because each chunk is its own part of the file.
- A lost encode is left alone while another encode of the same profile, or of
  the same chunk, is deferred or running. That other encode publishes the
  profile. A resent encode would delete its row, and the profile would end
  with two renditions. The command reports the lost encode as `skipped` with
  the reason `another_encode_active`. If the command still lists it after the
  other encode ended, run the command again.
- The lost encodes of a profile are left alone while the profile's
  unfinished encodes form more than one group. Each chunkize run makes one
  chunk group, unfinished until its merge publishes; the lost whole-file
  encodes of a profile form one group; and every other pending or running
  whole-file encode is a group of its own. A merge deletes every older row of
  its profile, and a resent whole-file encode deletes every other row, so
  resending one group could delete another group's rows and chunk files. Two
  lost chunk groups from two versions of the source file are one example; a
  lost whole-file encode beside chunks is another. The command reports each
  lost encode of that profile as `skipped` with the reason
  `several_unfinished_groups`. The lost chunks of a single group are resent,
  whatever its other chunks have done.

## Known limits

- A worker, the web application or beat that still runs while the command
  runs can send an encode the command also resends, so the profile is encoded
  twice. A `chunkize_media` that still runs can create chunk rows that a
  resent encode of the whole file deletes. The command loses no encode only
  when every one of these processes is stopped.
- A lost encode beside a deferred encode of the same profile is skipped with
  `another_encode_active` until the deferred encode runs. The skipped row still
  counts toward `MAX_USER_CONCURRENT_ENCODES` and `MAX_ENCODING_QUEUE_DEPTH`.
  When its slot is what keeps the deferred encode waiting, neither runs, and
  both stay pending indefinitely. `main` has the same stall.
- A lost encode skipped with `several_unfinished_groups` stays pending, as on
  `main`, until the other groups end and a later run of the command resends
  it. When the other group is itself lost, or finished its chunks and never
  merged, no group ends and the row stays pending indefinitely.
- A lost encode skipped with `rendition_unreadable` stays pending until the
  command can read the rendition file and a later run resends or drops it.
- Every skipped row still counts toward `MAX_USER_CONCURRENT_ENCODES` and
  `MAX_ENCODING_QUEUE_DEPTH`, as every lost row does on `main`. When the
  skipped rows of one uploader reach that uploader's limit, every later encode
  of that uploader stays deferred, a re-encode from the media page included.
  The command has no way to clear those rows.
- A message left in the `unacked` hash keeps the command refusing for up to
  one day.
