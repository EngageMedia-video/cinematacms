# Umami analytics integration

The integration is off by default. Set `ANALYTICS_ENABLED=true` to collect CMS playback summaries and public role aggregates, even without Umami. For Umami event collection, also set an HTTPS `ANALYTICS_URL` and the environment's `ANALYTICS_WEBSITE_ID`. Set `ANALYTICS_API_KEY` on the CMS server to query Umami event figures for owner dashboards. `ANALYTICS_IDENTIFY_SIGNED_IN_VISITORS` defaults to `false`; see [Collection and privacy](#collection-and-privacy) before enabling it. The key needs read access to that Umami website and must never reach a browser. Use separate website records for staging and production. Umami starts with new data; Matomo history is not imported.

Signed-in viewers open the dedicated owner dashboard at `/analytics` from **Analytics** in the account menu. Analytics is separate from the profile tabs. The former profile URL redirects that owner there. Django session authorization limits dashboard queries to the media's current owner, including history before an ownership change. Umami's admin login is separate. The old `Media.views` counter remains for existing product behavior and is never an analytics fallback.

## Collection and privacy

Legacy media activity uses `MediaAction.remote_ip`. With
`MASK_IPS_FOR_ACTIONS=True`, the model field stores HMAC-SHA256 fingerprints
using the independent `MEDIA_ACTION_IP_HMAC_KEY`. IP fields expire after 7 days
through hourly cleanup; action rows and counters remain. See the
[media activity IP operations guide](../security/media-action-ip-privacy.md)
for key setup, historical cleanup, cutover limits, and retention monitoring.

