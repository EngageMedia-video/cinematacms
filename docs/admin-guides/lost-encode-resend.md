# Resend lost encodes after a broker purge

A worker acknowledges an encode only after it finishes, and Redis keeps the
queues on disk, so a worker crash or a Redis restart leaves the encode's message
in place. Three events still remove a message:

- A deliberate purge of the Celery queues.
- A power loss or a killed Redis. Redis writes the queue to disk once a second,
  so the messages of its last second can be gone.
- A web or worker process that dies between the moment it marks a row
  dispatched and the moment the message reaches Redis, or a worker that dies in
  the moment it takes a message from the queue. Both gaps are a few
  milliseconds wide, and this procedure is their recovery.

What a lost message leaves behind depends on whether a worker had started the
encode:

- An encode that no worker started keeps its row `pending` and dispatched. The
  drain task skips that row, and the row still counts toward
  `MAX_ENCODING_QUEUE_DEPTH` and `MAX_USER_CONCURRENT_ENCODES`. This procedure
  recovers these rows.
- An encode that a worker started has a `running` row, and this procedure does
  not list it. When only the process that ran the encode dies, the broker
  returns the message at once and a worker encodes the row again. When the
  whole worker is killed, or its host loses power, the message stays in the
  `unacked` hash and the row stays `running`. The `check_running_states` task
  encodes it again once the row has been silent for `RUNNING_STATE_STALE` (two
  hours by default), unless you
  [return the deliveries](../../deploy/README.md#return-the-deliveries-of-a-crashed-worker)
  first.

An empty report from the command therefore shows that no waiting encode was
lost. It does not show that every encode recovered: check for `running` rows
that stopped making progress, and give `check_running_states` its two hours.

Follow this procedure after a purge, after Redis stops uncleanly, and when an
encode stays pending while the workers are idle.

`resend_lost_encodings` finds those rows and sends them again. Run it only while
every process that sends or takes encodes is stopped, on every host: the web
application (`mediacms`), Celery beat (`celery_beat`) and every Celery worker.

- A running worker moves messages between the queue and the messages it took
  but did not acknowledge while the command reads them. An encode that it holds
  can then look lost, and the command sends it a second time.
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
   step 6.

2. Count the deliveries that no worker acknowledged:

   ```bash
   sudo bash -c 'set -a; source /etc/cinematacms/app.env; set +a
   cd /home/cinemata/cinematacms
   runuser -u www-data -- /home/cinemata/venv/bin/python manage.py shell -v 0 -c "
   from cms import celery_app
   with celery_app.connection_for_write() as connection:
       channel = connection.default_channel
       print(channel.client.hlen(channel.unacked_key))
   "'
   ```

   A worker that stops cleanly puts the messages it took back on their queues.
   A worker that crashed leaves them in the `unacked` hash, and with every
   worker stopped nothing returns them. The hash holds the deliveries of every
   queue, so an email, a transcription or a short task counts too. When the
   count is above `0`, follow
   [Return the deliveries of a crashed worker](../../deploy/README.md#return-the-deliveries-of-a-crashed-worker),
   then count again. The command below treats an encode that sits in the hash
   as queued, so it does not resend it, and that encode waits a day for the
   visibility timeout unless you return it.

3. Purge the queues, if that is the reason for this procedure.

4. List the lost encodes. Without `--resend` the command changes nothing. Run
   it with the settings of the services and the Python of the deployed
   application:

   ```bash
   sudo bash -c 'set -a; source /etc/cinematacms/app.env; set +a
   cd /home/cinemata/cinematacms
   runuser -u www-data -- /home/cinemata/venv/bin/python manage.py resend_lost_encodings --web-beat-and-workers-stopped'
   ```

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

The command fails without changing anything when it cannot read the broker, or
when the encode queue or the `unacked` hash holds more messages than it reads in
one run. The hash holds the deliveries of every queue, so a backlog of emails,
transcriptions or short tasks there also stops the command. Return those
deliveries as step 2 describes, then run the command again.
