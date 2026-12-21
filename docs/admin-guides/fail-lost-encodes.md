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
one as lost. It refuses to run while any queue that Celery could use, at any
priority, any other Redis list, or the `unacked` hash of Redis holds a message,
and prints the count of each. A waiting encode, or one a worker took and has
not acknowledged, would still run, so its row is not lost.

The command checks these queues and lists:

- The queues in the Celery settings, the default queue included.
- The queue of each registered task, such as `long_tasks` for `encode_media`.
- Each queue that `CELERY_TASK_ROUTES` names. The command refuses when a
  route is a function or an import path, because it cannot list the queues
  such a router chooses.
- Each queue that Kombu bound to an exchange on the broker, as recorded in the
  `_kombu.binding.*` sets. A worker started with `-Q`, or a task sent to a
  queue name missing from the settings, binds its queue there.
- Every other list in the broker's Redis database, under the
  `global_keyprefix` when one is set. A Redis that evicts keys can drop a
  queue's `_kombu.binding.*` set and keep the queue's list, and a message
  sent through the default exchange binds no queue. Redis deletes an empty
  list, so the command refuses while any such list exists and prints its
  name, under `unchecked list`. A list that another application keeps in the
  same database keeps the command refusing too. This check needs Redis 6.0
  or later; on an older Redis the command refuses because it cannot check
  the broker.

The command reads the broker through the connections the Celery application
opens, for reading and for writing. It follows `CELERY_BROKER_URL`, the
separate read and write broker URLs when the settings define them, and the
transport options, a `global_keyprefix` included. It refuses when it cannot
check a broker: a broker that is not Redis, a broker URL with failover
alternatives, or a Redis it cannot reach.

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

The command marks the lost rows of one media failed and sets that media's
encoding status in one transaction. A run that stops part way, for example
when the process is killed, leaves each media either as it was or with its
rows and its status both changed. Run the command again: it finds the rows it
did not change, and lists the media it did.

The command adds the line `fail_lost_encodings: the broker lost this encode's
message before a worker started it.` to the start of the log of each row it
marks failed. The command finds the profiles to encode again from every
`fail` row whose log contains that line. That covers the rows of earlier runs,
and the failed row that the chunk cleanup writes for a group that held such a
chunk, because that row's log holds the logs of its chunks. A row stays until
an encode of its profile deletes it.

The list of profiles to encode again goes stale once the services run again.
A deferred encode of the same profile can run after the restart and give the
media a playable rendition, and a re-encode of that profile would delete it.
So encode again only from the list that `--list-reencode` prints right
before you encode, as step 7 describes.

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
   step 3. A count under `unacked hash` that does not fall while the workers run is
   a message that returns only after one day. Wait for it, or leave the lost
   encodes pending until the next window. A count in a queue that no worker
   reads, such as one left by a stopped event monitor or by a worker that
   consumed an extra queue, does not fall either, nor does an `unchecked list`
   that another application keeps in the broker's database. Find out what
   sent it before you remove it.

5. Review the list, then mark the lost encodes failed:

   ```bash
   sudo bash -c 'set -a; source /etc/cinematacms/app.env; set +a
   cd /home/cinemata/cinematacms
   runuser -u www-data -- /home/cinemata/venv/bin/python manage.py fail_lost_encodings --web-beat-and-workers-stopped --apply'
   ```

   Do not encode again from this output. Step 7 lists the profiles again.

6. Start the workers, beat and the web application:

   ```bash
   sudo systemctl start celery_long celery_short celery_whisper celery_email celery_beat mediacms
   ```

7. Let the workers run the encodes that waited, deferred ones included, until
   `celery -A cms inspect active` (step 2) reports no active task. Then list
   the profiles to encode again. `--list-reencode` only reads the database and
   the rendition files, so it runs while the services run, without
   `--web-beat-and-workers-stopped`, and does not check the broker:

   ```bash
   sudo bash -c 'set -a; source /etc/cinematacms/app.env; set +a
   cd /home/cinemata/cinematacms
   runuser -u www-data -- /home/cinemata/venv/bin/python manage.py fail_lost_encodings --list-reencode'
   ```

   If it lists a profile as `encode=pending_or_running`, wait until that
   encode ends and list again. Then encode the profiles listed under "No
   playable rendition" right away, as described below. Do not reuse a list
   from an earlier run or from step 5.