Eligible public pages, accessible media pages and embeds, authorized owner workflows, account and security pages, the creator analytics dashboard for its owner, and the film impact pages for curators load the tracker. Owner workflows, account pages, and these reports use generic `/page/<name>` paths and no referrer or public role grant. Django staff, editors, managers, superusers, signed-in users who disable activity logging, and denied media pages do not. Curators are eligible viewers. The playback endpoint also rejects snapshots from opted-out users. Accessible public, unlisted, restricted, and private media are eligible. Audience media events carry the `media:<Media.uid>` tag plus an opaque media UUID, media type, page/embed/hero/playlist context, and content revision. Creator edit events use `workflow:<Media.uid>` and `/media/workflow` so they do not enter audience engagement queries. Playlist pages use `playlist:<Playlist.uid>`, the generic path `/get_playlist`, and the playlist title as the page title. Their page views and events carry the same title as the `playlist_title` property. Every playlist is public. Public profile sections keep one generic path per tab: `/user/profile/home`, `/user/profile/media`, `/user/profile/playlists`, `/user/profile/about`, or `/user/profile/impact`. Their page title is the profile's display name, or the username when the name is blank, and their page views and events carry the viewed profile's username as `profile_username`. Private actions, media events, and in-place route views (`/page/<name>`) on these pages carry neither property nor the playlist tag. Private actions and route views keep the title `Page`; media events follow the media rules below. A public media page or embed sends the media title as the page title. Page and embed events of public media carry the same title, and the title as the `media_title` event property. The path stays `/media/view` or `/media/embed`. Umami stores at most 500 characters of a title, so the tracker cuts a longer one. Hero, playlist, and workflow events keep their generic paths `/media/hero`, `/media/playlist`, and `/media/workflow`. When their media is public, they also carry its title as `media_title`, so hero plays, films removed from a playlist, and creator workflow events rank by title too. A playlist event of a public film also takes the film title as its title, as page and embed events do. Hero and workflow events keep the title `Media`. Workflow events keep the `workflow:` tag, no audience group, and no referrer, so they stay out of audience engagement queries. Nonpublic media sends a generic path and title, no `media_title`, and no referrer. Public activity sends the referring URL of another site as the browser provides it: origin, path, and query, without the hash. Umami stores up to 500 characters each of the referring domain, path, and query, and cuts each one separately. A Cinemata referrer is sent in full only when the referring page was public. Public pages give the next page only their origin, so the tab keeps the URL of its last public tracked page in session storage for 30 minutes: the origin and path, plus the `m` parameter on a public media page, without any other query parameter or hash. A nonpublic tracked page clears it. When the browser's referrer is a Cinemata URL and that stored URL is fresh, the page sends the stored URL. Otherwise a Cinemata referrer is reduced to the site origin, because internal URLs can carry usernames, access tokens, reset and confirmation keys, and search terms. Route views and the next playlist item played in place follow the same rule. Untracked pages, such as staff pages and the Django Admin, neither store nor clear the URL, so when a visitor goes from public page A through an untracked page to page C, C reports A as its referrer. A reload or a return through the browser's history can report the page itself or the page just left. Each of these reports names only a public page. On 20 November 2026 the maintainer chose to keep the full external referrer as the browser sends it, accepting that a linking site with a permissive Referrer-Policy can disclose its path and query (tokens, search terms) to Umami; under browser defaults most large sites (Google, Facebook) send only their origin. The `media_view` `source_domain` property stays the referring hostname only. The `page_view` and `media_view` events also carry that referrer as the `referrer` property, cut to 500 characters, because Umami's Event data cannot break down the built-in referrer. A page view and its `page_view` event carry `previous_path`, the generic tracker path of the tab's previous tracked page, such as `/media/view` or `/user/profile/home`. The tab keeps that path in session storage until the next tracked page or until the tab closes, and the tracker reports it only within 30 minutes, Umami's visit length. A duplicated tab copies session storage, so its first page can report the original tab's page. The path is never a browser URL. An embed neither sends nor records a previous page, because it sits on another site's page. A nonpublic page sends no `previous_path`, but a public page can report a nonpublic page's generic path, such as `/page/media_edit`, as its previous page. Tracked pages set `<meta name="referrer">` to `origin` on public pages and `same-origin` on nonpublic ones. Django's CSRF check needs the same-origin `Origin` header that `no-referrer` would replace with `null`. The landing view of a public page keeps `utm_source`, `utm_medium`, `utm_campaign`, `utm_content`, and `utm_term` for Umami's UTM and Attribution reports. A value outside letters, digits, spaces, and `_.~+-`, or longer than 100 characters, is dropped. Other query parameters, click identifiers, and campaign values on nonpublic pages and events are not sent. Other Cinemata search strings, hashes, nonpublic media's friendly tokens, nonpublic titles, other page titles, access tokens, and raw progress ticks stay out of Umami. The browser honors Do Not Track. The collector route `/api/send` must have proxy access logs disabled.

Tracking is anonymous by default: the tracker sends no visitor username, account ID, or distinct ID, and no `identify` session data, so a signed-in visitor's session is Umami's own rotating hash. Setting `ANALYTICS_IDENTIFY_SIGNED_IN_VISITORS=true` identifies a signed-in visitor in Umami by username on every tracked page, including nonpublic media, owner workflows, and account pages. Disclose that in the privacy policy before enabling it. Umami stores at most 50 characters of a distinct ID, so a longer username is sent as its first 41 characters, `~`, and 8 hex characters of its SHA-256 hash. Umami hashes this distinct ID into the session ID, so a page without it would start a new session. With the setting on, the `identify` call stores the visitor's `audience_group` as session data; anonymous visitors never send a distinct ID. The `profile_username` of a public profile page names the profile viewed, not the visitor. Every payload also carries the screen size and browser language, so Umami's Devices and Languages reports work. The tracker enables Umami's web-vitals report, which sends LCP, INP, CLS, FCP, and TTFB once per page load. After Umami loads, the tracker also loads Umami's `recorder.js` for session replays and heatmaps. The recorder sends the unfiltered browser URL and has no `beforeSend` hook, so it loads only on public pages whose URL has no hash and no query parameter other than `m` and valid `utm_*` values. It does not record nonpublic media, creator workflows, search results, pages opened from a playlist, or `/user/<username>` profile pages, whose URL carries the username. The check runs once at load; if a page later changes its URL in place, the recorder sends the new URL as well. Sampling, masking level, and maximum replay length come from the website's recorder settings in Umami. Do Not Track blocks both scripts. The `cinemata-analytics.js` URL carries `?v=` and the first 12 hex characters of the file's SHA-256, through the `versioned_static` template tag, so a changed tracker reaches browsers that cached the old one. Static files are otherwise cached for up to 31 days. Each web worker computes the version once, so restart the workers after the file changes. The page Content Security Policy allows `script.js` and `recorder.js` from `ANALYTICS_URL`. Umami's heatmap view draws over the live page loaded in an iframe on the `ANALYTICS_URL` origin, so `frame-ancestors` also lists that origin. A report-only policy does not override `X-Frame-Options: SAMEORIGIN`, so while `CSP_REPORT_ONLY=true` pages also send an enforced `Content-Security-Policy` holding only `frame-ancestors`, and the heatmap iframe loads in either mode. The tracker does not run inside that preview where the browser exposes `location.ancestorOrigins`. Firefox does not, so a heatmap opened in Firefox counts as a visit and can record a replay.

