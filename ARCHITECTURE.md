# s.d.p downloader — how it works

<p><b>English</b> · <a href="ARCHITECTURE.uk.md">Українська</a></p>

The full path a link takes: from the message to the finished file.

## Persistent jobs and operational limits

The first modularization stage introduces `sdp/models.py` (API/settings models),
`sdp/queue.py` (injected-limit scheduling), `sdp/cookie_format.py` (cookie parsing
and lifetime policy), `sdp/failures.py` (error classification),
`sdp/media_metadata.py` (photo metadata), and `sdp/engines.py` (engine contracts).
The engine registry handles video, audio, stories, carousel and secondary Cobalt
dispatch; callbacks preserve existing cache and upload behavior. Adapters do not
swallow delivery errors. Pure components do not import the entry point.

The second stage adds `sdp/migrations.py` (unchanged SQLite schema history),
`sdp/database.py` (connections, job persistence/history, statistics and restore),
and `sdp/process_runtime.py` (child lifetimes, cancellation and private cookie
snapshots). Database instances own their connection state; paths and limits are
injected. Thin compatibility functions remain in `bot.py`; the database format
does not change.

The third stage adds `sdp/access.py` (access policy and setting conversion),
`sdp/settings.py` (settings and chat-list persistence), and `sdp/web_auth.py`
(initData signature validation and private-chat delivery for the Mini App).
Access decisions consume an explicit state snapshot, not database internals.
Unreadable settings still fail closed for everyone except the administrator.

The final three agreed blocks are extracted too:

- `sdp/http_routes.py`: HTTP routes, request authorization, rate limiting and server startup.
- `sdp/telegram_handlers.py`: commands/messages and registration in the original
  order, including cookie intake and database restore handling.
- `sdp/downloaders.py`: concrete yt-dlp/Cobalt/Tikwm calls, media fetching,
  validation, metadata and delivery.

Components receive explicit `Dependencies`: service functions and current-state
providers. They never import `bot.py`, use `exec`, or receive a globals dictionary.
State is read at request time so changed settings and maintenance admission are
not frozen when components are created. `bot.py` still owns configuration, state,
job coordination and delegating compatibility functions; it is not yet a minimal
launcher. Local pre-refactor backups live under ignored `backups/`, outside the Docker image.

Full mode stores jobs and cookie upload fingerprints in SQLite on `/data`.
Keep that volume across redeploys. The queue rotates users and preserves FIFO
within each user. Private `queued` jobs resume after restart with access rechecked.
Other stages, uncertain deliveries and groups require manual retry; user-cancelled
jobs never resume. Cookie expiry is an estimate,
not an online session-health check.
Scheduled refresh is due at most 90 days after the persisted upload time,
or sooner at the file expiry. This is bot policy, not a service guarantee.
Unknown legacy upload dates do not start a new countdown.
Database restore refuses unfinished jobs and pauses new job admission while running.

New job API contracts live in [frontend/openapi.json](frontend/openapi.json).
History uses signed Telegram initData and private ownership checks. Pass both
`before=next_before` and `before_id=next_before_id` for pagination.
Retrying an uncertain delivery requires `confirm_duplicate_risk: true`.
New history does not import legacy statistics, and its UI is deferred.

`SDP_QUEUE_LIMIT=100`, `SDP_USER_QUEUE_LIMIT=10`, `SDP_HISTORY_LIMIT=100`,
`SDP_FFMPEG_CONCURRENCY=2` and `SDP_DISK_RESERVE_MB=64` bound resource use.
Failed single-file uploads can be retained for `SDP_RETENTION_SECONDS=3600`
under a total `SDP_RETENTION_MAX_MB=512` cap; zero retention disables this.
Albums retain only the remainder after successfully delivered groups. Uncertain
delivery of the current group still requires confirmation before retry.
Disk admission reservations are not file-size guarantees.

Admins can run `/cookies check` in private chat for an online Instagram check,
not an all-platform check. Results distinguish `valid`, `invalid`,
`challenge_required`, `rate_limited`, `unknown` and `unsupported`.
Checks are cached for 15 minutes and forgotten on restart. Network blocks do
not imply revoked sessions. A fixed Instagram endpoint is used without redirects;
neither cookie values nor the account username are included in check results.

Runtime dependencies are pinned in `requirements.lock`; `uv.lock` includes
development tools. CI checks tests, browser fixtures, contracts and known
dependency vulnerabilities before releasing. Rebuild images to update dependencies;
automatic yt-dlp upgrades at startup are disabled by default.

---

## 1. Entry points

| From | What it accepts |
|---|---|
| **Private chat** | links, the `mp3` keyword, timestamps `0:10-0:30`, a cookies file, commands |
| **Group chat** | links only (it never joins the conversation) |
| **Mini App** | links + quality/bitrate choice, settings management |

In **LITE** only the middle row remains: the bot works in groups exclusively
and answers a short hint in private.

---

## 2. Access layer (before any work starts)

1. **Chat allow list** — a single switch:
   - **off** (default): the bot works in any chat, everything is available;
   - **on**: only chats from the list, and in private it answers the admin only.
2. **No access tiers** — whoever is allowed gets everything: YouTube, playlists,
   MP3, All-in. Only `admin` stands apart — the Mini App and service commands.
3. **Limits**: links per message, parallel downloads per user and in total.
4. **LITE**: access is decided by `ALLOWED_CHATS` — empty means any group.

---

## 3. Parsing the link

