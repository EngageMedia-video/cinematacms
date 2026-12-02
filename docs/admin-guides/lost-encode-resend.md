# Resend lost encodes after a broker purge

A dispatch marks the `Encoding` row dispatched and sends one message to Redis.
Redis keeps the queues on disk, so a Redis restart leaves the message in place.
Three events still remove the message of an encode that no worker has started:

- A deliberate purge of the Celery queues.
- A power loss or a killed Redis. Redis writes the queue to disk once a second,
  so the messages of its last second can be gone.
- A web or worker process that dies between the moment it marks a row
  dispatched and the moment the message reaches Redis, or a worker that dies in
  the moment it takes a message from the queue. Both gaps are a few
  milliseconds wide, and this procedure is their recovery.

Such an encode keeps its row `pending` and dispatched. The drain task skips
that row, and the row still counts toward `MAX_ENCODING_QUEUE_DEPTH` and
`MAX_USER_CONCURRENT_ENCODES`. `resend_lost_encodings` finds these rows and
sends them again.

The command leaves two other cases to their own recovery:

- An encode that a worker had started has a `running` row. A worker
  acknowledges an encode when it starts, so its message is gone. The
  `check_running_states` task encodes the row again once it has been silent
  for `RUNNING_STATE_STALE`, two hours by default.
- An encode that a worker had taken and not started when the worker was
  killed, or when Redis restarted, keeps its message in the `unacked` hash of
  Redis. A running worker returns it to the queue after the visibility timeout
  of one day. The command counts that encode as queued and does not resend it,
  because the resent message and the returned one would both run.

An empty report from the command therefore shows that no waiting encode was
lost. It does not show that every encode recovered: check for `running` rows
that stopped making progress, and give `check_running_states` its two hours.

Follow this procedure after a purge, after Redis stops uncleanly, and when an
encode stays pending while the workers are idle.

Run the command only while every process that sends or takes encodes is
stopped, on every host: the web application (`mediacms`), Celery beat
(`celery_beat`) and every Celery worker.

- A running worker takes messages off the queue while the command reads it. An
  encode that it has just taken and not yet marked `running` looks lost, and
  the command sends it a second time.
- The web application, beat and the workers all send encodes. A process that
  marked a row dispatched and has not yet sent its message makes that encode
  look lost. The command then resends it or drops its row, and the message
  that arrives later encodes the profile a second time: on the resent row
  while the resent message also encodes it, or into a new row beside the
  rendition the command kept.

The command cannot see whether these processes run. It pings the workers and
refuses to run when one answers, but a worker that is busy, or cut off from
Redis, does not answer, and nothing answers for the web application or beat.
So the command also refuses to run until you pass
`--web-beat-and-workers-stopped`. Pass the flag only after you stopped those
units yourself and checked every host. As a second guard, the command skips
every encode of a profile with a row dispatched in the last five minutes and
reports it as `skipped`. Run the command again once five minutes have passed.

1. Stop the web application, beat and every Celery worker, on every host that
   runs one:

   ```bash
   sudo systemctl stop mediacms celery_beat celery_long celery_short celery_whisper celery_email
   systemctl is-active mediacms celery_beat celery_long celery_short celery_whisper celery_email
   ```

   The second command must print `inactive` six times. The site is down until
   step 5. A worker that stops this way returns the messages it took and had
   not started to their queues.

2. Purge the queues, if that is the reason for this procedure.

3. List the lost encodes. Without `--resend` the command changes nothing. Run
   it with the settings of the services and the Python of the deployed
   application:

   ```bash
   sudo bash -c 'set -a; source /etc/cinematacms/app.env; set +a
   cd /home/cinemata/cinematacms
   runuser -u www-data -- /home/cinemata/venv/bin/python manage.py resend_lost_encodings --web-beat-and-workers-stopped'
   ```

4. Review the list, then resend them:

   ```bash
   sudo bash -c 'set -a; source /etc/cinematacms/app.env; set +a
   cd /home/cinemata/cinematacms
   runuser -u www-data -- /home/cinemata/venv/bin/python manage.py resend_lost_encodings --web-beat-and-workers-stopped --resend'
   ```

5. Start the workers, beat and the web application:

   ```bash
   sudo systemctl start celery_long celery_short celery_whisper celery_email celery_beat mediacms
   ```

Each resent encode gets a new task id and goes through the normal dispatch. The
output marks each encode `dropped`, `resent`, `deferred` or `skipped`. An encode over a rate limit
stays deferred, and the drain task sends it when a slot frees up. A worker does
not compare the task id of a message with the id on the row. A message of the
old task id that turns up later therefore encodes the row a second time, which
is why every process that sends or takes encodes stays stopped while the
command runs.

The row does not record the priority or the `force` choice of the first
dispatch, so the command cannot repeat them. It works both out again:

- The priority follows from the profile, as it does on every dispatch: the GIF
  preview and the `MINIMUM_RESOLUTIONS_TO_ENCODE` resolutions first, larger
  resolutions later. A resent encode has the priority it had before.
- Every encode is resent with `force`, the default of every dispatch in the
  application. An encode with `force` deletes the other rows of its profile
  when it starts, a playing rendition included. So the command never resends
  the encode of a profile that already has a successful rendition. It deletes
  that lost row instead, marks it `dropped`, and the rendition keeps playing.
  A lost encode of a replaced source file is dropped the same way, so the
  rendition of the old file keeps playing. To replace that rendition, encode
  the media again from its page.
- A resent encode would delete the other lost rows of its profile when it
  starts. So the command resends only the newest lost encode of a profile and
  drops the older ones, with the reason `newer_lost_encode`. Lost chunks of one
  profile are each resent, because each chunk is its own part of the file.
- A lost encode is left alone while another encode of the same profile, or of
  the same chunk, is queued, deferred or running. That other encode publishes
  the profile. A resent encode would delete its row, its message would then
  find no row, and the profile would end with two renditions. The command
  reports the lost encode as `skipped` with the reason `another_encode_active`.
  If the command still lists it after the other encode ended, run the command
  again.
- A lost encode of a whole file is left alone while its profile has a chunk
  row that is pending, running or done. The resent encode would delete those
  chunks, and the concatenation that builds the rendition still needs them.
  The command reports the lost encode as `skipped` with the reason
  `profile_has_chunks`. Lost chunks are resent as usual.

## Known limits

- A message of an earlier dispatch of the same row can still wait at the
  broker under an older task id. The command matches the row's current task
  id, so it resends the row, and the older message encodes it a second time.
- A lost encode beside a deferred encode of the same profile is skipped with
  `another_encode_active` until the deferred encode runs. The skipped row still
  counts toward `MAX_USER_CONCURRENT_ENCODES` and `MAX_ENCODING_QUEUE_DEPTH`.
  When its slot is what keeps the deferred encode waiting, neither runs, and
  both stay pending indefinitely. `main` has the same stall.
- A lost encode of a whole file skipped with `profile_has_chunks` stays pending
  until a merge or a failed chunk group removes those chunk rows. A group whose
  chunks finished and never merged keeps it pending indefinitely.

The command fails without changing anything when it cannot read the broker, or
when the encode queue or the `unacked` hash holds more messages than it reads in
one run. The hash holds the deliveries of every queue. With every worker
stopped it holds only the messages that workers had taken when they were
killed or when Redis restarted, a few for each worker, so a larger count means
that a worker still runs.