The collector proxy must also:

- disable access logs on `/api/record`, the recorder upload route, and cap its request body at 1 MB;
- restore the visitor IP from Cloudflare's `CF-Connecting-IP` header, as `deploy/cloudflare_real_ip.conf` does, and blank the CDN location headers, so Umami derives country, region, and city from its GeoLite2 City database;
- set `GEOLITE_DB_PATH` for Umami and refresh that database on a schedule.

`media_view` counts eligible media page and embed loads. It does not count thumbnail impressions or hero playback. To see views of each public film, open **Pages** in Umami and select the **Title** tab. The **Path** and **URL** tabs keep one `/media/view` row. Two public films with the same title share a row; use the `media:<Media.uid>` tag to tell them apart. Nonpublic media shares one row titled `Media`. Playback starts and end events are separate counts. An end event includes seeking to the end; it is not evidence that a viewer watched the whole film. The player sends play, pause, finish, 25/50/75% unique-content-coverage milestones once per play, seek, mute/unmute, quality/subtitle/speed changes, fullscreen/theater changes, next/previous, and bounded error categories. Starts after a player action or on-site navigation are `deliberate`; autoplay and unknown starts remain separate. Confirmed likes, unlikes, playlist changes, copy actions, and comment submissions produce events. `media_share_click` carries a `network` property from a fixed list of share targets. Download events represent click intent. `download_click` carries a `file` property: `original`, or the encoding's resolution and codec, such as `720-h264` or `1080-vp9`. No filename or download URL is sent. A quality change reloads the video source; the player ignores the pause, play, and seek it causes. On the home page, a media link is `home_media_click`, another link inside a home section is `home_section_click`, and any other link is `navigation_click`. Outbound links send the destination domain only. The topbar DONATE link sends `donate_click`, a click intent with no properties, before its `outbound_click`.

The legacy home hero receives a signed, media-scoped measurement grant from the access-checked media detail API. Its playback contributes watch time without generating a media page-view event.

The legacy demo page and its rating UI have been retired. The `media_rating_success` event no longer has a built-in UI emitter; the rating API remains available to integrations.

The browser also sends cumulative playback snapshots to same-origin `/analytics/playback` at start, every 60 seconds, pause, finish, and page exit. A signed page-load grant and random per-play UUID let the CMS merge retries without storing viewer identity. The endpoint checks origin, grant, media state and revision, and duration. Each snapshot and the accumulated coverage for a play are limited to 1,000 ranges. A snapshot whose merged coverage exceeds that limit returns HTTP 400 without changing the stored summary. The CMS records qualified elapsed viewing time in UTC minute buckets and unique content coverage per play. The existing `watch_days` JSON field and payload key are retained; new keys use `YYYY-MM-DDTHH:MMZ`. Both each request and the merged record are capped at 1,441 buckets and 24 hours of watch time, with at most 60 seconds per minute bucket. Retries merge each bucket by maximum. Legacy date-only snapshots remain accepted, but a play cannot mix date-only and minute keys. Pauses, buffering, seeking jumps, and hidden video below 50% visibility do not add watch time; picture-in-picture video and background audio can. Exit delivery is best effort, so recent plays may be incomplete. CMS summaries and Umami event counts are separate sources.

