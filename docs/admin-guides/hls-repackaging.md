# Repackage existing films as encrypted HLS

Use `repackage_hls` to package existing films again as AES-128 encrypted HLS. It
runs the same packaging step as the "Enable HLS Encryption" setting, and turns
that setting on for each film it finishes. It does not encode anything again.

The default run changes nothing. It lists the films that would be repackaged:

```bash
uv run python manage.py repackage_hls
```

Try a few films first, and play each one afterwards:

```bash
uv run python manage.py repackage_hls --apply --token <token> --token <token>
```

Then run the rest, in batches if you prefer:

```bash
uv run python manage.py repackage_hls --apply --limit 200 --sleep 2
```

Run it as the user that runs the Celery workers, so that they can replace the
files later. The command packages one film at a time in its own process.

There is one exception. When `mp4hls` runs longer than 10 minutes on a film, the
command reports the film as failed and goes on, and a Celery worker tries that
film again up to two times. Such a retry can run beside the command or after it
ends, and `--sleep` and `--limit` do not apply to it. Check the `long_tasks` queue
before you assume that packaging has stopped.

Options:

- `--apply`: repackage the films. Without it, the command only lists them.
- `--token TOKEN`: only this film. Repeat it for more films.
- `--limit N`: stop after N films are repackaged. Films that fail do not count.
- `--sleep SECONDS`: wait between films to leave the disk free for viewers.

## Progress and result

Each film prints its position and result, and the last line has the totals:

```text
[1/3] token=abc123 action=repackage result=succeeded
[2/3] token=def456 action=skip reason=no_h264
films=3 repackaged=1 already_done=1 no_h264=1 failed=0 remaining=0 mode=apply
```

- `already_done`: the setting is on, the film has a key, and its playlist on disk
  is encrypted.
- `no_h264`: the film has no finished H.264 rendition to package. It is left as
  it is.
- `failed`: the film was not published. The command continues with the next film
  and ends with a non-zero exit status.
- `remaining`: films left for a later run.

## Stop and resume

Stop the command at any time and run it again. It skips the films that are done.

The new stream, its key and the setting are saved together, after `mp4hls`
finishes and its playlist is checked. A film that fails or is interrupted keeps
its previous stream. After `kill -9`, that film can fail for up to 12 minutes,
until the lock of the killed run expires. A film that a Celery worker is packaging
at that moment also fails. Run the command again for both.

## Before a large run

- Keep free space for a second copy of the largest film's stream, and for one more
  for each retry that a worker runs at the same time. The old stream is deleted
  once the new one is saved.
- A viewer who is watching a film while it is repackaged has to reload the page,
  because the old segments are gone. Run it off-peak.
- An edit page that was open before the film was repackaged still has the setting
  off. Saving it turns encryption off again for that film. Run the command again
  later to find such films.
- Do not save a film's page in Django admin if it was open before the film was
  repackaged. The page also holds the path of the old stream, which is deleted, so
  the film stops playing. Reload the page first. To recover, run the command again.