## Read the output

The command prints one line for each lost encode, with its id, media, profile
and result: `would_fail` in a dry run, `failed`, or `changed_since_read`. A
summary line follows:

```text
lost=2 failed=2 changed_since_read=0 failed_earlier=1 mode=apply
```

`failed_earlier` counts the failed rows of earlier runs that the command lists
again.

Then it sorts the profiles of the failed rows, those it would mark failed in a
dry run included, by whether the media still plays them, and ends with a line
that sends you to `--list-reencode`. A profile plays when a finished
whole-file encode of it has its file on disk.

`--list-reencode` prints only the sections below, for the failed rows. It sets
aside each profile of a media that still has a `pending` or `running` encode
of that profile, deferred encodes and chunks included, because that encode
replaces the failed row and can give the media a playable rendition:

```text
media=Ab3dE5fG encoding_profile=7 encode=pending_or_running
```

The sections:

- No playable rendition: the profiles to encode again, one line per media
  with the profile ids and the media page.

  ```text
  media=Ab3dE5fG encoding_profiles=[3, 5] url=https://<host>/view?m=Ab3dE5fG
  ```

- Already plays: one line per profile that still plays from an earlier encode.
  Encode it again only if you decide to replace that rendition; see below.

  ```text
  media=Ab3dE5fG encoding_profile=4 rendition=plays url=https://<host>/view?m=Ab3dE5fG
  ```

- Unknown: one line per profile whose finished rendition file the command
  could not find or read from this host, with the file and the error, such as
  `ENOENT` or `EACCES`. A file this host cannot find can still exist on the
  storage that serves the media, for example a media mount that this host
  lacks. Check the file on the host that serves it, then treat the profile as
  one of the two above.

  ```text
  media=Ab3dE5fG encoding_profile=6 rendition=unknown file=encoded/... error=ENOENT url=https://<host>/view?m=Ab3dE5fG
  ```

## Encode the media again

The command leaves each listed media with the failed encodes. An editor or
manager starts a new encode of the profiles that `--list-reencode` lists
under "No playable rendition" through the media API, as for any failed encode:

```bash
curl -X POST -H "Authorization: Token <token>" -H "Content-Type: application/json" \
  -d '{"type": "encode", "encoding_profiles": [3, 5]}' https://<host>/api/v1/media/<friendly_token>
```

Pass the listed profile ids. Without `encoding_profiles` the media is encoded
with every active profile, those that already play included. The API also
drops an id that names no profile, so a list whose every profile was deleted
after `--list-reencode` ran encodes every active profile too. Run
`--list-reencode` again right before the request, and do not delete or
deactivate an encoding profile between the two. The new encode
goes through the normal dispatch: it waits as a deferred encode while a rate
limit is reached, and the drain task sends it when a slot frees up.

A re-encode is forced, and a forced encode replaces the other encodes of its
profile, the current rendition included:

- An encode of the whole file deletes the current rendition and its file when
  it starts. If that encode fails, the media no longer plays the profile. A
  video no longer than `CHUNKIZE_VIDEO_DURATION` (five minutes by default)
  and a GIF profile are encoded whole, and so is a longer video whose split
  into chunks fails.
- An encode in chunks replaces the current rendition when its merged result
  is published.

So re-encode a profile under "Already plays" only when you decide to replace
its rendition. Until an encode of that profile deletes its failed rows, every
later run lists the profile under "Already plays" again and counts the rows
in `failed_earlier`.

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
  from an earlier encode. The media keeps playing that rendition, and the
  command lists the profile under "Already plays".
- A media whose lost encodes are all chunks keeps the encoding status
  `pending` after the command. The media's status counts only whole-file MP4
  encodes, and the command leaves that rule as it is. The media is still
  listed, and its re-encode sets the status.
- The list that `--list-reencode` prints holds only at the moment it runs. An
  encode of a listed profile that someone starts after the listing can still
  give the media a playable rendition before your re-encode deletes it.
- A list that another application keeps in the broker's Redis database keeps
  the command refusing. Give the broker its own database.
- A message left in the `unacked` hash keeps the command refusing for up to
  one day.

Automatic resend is tracked separately.