## New feature events

After a new action succeeds, call `window.CinemataAnalytics?.track('annotation_created')`. Use a fixed lowercase `snake_case` name of at most 50 characters. Never put a title, token, user ID, or other dynamic value in the name. The privacy boundary accepts new names without a tracker release but drops arbitrary event properties. A media-page action inherits its media UUID and appears in owner engagement counts. A general public-page action appears in Umami site reports only. For hero interactions pass media ID, type, context `hero`, revision, `state`, and `title` as the third argument. Playlist events pass the same fields with context `playlist`. The tracker sends the title only when `state` is `public`. A hero player must also receive a signed measurement grant for CMS watch summaries.

For a new server-rendered public page, call `allow_page_analytics(request)` from `cms.analytics` **after** the access check. It sends a generic `/page/<route-name>` path. Denied pages must not call it. `tests/test_analytics_page_coverage.py` walks every URL pattern and fails when a route has neither a probe that opens it as a visitor allowed to see it and finds the tracker, nor a named exclusion reason. The Django Admin, staff-only manage pages, JSON and file routes, beacons, downloads, redirects, and DEBUG-only pages are excluded there. For a later SPA route transition on an eligible public page, call `window.CinemataAnalytics?.pageview('route_name')` after access succeeds. Do not call it again on the first server-rendered load. When a media page plays another media item in place, as a fullscreen playlist does when an item ends, call `window.CinemataAnalytics?.switchMedia({ id, title, type, state, revision, measurement_token, audience_group })` before the item's player is created. Take the values from the item's media detail API response: `id` is `uid`, `type` is `media_type`, `revision` is `analytics_revision`, and `measurement_token` is `page_measurement_token`; `title`, `state` and `audience_group` keep their names. A public item then reports its title, as its page would. It counts a media view as a navigation to that page would and attributes later playback and the audience group to the new item. Events recorded before Umami loads keep the item they happened on. The media page never plays a private item in place, because a private media page is not measured. The engineering SOP, PR template, and validation workflow require a tracker decision for new features.

For authorized upload, edit, subtitle, notification, contact and profile workflows,
call `allow_workflow_analytics(request, 'fixed_workflow_name')` after authorization.
Use `action_events(request, 'fixed_event', media=media)` in a successful JSON
response and forward it with `CinemataAnalytics.trackEvents`. Its media object
carries the film's state, and its title only when the film is public. For template forms,
`queue_action` carries a successful event to the next eligible rendered page and
consumes it once. Partial bulk submissions forward successful items only.
Authentication completion uses Allauth signals after login, signup and logout,
including MFA completion. Newsletter opt-in counts consent intent, not
successful delivery by the mailing service.

Allauth sign-in, sign-up, sign-out, password, email and MFA pages count as page
views of non-staff visitors, signed in or not, under a fixed name, such as `/page/login` or
`/page/password_reset_key`. `ACCOUNT_PAGES` in `cms/analytics.py` maps each
route name to its page name, and `AccountPageAnalyticsMiddleware` applies it
only when the view returns a successful template response. Allauth renders
confirmation mail with the request, and a 404 on an allauth route still resolves
that route, so neither counts. These pages are nonpublic: they send no browser
URL, reset or confirmation key, form value, error text, referrer,
`previous_path` or audience group, and the recorder does not load. An invalid
or expired reset or confirmation link renders a page and counts under the same
name. Link clicks on these pages send the fixed navigation names, such as
`signin_click`, with the destination category only. The MFA setup success page
counts as `/page/mfa_totp_success`. Before production, the terms of service and
privacy policy must disclose that sign-in, sign-up, password, email and MFA
pages are counted.

