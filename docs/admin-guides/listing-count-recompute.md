# Recompute stored listing counts

Categories, tags, topics, content sensitivities, languages and countries store
the number of Listed media they hold in `media_count`. A Media is Listed while it
is public, reviewed and has a successful MP4 encoding.

Saving a Media updates the counts of the listings it belongs to, and the
`update_listings_thumbnails` scheduled task updates the language and country
counts every 30 minutes. A count only changes when one of those runs. After a
deployment that changes which media count as Listed, run the recompute once so
every stored count matches:

```bash
uv run python manage.py recompute_listing_counts
```

The command recomputes every row and prints one line per listing type, such as
`Recomputed 42 tags`. It does not change any media. Running it again is safe.