```
message text
   ↓ regex built ONLY from the enabled services
found URLs
   ↓ platform detection (registry of 19 services; All-in is last)
   ↓ playlist expansion (up to the limit)
   ↓ tracking parameters stripped (Instagram ?igsh=…)
   ↓ trim timestamps + quality/bitrate from the Mini App
job queue
```

---

## 4. Engines and fallback chains

Three engines with distinct roles — none duplicates another:

| Engine | Unique role |
|---|---|
| **tikwm** | TikTok photos and carousels |
| **yt-dlp** | video, YouTube, quality ladder, tagged MP3 |
| **Cobalt** | Instagram/Facebook **without cookies**, safety net when an extractor breaks |

**Chains per platform:**

```
TikTok /photo/  :  tikwm → Cobalt → yt-dlp
TikTok video    :  yt-dlp → Cobalt
Instagram       :  Cobalt → yt-dlp (yt-dlp gets public reels without sound)
Facebook        :  [live FB login?] yt-dlp → Cobalt
                   [otherwise]      Cobalt → yt-dlp
YouTube         :  yt-dlp (+PO token, Deno) → Cobalt
Spotify/Deezer  :  public oEmbed (title only) → YouTube search → audio
All-in (rest)   :  yt-dlp
```

**Quality:** the cap is the *short* side (`-S res:H`), so 720p of a vertical
clip is 720x1280; H.264/AAC wins only between formats of the same resolution.
One `yt-dlp -J` preflight picks the format of every rung offline, skips rungs
known to be over the size limit and never fetches the same format twice.
Cookies go to yt-dlp only when the file parses and the link's service login has
not expired.

**Two passes:**

1. **Strict** — every engine must return a complete video **with audio**;
   silent files or "an image instead of a video" are rejected.
2. **Lenient** — runs only if something was rejected for quality; here a silent
   file is accepted as a last resort. If every engine failed outright, this pass
   is skipped instead of wasting time.

---

## 5. Verification before sending

A file never reaches the user until it passes all of this:

```
downloaded file
   ├─ truncated download?      (actual size vs Content-Length)
   ├─ any video stream?        (ffprobe)
   ├─ duration > 0.5 s?        (cuts off "zero-length" broken files)
   ├─ decodes cleanly?         (ffmpeg, for Cobalt files)
   ├─ enough frames?           (when duration is unknown)
   └─ has audio?               (silent → next engine)
        ↓
   failed → next engine in the chain
```

---

## 6. Sending

- **Metadata is mandatory**: width, height, duration, thumbnail,
  `supports_streaming` — without them Telegram shows the video as broken.
- **Flood control**: on 429 it waits `retry_after` and retries; there is also
  a pause between sends to the same chat.
- **Size**: up to **2 GB** through a local Bot API, or 50 MB through the cloud one.
- `file_id` cache — a repeated link is sent instantly (can be turned off).

---

## 7. State and background work

**Stored:**

- SQLite: events (statistics), settings, allow lists. WAL is on, so the panel
  reads while an event is being written; the schema is versioned in
  `PRAGMA user_version` and carried forward by numbered migrations. One
  connection per worker thread, reused.
- cookies — on a volume, permissions 600. Written twice: the Netscape file
  `yt-dlp` wants, and Cobalt's own `cookies.json`, so the fallback engine has
  the same session.
- the `file_id` cache. The key includes the quality, because 480p and 1080p of
  the same link are different files. It is stamped with the Telegram API it
  came from and dropped if that changes — a `file_id` only works on the server
  that issued it. Writes are deferred off the event loop.

**Every N hours** (interval editable in the panel, 2 by default) it checks:

- new versions of yt-dlp / aiogram / Cobalt;
- a new commit in the watched repository (upstream or your fork) — compared
  against the **running** commit, so it never asks for a pointless redeploy;
- cookie expiry — warns N days in advance.

**Per job:** quality, trim, title and the failure reason live in contextvars,
and every entry point starts its own task — that is the whole isolation
mechanism. A job has a deadline (short-form and long YouTube get different
ones) so a slow failure cannot hold a slot, and an engine that fails several
times in a row on one platform is paused for a while. Two people posting the
same link at once produce one download.

**On start and stop:** a self-check reports ffmpeg, Cobalt, the PO-token
provider, the real file limit and whether group privacy is on; leftover work
directories from a previous run are removed. `SIGTERM` stops polling, lets
running jobs finish within a deadline, and flushes the cache.

In **LITE** nothing from the "Stored" list exists: no database, no cache, no
writable cookies. Temporary files live in `/tmp` in RAM.

---

## 8. Containers

| Service | Role |
|---|---|
| **video-bot** | the bot itself + Mini App API |
| **cobalt-api** | the Cobalt engine (local, private) |
| **bgutil-provider** | PO tokens to get past YouTube protection |
| **telegram-bot-api** | local Bot API → 2 GB limit *(profile `bigfiles`)* |
| **cloudflared** | HTTPS tunnel for the Mini App *(profile `miniapp`)* |
| **autoheal** | restarts the bot if it stops answering `/health` |

In **LITE** there are two: `video-bot` and `cobalt-api`. The PO token provider
is enabled with the `youtube` profile if YouTube starts asking for confirmation.

---

## 9. The whole flow at a glance

```
User ──► Telegram ──► s.d.p bot
                         │
                 access + limits
                         │
                    link parsing
                         │
      ┌──────────────────┼──────────────────┐
   tikwm             yt-dlp             Cobalt
      └──────────────────┼──────────────────┘
                 integrity checks
                         │
             metadata + flood control
                         │
User ◄── video / photo / MP3 ◄── Telegram
```