Private journal, account, profile, notification and private-contact actions are
count-only events with generic paths. They carry no media UUID, notification ID,
recipient or form contents and do not enter public role aggregates. Upload
events count transitions without filenames, byte progress or raw errors. A
transport completion is separate from saving a draft or submitting metadata.
The first complete details save of an upload, or of a draft, is
`media_submit`; later saves are `media_update`.
Bulk visibility changes and removals count one successful batch action.

Navigation events use bounded destination categories and homepage placements.
Search submission and result selection contain no query text. Empty results
count once per settled search, not each render or failed request. Article aliases
`/p/slug` and `/slug` share `/slug`; public profile sections have distinct paths
without usernames and carry the viewed username as `profile_username`. Collection failures must not interrupt the application action.

Register new events and emitter/test references in
[`analytics-coverage.json`](analytics-coverage.json). CI runs
`node .github/scripts/analytics-coverage.mjs` and rejects unregistered fixed event
names, missing emitters and missing test files. Add tests for confirmed success,
failure, retry duplication and partial bulk results where relevant. A source
contract cannot prove event semantics by itself. The PR Analytics declaration
must name its Coverage entry IDs as well as Events, Trigger and Verification.

## Platform audience groups

Superusers open **Reports → Platform analytics** on the Django Admin dashboard
or sidebar. This shortcut opens the configured Umami website in a new tab.
It uses `ANALYTICS_URL` and `ANALYTICS_WEBSITE_ID` and is hidden when either is
missing or invalid. Umami requires its own login and website permissions; the
shortcut does not forward CMS credentials or API keys. Disabling new collection
does not hide a valid shortcut to existing reports.

In Umami, open **Event data** and select the `audience_group` property to compare
`anonymous`, `regular`, `trusted`, and `curator` activity. The server supplies the
group for public page views and public events. Trusted corresponds to the
existing `advancedUser` role. Curators count unless they also have an excluded
staff role. Nonpublic media, account actions, journals, and creator workflows
omit the property. Reading milestones, public navigation and playback events
use the same boundary. Labels start with this tracker release; earlier events
are not backfilled.

Property totals count events, not people or visits. Select `page_view` for
public page loads, `media_view` for public media loads, or a specific action and
date range.

To rank public media by plays, open **Event data**, select `playback_start`, and
break it down by the `media_title` property. Select `media_view` instead to rank
by loads. Only public media carries `media_title`. Two films with the same title
share a row; break down by `media_id` to separate them. Select `download_click` and
break it down by `file` to compare file versions, or by `media_title` to compare films.

