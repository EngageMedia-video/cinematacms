# Mark lost encodes failed after a broker purge

A dispatch marks the `Encoding` row dispatched and sends one message to Redis.
Three events remove the message of an encode that no worker has started:

- A deliberate purge of the Celery queues.
- A Redis that stops uncleanly. Without the append-only file that
  [the deploy guide](../../deploy/README.md#keep-the-celery-queues-across-a-redis-restart)
  recommends, Redis loses the messages queued since its last snapshot. With
  it, Redis can lose its last second.
- A web or worker process that dies between the moment it marks a row
  dispatched and the moment the message reaches Redis.

Such an encode keeps its row `pending` and dispatched. Nothing sends it again:
the drain task skips that row, and the row still counts toward
`MAX_ENCODING_QUEUE_DEPTH` and `MAX_USER_CONCURRENT_ENCODES`. When an uploader's
lost rows reach that limit, every later encode of that uploader stays
deferred, an editor's re-encode included.

`fail_lost_encodings` finds these rows and marks them `fail`, as a failed
encode task does. A failed row no longer counts toward either limit, so the
editors or admins can encode the media again. The command sends no task and
deletes no row, chunk or file.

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
`unacked` hash of Redis holds a message, and prints the count of each. A
waiting encode, or one a worker took and has not acknowledged, would still
run, so its row is not lost.

The command reads the broker through the connections the Celery application
opens, for reading and for writing. It follows `CELERY_BROKER_URL`, the
separate read and write broker URLs when the settings define them, and the
transport options, a `global_keyprefix` included. It refuses when it cannot check a broker: a
broker that is not Redis, a broker URL with failover alternatives, or a Redis
it cannot reach.

A message stays in the `unacked` hash when a worker was killed, or when Redis
restarted, after the worker took it and before the encode started. A running
worker returns it to its queue after the visibility timeout of one day. Until
then the command refuses.

The command also cannot see whether the web application or beat run. It pings
the workers and refuses when one answers, but a busy worker does not answer,
and nothing answers for the web application or beat. So it refuses to run
until you pass `--web-beat-and-workers-stopped`.

The command changes a lost row only while the row is still `pending` and
dispatched and keeps the `update_date` it read. It checks this in the same
`UPDATE` that marks the row failed. A row that a worker started, or that
another process saved, in the meantime is left as it is and reported with the
result `changed_since_read`.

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

4. List the lost encodes. Without `--apply` the command changes nothing. Run
   it with the settings of the services and the Python of the deployed
   application:

   ```bash
   sudo bash -c 'set -a; source /etc/cinematacms/app.env; set +a
   cd /home/cinemata/cinematacms
   runuser -u www-data -- /home/cinemata/venv/bin/python manage.py fail_lost_encodings --web-beat-and-workers-stopped'
   ```

   If the command refuses because the broker still holds messages, start the
   workers again (`sudo systemctl start celery_long celery_short
   celery_whisper celery_email`), let them empty the queues, and go back to
   step 3. A count under `unacked` that does not fall while the workers run is
   a message that returns only after one day. Wait for it, or leave the lost
   encodes pending until the next window.

5. Review the list, then mark the lost encodes failed:

   ```bash
   sudo bash -c 'set -a; source /etc/cinematacms/app.env; set +a
   cd /home/cinemata/cinematacms
   runuser -u www-data -- /home/cinemata/venv/bin/python manage.py fail_lost_encodings --web-beat-and-workers-stopped --apply'
   ```

   Keep the output. It ends with the media to encode again.

6. Start the workers, beat and the web application:

   ```bash
   sudo systemctl start celery_long celery_short celery_whisper celery_email celery_beat mediacms
   ```

7. Encode each listed media again, as described below.

## Read the output

The command prints one line for each lost encode, with its id, media, profile
and result: `would_fail` in a dry run, `failed`, or `changed_since_read`. A
summary line follows:

```text
lost=2 failed=2 changed_since_read=0 mode=apply
```

Then it lists each media that has a lost encode, with the profile ids of those
encodes and the media page:

```text
media=Ab3dE5fG encoding_profiles=[3, 5] url=https://<host>/view?m=Ab3dE5fG
```

## Encode the media again

The command leaves each listed media with the failed encodes. An editor or
manager starts a new encode of those profiles through the media API, as for
any failed encode:

```bash
curl -X POST -H "Authorization: Token <token>" -H "Content-Type: application/json" \
  -d '{"type": "encode", "encoding_profiles": [3, 5]}' https://<host>/api/v1/media/<friendly_token>
```

Without `encoding_profiles` the media is encoded with every active profile.
The new encode goes through the normal dispatch: it waits as a deferred
encode while a rate limit is reached, and the drain task sends it when a slot
frees up. A forced encode replaces the other encodes of its profile when it
runs, as every re-encode does.

## Known limits

- A worker, the web application or beat that still runs while the command
  runs can send an encode of a row the command then marks failed. The encode
  still runs and can still finish the row.
- A failed chunk leaves its group unmerged, and the command keeps the group's
  other chunks and their files. When a deferred or running chunk of that group
  ends after the restart, the normal failed-group cleanup removes the group's
  chunks and their files. Otherwise they stay until an encode of that profile
  replaces them.
- The command marks a lost encode failed even when its profile already plays
  from an earlier encode. The media keeps playing that rendition.
- A message left in the `unacked` hash keeps the command refusing for up to
  one day.

Automatic resend is tracked separately.