Playlists and public profiles appear by title in the **Title** tab of **Pages**.
Two profiles with the same display name share a row. In **Event data**, select
`page_view` and break it down by `profile_username` to separate them, or by
`playlist_title` to rank playlists. Break `page_view` down by `previous_path`
to see which Cinemata page a visitor viewed before each page, or by `referrer`
to see full sources: another site's origin, path, and query, such as
`https://www.google.com/`, or the public Cinemata page the visitor came from.
`media_view` carries the same `referrer` beside `source_domain`. The property
holds the referrer the event sends to Umami, cut to 500 characters, and is
absent when that referrer is empty. Umami v3.4.0
breaks down the properties of named events only, as its
[event data query](https://github.com/umami-software/umami/blob/v3.4.0/src/queries/sql/events/getEventDataValues.ts)
shows, so these properties are read through `page_view`.

The named `page_view` is a custom event for audience comparisons;
it does not add another native page view to Umami's Views total. Do not treat
the sum of views and actions as an audience size. When `ANALYTICS_IDENTIFY_SIGNED_IN_VISITORS` is on, signed-in visitors also carry `audience_group` as
Umami session data, which Segments can filter on; Cohorts filter by an
event or path instead. Anonymous sessions have no session data. Umami supplies
its own reporting controls, while the CMS has no duplicate audience table.
See [Umami's Event data guide](https://docs.umami.is/docs/event-data).

## Owner dashboard

The portfolio has **Overview**, **Your media**, and **Engagement** tabs. Film reports have **Overview**, **Viewing details**, and **Engagement**. Overview puts the daily chart directly after the measured-viewing summary; Viewing details contains segment coverage, milestones, and playback breakdowns. Images and documents use **Traffic details** and omit playback measurements. Reports without Umami omit Engagement; CMS viewing details remain available. The shared TabView supports keyboard navigation. URL fragments preserve the selected tab through date changes, film-version changes, refresh, and pagination. Current database totals are available in a separate disclosure and do not follow the date filter.

Report filters group the date range and film version separately from Export CSV. Export CSV uses a filled design-system action in both reports: the portfolio downloads its CSV directly; film reports offer a dropdown of datasets. Reload the browser to update the report with the same filters. The date span is shown for CMS-only reports too. Watch time uses explicit hours, minutes, and seconds; daily chart axes show seconds. Watch time is the initial chart selection for playable media. Each statistic exposes its definition and period comparison through a tappable label with an info icon, using the shared Tooltip. Enter or Space opens it; Escape or an outside click closes it. Incomplete older watch time is explained in metric help and the **How viewing is measured** disclosure below the metrics. The update timestamp refreshes once per minute as relative time; tap it for the exact date and time in the report timezone. Segment chart tooltips identify the film segment and its average coverage. Player context and error codes have readable labels. Each dashboard load counts as a page view of `/page/creator_analytics`, without the selected media, filters, or audience group. Report filters, report navigation, and CSV exports emit no event, so they do not inflate audience figures: the report sits inside a `data-analytics-ignore` element, which the tracker's click handler skips. Site menus outside it still count as navigation. A CSV export is a download with no rendered page; an event queued for the next page would arrive under that page's path, or never if no tracked page follows.

The dashboard joins owner-scoped Umami v3.4.0 events with CMS playback summaries. It offers 7, 30, 90, and 365 calendar days in the browser timezone, default 30. The entry point detects the browser IANA timezone and reloads the report with a validated `tz` parameter before rendering when necessary. Direct API-style requests without `tz` use UTC; unknown zones return 404. Filters, media links, pagination, and CSV exports retain the timezone. Local midnights set the query bounds, including daylight-saving changes; Umami groups daily events in the same timezone. Current event counts include today so they may grow; the 7/30/90-day event comparisons use the immediately preceding window of equal elapsed time, calculated using UTC instants so daylight-saving changes do not alter the comparison duration. A zero prior count may mean the tracker had not yet been activated. CMS watch time has daily buckets and is not compared with an intraday window. A preceding 365-day range falls outside retention. The portfolio leads with measured watch time and shows media views, starts after interaction and all starts, end events, daily trends, engagement, and all owned media ranked by views in pages of 20. It shows event counts, never unique visitor or demographic estimates.

Select a media title for its detail page. The header shows title, thumbnail, duration, type, and visibility. Only detail reports show an **Analytics → media title** breadcrumb; Analytics returns to Your media with the selected date range and timezone. The portfolio has no breadcrumb. Detail adds starts per matching page/embed load, average qualified watch time, mean unique content coverage, and 20 five-percent film-segment coverage bins, playback milestones, context, public referral domains, and bounded error categories where available. Segment coverage is the average portion of each segment watched per measured play; it is not audience retention or a survival curve. Daily and total watch time follow the local day of consumption; average watch and coverage use plays started in the selected range. Use **Film version** to select **All versions**, the current file (the default), an earlier file, or **Data without a film version** events. Selecting that option explains that the views and plays cannot be linked to a specific film version and are included in **All versions**. Files have stable chronological numbers: **Version 3 - Current**, **Version 2**, and **Version 1**, for example. Version 1 is the first file known to the tracker, not necessarily the original upload; replacement dates and historical filenames are not stored. **All versions** combines the selected film's data across revisions, including events without a known version; averages and segment coverage are computed across measured plays. CSV exports preserve this selection. Replacing `media_file` starts a new version; editing the title or thumbnail does not. Invalid or unowned IDs return 404 before any Umami query.

The dashboard uses shared design-system controls, cards, typography, badges, icons, and thumbnails. Pagination owns report paging controls; DataTable renders both daily figures and responsive media rows. Both charts use the shared LineChart wrapper around TanStack, which owns axis typography, theme colors, grid lines, and tooltip styling. Film versions and film CSV exports use the shared Dropdown. Choose a metric above the interactive TanStack daily chart to inspect its dates; **View daily figures** exposes a table. The owner dashboard loads the tracker only as the nonpublic page described above. Without Umami, CMS watch time, measured plays, average qualified watch time, mean content coverage, segment coverage, and the daily watch-time chart remain available. The portfolio still lists owned media in pages of 20, newest first, with measured plays and watch time. Unavailable Umami sections and the connection notice are hidden, so the dashboard leads with CMS figures. New measurements require the CMS tracker to be enabled; historical summaries remain readable if collection is later disabled.

**Current media totals** shows the existing `Media.views` counter, current `Media.likes`, and the current number of comments from the CMS database. These totals cover all versions and are not filtered by the selected dates. They follow current ownership and are available without either tracker. They do not represent anonymous page views, confirmed like events within a reporting period, or a creator's precise audience. Missing Umami values remain unavailable, never replaced with these product counters. Sessions, estimated visitors, referrals, geography, devices, player errors, and period engagement require Umami data.

**Export CSV** downloads the full owned portfolio, including rows beyond the visible page. It includes CMS measured plays and the separately named current counters. A film has summary, daily, segment-coverage (`retention` dataset name), and engagement exports. The summary includes end events per start as a diagnostic ratio, not a play completion rate. Current counters have no date or version filter in the summary export. An unavailable Umami value is blank and marked unavailable, not zero. CSV text is escaped against spreadsheet formulas. Date columns are named `start_date`, `end_date`, and `date`; every export includes `timezone` and `watch_time_status`.

Older CMS records with only UTC-day totals cannot be split accurately across local midnight. They remain stored and usable in UTC reports. When their day boundaries differ from the requested timezone, local reports exclude their watch time, show a visible incomplete-data explanation, omit average watch time, and mark exports `watch_time_status=partial`. Measured-play counts and film coverage still use the play timestamps and coverage. New minute buckets support local-day grouping without inventing a distribution for old data.

The [filmmaker analytics research](filmmaker-analytics-research.md) records the decision rationale and measurement limits. It predates this implementation.

The [platform analytics privacy review](platform-analytics-privacy-review.md) records the data limits for site-wide admin reports and visitor segments.

## Platform segments and text pages

Audience reporting uses the Umami event property described above. The current
browser tracker no longer posts daily role counts to the CMS. The older
`/analytics/segment-event` endpoint and signed grants remain compatible with
cached older trackers, and `/analytics/segments` remains a superuser-only JSON
API for those historical CMS aggregates, including small counts. Its records
have no visitor key and are not migrated to Umami. CMS playback measurements
and the existing media counter continue independently.

The role breakdown covers public page and named-event counts in Event data.
With `ANALYTICS_IDENTIFY_SIGNED_IN_VISITORS` on, the `audience_group` session data of signed-in visitors filters session
reports; the anonymous group is the sessions without it. Historical CMS daily
counts have no session key.

Every existing `Page` with its own public URL gets foreground-time milestones at 15, 30, 60, 120, and 300 seconds. The timer pauses when the tab is hidden or loses focus. Each threshold fires once per page load as `text_read_<seconds>s` in Umami. These events show how many page loads reached each threshold. They do not prove that the visitor read the text, and a page containing several articles cannot identify which article was read.

## Retention and rollout

`purge_playback_summaries` removes CMS playback snapshots and daily segment counts after 12 months; Celery Beat schedules it daily. The private deployment's version-pinned Umami v3.4.0 SQL job removes old Umami data and refuses to run after an unreviewed Prisma migration. Review and test both jobs before upgrading Umami. Backups must honor the retention policy too. The disposable OrbStack VM is the current integration environment. Staging and production activation, including DNS for `analytics.cinemata.org`, are later operational steps.
