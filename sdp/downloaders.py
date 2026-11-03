"""Concrete media operations behind the engine adapters.

Dependencies keep configuration and per-job context live without importing the
entry point. Upload failures propagate: retry/fallback must not silently send a
second copy when Telegram may already have accepted the first one.
"""

from dataclasses import dataclass
from typing import Any, Callable
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import FSInputFile, InputMediaPhoto, InputMediaVideo
from pathlib import Path
from sdp.cookie_format import cookie_fingerprint
from sdp.media_metadata import photos_from_dump
import aiohttp
import asyncio
import contextvars
import json
import shutil
import time
import uuid


@dataclass(frozen=True)
class Dependencies:
    _build_ytdlp_args: Callable[..., Any]
    _build_ytdlp_audio_args: Callable[..., Any]
    _ckey: Callable[..., Any]
    _cobalt_once: Callable[..., Any]
    _combined_fmt: Callable[..., Any]
    _count_video_frames: Callable[..., Any]
    _expects_video: Callable[..., Any]
    _ffprobe_json: Callable[..., Any]
    _inflight_lock: Callable[..., Any]
    _is_full_youtube: Callable[..., Any]
    _is_image_file: Callable[..., Any]
    _is_playlist: Callable[..., Any]
    _merge_fmt: Callable[..., Any]
    _platform: Callable[..., Any]
    _run_ytdlp: Callable[..., Any]
    _update_job_progress: Callable[..., Any]
    _with_auth: Callable[..., Any]
    audio_too_enabled: Callable[..., Any]
    cache_del: Callable[..., Any]
    cache_enabled: Callable[..., Any]
    cache_get: Callable[..., Any]
    cache_set: Callable[..., Any]
    capture_process: Callable[..., Any]
    cleanup: Callable[..., Any]
    cobalt_request: Callable[..., Any]
    common_ytdlp: Callable[..., Any]
    cookies_ready: Callable[..., Any]
    cookies_for: Callable[..., Any]
    cobalt_quality: Callable[..., Any]
    ytdlp_preflight: Callable[..., Any]
    ytdlp_pick: Callable[..., Any]
    deliver_file: Callable[..., Any]
    download_file: Callable[..., Any]
    ffmpeg_extract_mp3: Callable[..., Any]
    flag: Callable[..., Any]
    job_stage: Callable[..., Any]
    keep_for_soundtrack: Callable[..., Any]
    make_thumbnail: Callable[..., Any]
    managed_process: Callable[..., Any]
    note_failure: Callable[..., Any]
    probe_tags: Callable[..., Any]
    probe_video: Callable[..., Any]
    send_album_files: Callable[..., Any]
    send_media: Callable[..., Any]
    send_video_with_meta: Callable[..., Any]
    t: Callable[..., Any]
    tikwm_request: Callable[..., Any]
    titles_mode: Callable[..., Any]
    try_ytdlp_send: Callable[..., Any]
    tunable: Callable[..., Any]
    url_is_safe: Callable[..., Any]
    validate_media: Callable[..., Any]
    verify_media: Callable[..., Any]
    ytdlp_audio: Callable[..., Any]
    ytdlp_download: Callable[..., Any]
    ytdlp_playlist_entries: Callable[..., Any]
    get_COBALT_API_URL: Callable[[], Any]
    get_COOKIES_FILE: Callable[[], Any]
    get_MAX_FILE_SIZE: Callable[[], Any]
    get_PROGRESS_TEMPLATE: Callable[[], Any]
    get_PROXY: Callable[[], Any]
    get_TIKTOK_API_HOSTNAME: Callable[[], Any]
    get_TIKWM_API: Callable[[], Any]
    get_USER_AGENT: Callable[[], Any]
    get_VERIFY_DEEP_MAX_SIZE: Callable[[], Any]
    get_WORK_DIR: Callable[[], Any]
    get__ABR: Callable[[], Any]
    get__AUDIO_SRC: Callable[[], Any]
    get__COMMON_YTDLP: Callable[[], Any]
    get__FAIL_REASON: Callable[[], Any]
    get__JOB: Callable[[], Any]
    get__SOFT_REJECT: Callable[[], Any]
    get__TITLE: Callable[[], Any]
    get__TRIM: Callable[[], Any]
    get__title_cache: Callable[[], Any]
    get_download_semaphore: Callable[[], Any]
    get_logger: Callable[[], Any]


# What Cobalt's API accepts for videoQuality. Anything else ("768") is a
# validation error, not a rounding hint.
# Що приймає API Cobalt у videoQuality. Будь-що інше ("768") — помилка
# валідації, а не підказка для округлення.
# The last Cobalt error code inside this job, so a dead Cobalt is not retried.
# Останній код помилки Cobalt у цій джобі — щоб не повторювати мертвий Cobalt.
_COBALT_CODE = contextvars.ContextVar("cobalt_code", default="")
# Set for one retry when a site refused the session from the cookies file:
# a public post often comes through anonymously while the login is dead.
# Ставиться на один повтор, коли сайт не прийняв сесію з cookies: публічний
# пост часто проходить анонімно, поки логін мертвий.
_ANON = contextvars.ContextVar("sdp_anon", default=False)

COBALT_QUALITIES = (4320, 2160, 1440, 1080, 720, 480, 360, 240, 144)


def cobalt_quality_value(height):
    """Snap a height to the closest Cobalt value that does not exceed it."""
    try:
        h = int(height)
    except (TypeError, ValueError):
        return "720"
    if h >= COBALT_QUALITIES[0]:
        return "max"
    return str(next((q for q in COBALT_QUALITIES if q <= h), COBALT_QUALITIES[-1]))


def video_sort(height, prefer_h264=True):
    """yt-dlp -S for a quality rung.

    `res` is min(width, height) — the short side, i.e. what people mean by
    "720p" for a vertical Reel/Short/TikTok too. A `height<=` filter cut away
    exactly that format (720x1280 has height 1280) and fell back to 480p.
    H.264/AAC is preferred only between formats of the same resolution: it
    never lowers the quality, but stops AV1/VP9/Opus reaching Telegram iOS
    when an equally sharp H.264 exists.
    `res` — це min(width, height), коротка сторона, тобто те, що люди звуть
    «720p» і для вертикального Reels/Shorts/TikTok. Фільтр `height<=` відрізав
    саме цей формат (у 720x1280 height = 1280) і падав на 480p.
    H.264/AAC має перевагу лише між форматами однакової роздільності: якість
    від цього не падає, але AV1/VP9/Opus не йдуть у Telegram iOS, коли є
    такий самий за чіткістю H.264.
    """
    spec = "res:%d" % int(height)
    if prefer_h264:
        spec += ",vcodec:h264,acodec:aac"
    return spec


class Downloaders:
    def __init__(self, deps: Dependencies):
        self.deps = deps
        self._session = None
        self._session_loop = None

    def http(self):
        """One shared aiohttp session per event loop.

        A new session per request meant a new TCP/TLS handshake for every
        photo of a 10-item album. The cookie jar is a dummy one: Cobalt, tikwm
        and media CDNs must never see each other's cookies.
        Одна спільна aiohttp-сесія на event loop. Нова сесія на кожен запит
        означала новий TCP/TLS-хендшейк на кожне фото альбому з 10 елементів.
        Cookie jar фіктивний: Cobalt, tikwm і CDN не мають бачити cookies одне
        одного.
        """
        loop = asyncio.get_running_loop()
        if self._session is None or self._session.closed or self._session_loop is not loop:
            self._session = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())
            self._session_loop = loop
        return self._session

    async def close(self):
        session, self._session = self._session, None
        if session is not None and not session.closed:
            await session.close()

    async def ytdlp_playlist_entries(self, url):
        args = [
            "yt-dlp",
            "--flat-playlist",
            "--no-warnings",
            "--playlist-end",
            str(self.deps.tunable("playlist_max")),
            "--print",
            "%(url)s",
        ]
        self.deps._with_auth(args, url)
        args.append(url)
        try:
            out, _ = await self.deps.capture_process(args, timeout=90)
            lines = out.decode("utf-8", "ignore").splitlines()
            return [ln.strip() for ln in lines if ln.strip().startswith("http")][
                : self.deps.tunable("playlist_max")
            ]
        except Exception:
            self.deps.get_logger().warning("playlist expand failed: %s", url)
            return []

    async def expand_targets(self, urls, allow_playlist):
        out = []
        for u in urls:
            if self.deps._is_playlist(u):
                if not allow_playlist:
                    continue
                out.extend(await self.deps.ytdlp_playlist_entries(u) or [])
                continue
            out.append(u)
        seen, res = (set(), [])
        for u in out:
            if u not in seen:
                seen.add(u)
                res.append(u)
        return res[:25]

    async def resolve_redirect(self, url):
        try:
            session = self.http()
            async with session.get(
                url,
                allow_redirects=True,
                timeout=aiohttp.ClientTimeout(total=15),
                headers={"User-Agent": self.deps.get_USER_AGENT()},
            ) as resp:
                return str(resp.url)
        except Exception:
            self.deps.get_logger().warning("Could not resolve redirect for %s", url)
            return url

    def common_ytdlp(self):
        """Base yt-dlp args + the two knobs that can change without a restart."""
        args = list(self.deps.get__COMMON_YTDLP())
        frags = self.deps.tunable("frag_concurrency")
        if frags > 1:
            args += ["--concurrent-fragments", str(frags)]
        if self.deps.flag("ytdlp_sleep"):
            args += [
                "--sleep-requests",
                "1",
                "--min-sleep-interval",
                "1",
                "--max-sleep-interval",
                "3",
            ]
        return args

    def _merge_fmt(self, height):
        """Separate streams merged by ffmpeg, a single file as the fallback.
        The height lives in -S res:H (see video_sort), not in a filter."""
        return "bv*+ba/b"

    def _combined_fmt(self, height):
        """A single file with both tracks first, merging as the fallback."""
        return "b/bv*+ba"

    def _with_auth(self, args, url=None):
        # Only a file that parses and still holds a live session for this
        # service. An empty or broken file made yt-dlp fail on EVERY link
        # ("does not look like a Netscape format cookies file"), and expired
        # cookies are worse than none: the site answers a logged-out page
        # where an anonymous request would have worked.
        # Лише файл, що парситься і ще має живу сесію для цього сервісу.
        # Порожній чи битий файл валив yt-dlp на КОЖНОМУ посиланні, а
        # прострочені cookies гірші за відсутні: сайт віддає сторінку
        # «розлогінено» там, де анонімний запит спрацював би.
        if self.deps.get_COOKIES_FILE() and not _ANON.get() and self.deps.cookies_for(url):
            args += ["--cookies", self.deps.get_COOKIES_FILE()]
        if self.deps.get_PROXY():
            args += ["--proxy", self.deps.get_PROXY()]
        if url and self.deps.get_TIKTOK_API_HOSTNAME() and ("tiktok" in url.lower()):
            args += [
                "--extractor-args",
                "tiktok:api_hostname=" + self.deps.get_TIKTOK_API_HOSTNAME(),
            ]
        return args

    def _build_ytdlp_args(self, url, out_template, fmt, height=None, info=None):
        args = [
            "yt-dlp",
            "-f",
            fmt,
        ]
        if height:
            args += ["-S", video_sort(height, self.deps.flag("prefer_h264"))]
        args += [
            "--merge-output-format",
            "mp4",
            "-o",
            out_template,
        ] + self.deps.common_ytdlp()
        self.deps._with_auth(args, url)
        trim = self.deps.get__TRIM().get()
        if trim:
            args += [
                "--download-sections",
                "*%d-%d" % (trim[0], trim[1]),
                "--force-keyframes-at-cuts",
            ]
        # A preflight already extracted the page: reuse it instead of asking
        # the site again for every rung. One argument, so the progress
        # options can still be slotted in before the last item.
        # Preflight уже розібрав сторінку: беремо його, а не питаємо сайт
        # заново на кожній сходинці. Один аргумент, щоб опції прогресу можна
        # було вставити перед останнім елементом.
        args.append("--load-info-json=" + str(info) if info else url)
        return args

    def _build_ytdlp_audio_args(self, url, out_template):
        args = [
            "yt-dlp",
            "-f",
            "bestaudio/best",
            "-x",
            "--audio-format",
            "mp3",
            "--audio-quality",
            str(self.deps.get__ABR().get()) + "K" if self.deps.get__ABR().get() else "0",
            "--embed-metadata",
            "-o",
            out_template,
        ] + self.deps.common_ytdlp()
        self.deps._with_auth(args, url)
        trim = self.deps.get__TRIM().get()
        if trim:
            args += [
                "--download-sections",
                "*%d-%d" % (trim[0], trim[1]),
                "--force-keyframes-at-cuts",
            ]
        args.append(url)
        return args

    async def _run_ytdlp(self, args, work_dir, label, url):
        job = self.deps.get__JOB().get()
        if job is not None:
            args = [a for a in args if a != "--no-progress"]
            tail_url = args[-1]
            args = args[:-1] + [
                "--newline",
                "--progress-template",
                self.deps.get_PROGRESS_TEMPLATE(),
                tail_url,
            ]
            job["status"] = "downloading"
            job["updated"] = time.time()
        timeout = 1800 if self.deps._is_full_youtube(url) else 600
        async with self.deps.get_download_semaphore():
            self.deps.get_logger().info("yt-dlp %s: %s", label, url)
            stderr_buf = []
            try:
                async with self.deps.managed_process(
                    args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
                ) as proc:

                    async def _drain_stdout():
                        buf = b""
                        while True:
                            chunk = await proc.stdout.read(512)
                            if not chunk:
                                break
                            buf = (buf + chunk).replace(b"\r", b"\n")
                            while b"\n" in buf:
                                raw, buf = buf.split(b"\n", 1)
                                if job is not None:
                                    self.deps._update_job_progress(
                                        job, raw.decode("utf-8", "ignore")
                                    )
                            buf = buf[-65536:]

                    async def _drain_stderr():
                        while True:
                            chunk = await proc.stderr.read(4096)
                            if not chunk:
                                break
                            stderr_buf.append(chunk)
                            if len(stderr_buf) > 16:
                                del stderr_buf[0]

                    await asyncio.wait_for(
                        asyncio.gather(_drain_stdout(), _drain_stderr()), timeout=timeout
                    )
                    await asyncio.wait_for(proc.wait(), timeout=30)
            except asyncio.CancelledError:
                shutil.rmtree(work_dir, ignore_errors=True)
                raise
            except asyncio.TimeoutError:
                shutil.rmtree(work_dir, ignore_errors=True)
                return (None, self.deps.t("err_timeout"))
            except Exception as exc:
                shutil.rmtree(work_dir, ignore_errors=True)
                self.deps.get_logger().exception("yt-dlp launch error")
                return (None, self.deps.t("err_internal", err=exc))
        if proc.returncode != 0:
            shutil.rmtree(work_dir, ignore_errors=True)
            err = b"".join(stderr_buf).decode("utf-8", "ignore").strip().splitlines()
            self.deps.get_logger().warning("yt-dlp fail (%s): %s", url, err[-1] if err else "?")
            return (None, self.deps.t(self.deps.note_failure(" ".join(err[-4:]))))
        files = [p for p in work_dir.iterdir() if p.is_file()]
        if not files:
            shutil.rmtree(work_dir, ignore_errors=True)
            return (None, self.deps.t("err_nofile"))
        return (max(files, key=lambda p: p.stat().st_size), None)

    async def ytdlp_download(self, url, height, fmt=None, info=None):
        work_dir = Path(self.deps.get_WORK_DIR()) / ("vbot_" + uuid.uuid4().hex)
        work_dir.mkdir(parents=True, exist_ok=True)
        out_template = str(work_dir / "%(id)s.%(ext)s")
        return await self.deps._run_ytdlp(
            self.deps._build_ytdlp_args(
                url, out_template, fmt or self.deps._merge_fmt(height), height, info
            ),
            work_dir,
            "%dp" % height,
            url,
        )

    async def ytdlp_preflight(self, url):
        """Extract the page once (-J) and keep the JSON for every later step.

        Returns the path of the info JSON; None when it does not apply (off,
        a playlist/carousel); False when the page itself could not be read —
        then a lower rung cannot help, the same extraction fails again.
        Шлях до info JSON; None — не застосовується (вимкнено,
        плейлист/карусель); False — сторінку не вдалося прочитати, і нижча
        сходинка не допоможе: та сама екстракція впаде знову.
        Розбирає сторінку один раз (-J) і зберігає JSON для всіх наступних
        кроків. None — коли не варто (плейлист/карусель, збій): тоді йде
        звичайне завантаження і повідомляє помилку як раніше.
        """
        if not self.deps.flag("ytdlp_preflight"):
            return None
        work_dir = Path(self.deps.get_WORK_DIR()) / ("vbot_info_" + uuid.uuid4().hex)
        work_dir.mkdir(parents=True, exist_ok=True)
        args = ["yt-dlp", "-J", "--skip-download"] + self.deps.common_ytdlp()
        self.deps._with_auth(args, url)
        args.append(url)
        try:
            out, _ = await self.deps.capture_process(args, timeout=120)
            data = json.loads((out or b"").decode("utf-8", "ignore") or "{}")
        except Exception:
            self.deps.get_logger().info("preflight failed, plain download: %s", url)
            shutil.rmtree(work_dir, ignore_errors=True)
            return False
        if not isinstance(data, dict) or data.get("_type", "video") != "video" \
                or not data.get("formats"):
            shutil.rmtree(work_dir, ignore_errors=True)
            return None
        path = work_dir / "info.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    async def ytdlp_pick(self, info, height, fmt):
        """Let yt-dlp itself choose the format for a rung, offline.

        Returns {"format_id", "size", "width", "height", "vcodec", "acodec"}
        or None. Uses the same selector and sort as the download, so what is
        measured here is exactly what would be fetched — no reimplementation
        of yt-dlp's format logic.
        Нехай сам yt-dlp вибере формат для сходинки, без мережі. Той самий
        селектор і сортування, що й у завантаженні, тож поміряне тут — рівно
        те, що качалося б.
        """
        args = [
            "yt-dlp", "--load-info-json=" + str(info), "--simulate", "--no-warnings",
            "-f", fmt, "-S", video_sort(height, self.deps.flag("prefer_h264")),
            "--print",
            "%(format_id)s|%(filesize,filesize_approx)s|%(width)s|%(height)s"
            "|%(vcodec)s|%(acodec)s",
        ]
        try:
            out, _ = await self.deps.capture_process(args, timeout=60)
        except Exception:
            return None
        lines = [ln for ln in (out or b"").decode("utf-8", "ignore").splitlines() if "|" in ln]
        if not lines:
            return None
        parts = lines[-1].strip().split("|")
        if len(parts) != 6 or not parts[0] or parts[0] == "NA":
            return None

        def _int(x):
            try:
                return int(float(x))
            except (TypeError, ValueError):
                return None

        return {
            "format_id": parts[0],
            "size": _int(parts[1]),
            "width": _int(parts[2]),
            "height": _int(parts[3]),
            "vcodec": parts[4],
            "acodec": parts[5],
        }

    def keep_for_soundtrack(self, path):
        """Move the sent file aside instead of deleting it right away.

        TikTok throttles a second extraction of the same post moments later and
        replies with something yt-dlp cannot parse ("Unexpected response from
        webpage request"), so the video went through while the separate MP3 failed.
        ffmpeg on the file we already hold needs no network at all.
        TikTok притискає повторне видобування того самого поста за кілька секунд і
        віддає щось, чого yt-dlp не розбирає ("Unexpected response from webpage
        request"): відео йшло, а окремий MP3 падав. ffmpeg по вже наявному файлу
        не ходить у мережу взагалі.
        """
        if path is None or not self.deps.audio_too_enabled():
            return
        try:
            keep = Path(self.deps.get_WORK_DIR()) / ("vbot_snd_" + uuid.uuid4().hex + path.suffix)
            shutil.move(str(path), str(keep))
            self.deps.get__AUDIO_SRC().set(keep)
        except Exception:
            self.deps.get_logger().info("could not keep the file for the soundtrack")

    async def ffmpeg_extract_mp3(self, src):
        """Cut an MP3 out of a local file. Returns the path or None."""
        await self.deps.job_stage("processing")
        out = src.with_name(src.stem + "-audio.mp3")
        args = [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-i",
            str(src),
            "-vn",
            "-acodec",
            "libmp3lame",
            "-b:a",
            "%dk" % (self.deps.get__ABR().get() or 192),
        ]
        title = self.deps.get__TITLE().get()
        if title:
            args += ["-metadata", "title=" + title[:120]]
        args.append(str(out))
        try:
            async with self.deps.managed_process(
                args, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
            ) as proc:
                _, err = await asyncio.wait_for(proc.communicate(), timeout=120)
            if proc.returncode == 0 and out.exists() and (out.stat().st_size > 0):
                return out
            self.deps.get_logger().info(
                "ffmpeg gave no audio: %s", (err or b"").decode("utf-8", "ignore")[:200]
            )
        except Exception:
            self.deps.get_logger().info("ffmpeg audio extraction failed")
        return None

    async def ytdlp_audio(self, url):
        work_dir = Path(self.deps.get_WORK_DIR()) / ("vbot_" + uuid.uuid4().hex)
        work_dir.mkdir(parents=True, exist_ok=True)
        out_template = str(work_dir / "%(id)s.%(ext)s")
        return await self.deps._run_ytdlp(
            self.deps._build_ytdlp_audio_args(url, out_template), work_dir, "audio", url
        )

    def cleanup(self, path):
        if path is None:
            return
        try:
            parent = path.parent
            if parent.exists() and parent.name.startswith("vbot_"):
                shutil.rmtree(parent, ignore_errors=True)
            elif path.exists():
                path.unlink(missing_ok=True)
        except Exception:
            self.deps.get_logger().exception("Cleanup failed for %s", path)

    async def _ffprobe_json(self, path, entries):
        cmd = ["ffprobe", "-v", "error", "-show_entries", entries, "-of", "json", str(path)]
        out, _ = await self.deps.capture_process(cmd, timeout=30)
        return json.loads(out or b"{}")

    async def _count_video_frames(self, path):
        """Count decoded video frames (ffprobe -count_frames). -1 = unknown/error."""
        cmd = [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-count_frames",
            "-show_entries",
            "stream=nb_read_frames",
            "-of",
            "default=nokey=1:noprint_wrappers=1",
            str(path),
        ]
        try:
            out, _ = await self.deps.capture_process(cmd, timeout=60)
            txt = (out or b"").decode("utf-8", "ignore").strip()
            return int(txt) if txt.isdigit() else -1
        except Exception:
            return -1

    async def validate_media(self, path, deep=None):
        """Return "ok" (video+audio, decodes clean), "no_audio", or "bad" (corrupt).
        deep=True forces a full-file decode + strict duration/frame checks — used for
        Cobalt/third-party items, which are small and prone to truncation."""
        await self.deps.job_stage("processing")
        if deep is None:
            deep = self.deps.flag("verify_deep")
        if deep and self.deps.get_VERIFY_DEEP_MAX_SIZE():
            try:
                if path.stat().st_size > self.deps.get_VERIFY_DEEP_MAX_SIZE():
                    self.deps.get_logger().info(
                        "Skipping the deep decode of a %d MB file",
                        path.stat().st_size // 1024 // 1024,
                    )
                    deep = False
            except OSError:
                pass
        try:
            data = await self.deps._ffprobe_json(path, "stream=codec_type,duration:format=duration")
            streams = data.get("streams", [])
            types = [s.get("codec_type") for s in streams]
        except Exception:
            return "bad"
        if "video" not in types:
            return "bad"

        def _f(x):
            try:
                return float(x)
            except (TypeError, ValueError):
                return None

        dur = _f((data.get("format", {}) or {}).get("duration"))
        if dur is None:
            vs = next((s for s in streams if s.get("codec_type") == "video"), {})
            dur = _f(vs.get("duration"))
        if dur is not None and dur < 0.5:
            self.deps.get_logger().warning(
                "Rejecting near-zero duration (%.2fs): %s", dur, path.name
            )
            return "bad"
        if self.deps.verify_media():
            if deep:
                cmd = ["ffmpeg", "-v", "error", "-xerror", "-i", str(path), "-f", "null", "-"]
            else:
                cmd = [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-xerror",
                    "-sseof",
                    "-3",
                    "-i",
                    str(path),
                    "-f",
                    "null",
                    "-",
                ]
            try:
                async with self.deps.managed_process(
                    cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
                ) as proc:
                    _, err = await asyncio.wait_for(proc.communicate(), timeout=120)
                if proc.returncode != 0 or (err and err.strip()):
                    self.deps.get_logger().warning(
                        "Decode errors in %s: %s", path.name, (err or b"")[:150]
                    )
                    return "bad"
            except Exception:
                return "bad"
        if deep and dur is None:
            nb = await self.deps._count_video_frames(path)
            if 0 <= nb < 3:
                self.deps.get_logger().warning(
                    "Rejecting near-empty video (%d frames): %s", nb, path.name
                )
                return "bad"
        return "ok" if "audio" in types else "no_audio"

    async def probe_video(self, path):
        """Return (width, height, duration_seconds) or (None, None, None)."""
        try:
            data = await self.deps._ffprobe_json(path, "stream=width,height:format=duration")
            stream = next((s for s in data.get("streams", []) if s.get("width")), {})
            dur = data.get("format", {}).get("duration")
            return (stream.get("width"), stream.get("height"), int(float(dur)) if dur else None)
        except Exception:
            return (None, None, None)

    async def probe_tags(self, path):
        """Return (title, artist) from the file's metadata tags."""
        try:
            data = await self.deps._ffprobe_json(path, "format_tags=title,artist,album")
            tags = (data.get("format", {}) or {}).get("tags", {}) or {}
            return (tags.get("title"), tags.get("artist"))
        except Exception:
            return (None, None)

    async def make_thumbnail(self, path, tmp_dir):
        """Extract a JPEG thumbnail (<=320px) for a nicer Telegram preview."""
        thumb = tmp_dir / "thumb.jpg"
        cmd = [
            "ffmpeg",
            "-y",
            "-ss",
            "00:00:01.000",
            "-i",
            str(path),
            "-vframes",
            "1",
            "-vf",
            "scale=320:-2",
            str(thumb),
        ]
        try:
            await self.deps.capture_process(cmd, timeout=30)
            if thumb.exists() and 0 < thumb.stat().st_size <= 200 * 1024:
                return thumb
        except Exception:
            pass
        return None

    async def send_video_with_meta(self, message, path):
        """Send a video with width/height/duration + thumbnail. Returns sent Message."""
        if self.deps.flag("thumbnails"):
            (width, height, duration), thumb = await asyncio.gather(
                self.deps.probe_video(path), self.deps.make_thumbnail(path, path.parent)
            )
        else:
            width, height, duration = await self.deps.probe_video(path)
            thumb = None
        kwargs = {"disable_notification": True, "supports_streaming": True}
        cap = self.deps.get__TITLE().get()
        if cap:
            kwargs["caption"] = cap[:1000]
        if width:
            kwargs["width"] = width
        if height:
            kwargs["height"] = height
        if duration:
            kwargs["duration"] = duration
        if thumb:
            kwargs["thumbnail"] = FSInputFile(thumb)
        job = self.deps.get__JOB().get()
        if job is not None and width and height:
            # What actually arrived, shown in the history: "1080p" means the
            # short side, like everywhere else in the bot.
            # Що фактично прийшло — показується в історії: «1080p» означає
            # коротку сторону, як і скрізь у боті.
            job["resolution"] = "%dx%d" % (width, height)

        async def upload():
            sent = await message.reply_video(FSInputFile(path), **kwargs)
            return sent

        sent = await self.deps.deliver_file(upload, path, "video")
        job = self.deps.get__JOB().get()
        if job is not None:
            try:
                job["size"] = path.stat().st_size
            except Exception:
                pass
            v = getattr(sent, "video", None)
            if v is not None:
                th = getattr(v, "thumbnail", None)
                job["thumb"] = getattr(th, "file_id", None)
        return sent

    async def cobalt_request(self, url, api_url=None):
        payload = {
            "url": url,
            # The quality this job actually wants (manual choice / long-video
            # cap), not the global short-video cap: a manual 1080/2160 for
            # Instagram/Facebook used to arrive at Cobalt as "720".
            # Якість, яку хоче саме ця джоба (ручний вибір / кап довгого
            # відео), а не глобальний кап коротких: ручні 1080/2160 для
            # Instagram/Facebook доходили до Cobalt як "720".
            "videoQuality": cobalt_quality_value(self.deps.cobalt_quality()),
            "filenameStyle": "basic",
            "localProcessing": "disabled",
        }
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        try:
            session = self.http()
            async with session.post(
                (api_url or self.deps.get_COBALT_API_URL()).rstrip("/") + "/",
                json=payload,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=60),
            ) as resp:
                return await resp.json(content_type=None)
        except (aiohttp.ClientConnectorError, ConnectionRefusedError) as exc:
            # The service is not there at all — retrying in 3 s will not
            # bring it up. Distinct from "the post did not come out".
            # Сервісу просто немає — повтор через 3 с його не підніме.
            # Відрізняється від «пост не вийшов».
            self.deps.get_logger().warning("Cobalt unreachable: %s", exc)
            return {"status": "error", "error": {"code": "sdp.unreachable"}}
        except Exception:
            self.deps.get_logger().exception("Cobalt request failed")
            return None

    async def download_file(self, url, path, attempts=3):
        """GET a media URL into `path` with a size cap. Retries network blips.

        One dropped connection used to silently cost an album item.
        Один обрив з'єднання раніше тихо коштував елемента альбому.
        """
        if not await self.deps.url_is_safe(url, internal_ok=True):
            return False
        for attempt in range(max(1, attempts)):
            result = await self._download_once(url, path)
            if result is not None:
                return result
            if attempt + 1 < attempts:
                await asyncio.sleep(0.5 * (2 ** attempt))
        return False

    async def _download_once(self, url, path):
        """True/False = final answer, None = transient failure, worth retrying."""
        try:
            session = self.http()
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=180)) as resp:
                if resp.status in (429, 500, 502, 503, 504):
                    return None
                if resp.status != 200:
                    return False
                expected = int(resp.headers.get("Content-Length") or 0)
                if expected and expected > self.deps.get_MAX_FILE_SIZE():
                    self.deps.get_logger().warning(
                        "Refusing %d MB from %s: over the limit", expected // 1024 // 1024, url
                    )
                    return False
                written = 0
                with open(path, "wb") as f:
                    async for chunk in resp.content.iter_chunked(65536):
                        written += len(chunk)
                        if written > self.deps.get_MAX_FILE_SIZE():
                            self.deps.get_logger().warning(
                                "Cut off %s: passed the %d MB limit mid-stream",
                                url,
                                self.deps.get_MAX_FILE_SIZE() // 1024 // 1024,
                            )
                            return False
                        f.write(chunk)
            size = path.stat().st_size if path.exists() else 0
            if size <= 0:
                return False
            if expected and size < expected:
                self.deps.get_logger().warning(
                    "Truncated download (%d/%d bytes): %s", size, expected, url
                )
                return None
            return True
        except (aiohttp.ClientError, asyncio.TimeoutError, ConnectionError):
            self.deps.get_logger().warning("File download blip, will retry: %s", url)
            return None
        except Exception:
            self.deps.get_logger().exception("File download failed: %s", url)
            return False

    def _chunked(self, seq, n):
        for i in range(0, len(seq), n):
            yield seq[i : i + n]

    def _is_image_file(self, path):
        """Detect an image by magic bytes (JPEG/PNG/GIF/WEBP)."""
        try:
            with open(path, "rb") as f:
                head = f.read(12)
        except Exception:
            return False
        return (
            head[:3] == b"\xff\xd8\xff"
            or head[:8] == b"\x89PNG\r\n\x1a\n"
            or head[:4] == b"GIF8"
            or (head[:4] == b"RIFF" and head[8:12] == b"WEBP")
        )

    async def send_media(self, bot, message, items, source, strict=False, video_only=False):
        """Download `items` [(type, url)] and send them as an album. No audio track.

        video_only: the link is a reel/short/video, so a picture is never an
        acceptable answer — not even in the lenient pass. Without it, a reel
        for which Cobalt handed back only the cover image was rejected in the
        strict pass and then sent as a photo in the lenient one.
        """
        if not items:
            return False
        tmp = Path(self.deps.get_WORK_DIR()) / ("vbot_" + uuid.uuid4().hex)
        tmp.mkdir(parents=True, exist_ok=True)
        try:
            media = []
            _vmeta = {}
            skipped_big = 0
            # Fetch the items of an album side by side (3 at a time) instead of
            # one after another; order and every check below stay the same.
            # Качаємо елементи альбому паралельно (по 3), а не по черзі;
            # порядок і всі перевірки нижче не змінюються.
            gate = asyncio.Semaphore(3)

            async def _fetch(idx, link):
                async with gate:
                    return await self.deps.download_file(link, tmp / ("item_%d" % idx))

            fetched = await asyncio.gather(
                *(_fetch(idx, link) for idx, (_, link) in enumerate(items) if link)
            )
            fetched = dict(zip((idx for idx, (_, link) in enumerate(items) if link), fetched))
            for idx, (mtype, link) in enumerate(items):
                if not link:
                    continue
                path = tmp / ("item_%d" % idx)
                if mtype == "photo":
                    if not fetched.get(idx):
                        continue
                    if path.stat().st_size > self.deps.get_MAX_FILE_SIZE():
                        skipped_big += 1
                        continue
                    media.append(InputMediaPhoto(media=FSInputFile(path)))
                    continue
                ok = False
                for attempt in range(3):
                    if attempt == 0:
                        if not fetched.get(idx):
                            continue
                    elif not await self.deps.download_file(link, path):
                        continue
                    if path.stat().st_size > self.deps.get_MAX_FILE_SIZE():
                        skipped_big += 1
                        break
                    if self.deps._is_image_file(path):
                        if strict or video_only:
                            self.deps.get_logger().warning(
                                "%s returned an image for a video URL: %s", source, link
                            )
                            self.deps.get__SOFT_REJECT().set(True)
                            return False
                        media.append(InputMediaPhoto(media=FSInputFile(path)))
                        ok = False
                        break
                    code = await self.deps.validate_media(path, deep=True)
                    if code == "ok" or (code == "no_audio" and (not strict)):
                        ok = True
                        break
                    if code == "no_audio":
                        self.deps.get_logger().warning(
                            "%s returned a silent video, trying another engine: %s", source, link
                        )
                        self.deps.get__SOFT_REJECT().set(True)
                        return False
                    self.deps.get_logger().warning(
                        "%s video corrupt, retry %d/3: %s", source, attempt + 1, link
                    )
                if ok:
                    w, h, dur = await self.deps.probe_video(path)
                    thumb = (
                        await self.deps.make_thumbnail(path, tmp)
                        if self.deps.flag("thumbnails")
                        else None
                    )
                    vkw = {"supports_streaming": True}
                    if w:
                        vkw["width"] = w
                    if h:
                        vkw["height"] = h
                    if dur:
                        vkw["duration"] = dur
                    if thumb:
                        vkw["thumbnail"] = FSInputFile(thumb)
                    media.append(InputMediaVideo(media=FSInputFile(path), **vkw))
                    _vmeta[id(media[-1])] = vkw
            if not media:
                if skipped_big:
                    await message.reply(
                        self.deps.t(
                            "too_big_media", mb=self.deps.get_MAX_FILE_SIZE() // 1024 // 1024
                        )
                    )
                    return True
                return False
            await self.deps.send_album_files(message, media)
            self.deps.get_logger().info(
                "%s sent %d item(s) for %s", source, len(media), message.chat.id
            )
            return True
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    async def ytdlp_photos(self, url):
        """Image URLs of a post that carries no video at all. [] if there are none.

        An Instagram photo post — single or a carousel — makes every video engine
        give up: yt-dlp reports "No video formats found!" and Cobalt answers
        error.api.fetch.empty. The post is still perfectly readable, it simply has
        pictures instead of a video, so we ask yt-dlp for the metadata with
        --ignore-no-formats-error (without it the same error stops the dump too)
        and take the largest thumbnail of every entry.
        Фото-пост в Instagram — одиничний чи карусель — валить усі відео-рушії:
        yt-dlp каже "No video formats found!", Cobalt — error.api.fetch.empty.
        Пост при цьому цілком читабельний, просто в ньому картинки замість відео,
        тому просимо метадані з --ignore-no-formats-error (без нього та сама
        помилка обриває і дамп) і беремо найбільшу мініатюру кожного елемента.
        """
        args = [
            "yt-dlp",
            "--dump-single-json",
            "--skip-download",
            "--no-warnings",
            "--ignore-no-formats-error",
            "--yes-playlist",
        ] + self.deps.common_ytdlp()
        self.deps._with_auth(args, url)
        args.append(url)
        try:
            out, _ = await self.deps.capture_process(args, timeout=60)
            data = json.loads((out or b"{}").decode("utf-8", "ignore") or "{}")
        except Exception:
            data = None
        photos = photos_from_dump(data)[: self.deps.tunable("playlist_max")] if data else []
        if not photos and not _ANON.get() and self.deps.get_COOKIES_FILE() \
                and self.deps.cookies_for(url):
            # A dead Instagram session fails even a public photo post
            # ("Failed to parse JSON"); anonymously the same post reads fine.
            # Мертва сесія Instagram валить навіть публічний фото-пост;
            # анонімно той самий пост читається нормально.
            self.deps.get_logger().info("photo lookup without cookies: %s", url)
            token = _ANON.set(True)
            try:
                return await self.ytdlp_photos(url)
            finally:
                _ANON.reset(token)
        if not photos:
            self.deps.get_logger().info("photo lookup failed: %s", url)
        return photos

    async def fetch_title(self, url):
        """Ask yt-dlp for the title only (no download). Returns None on failure."""
        try:
            session_key = (
                cookie_fingerprint(Path(self.deps.get_COOKIES_FILE()).read_text(encoding="utf-8"))
                if self.deps.cookies_ready()
                else ""
            )
        except OSError:
            session_key = ""
        key = (url, session_key)
        cached = self.deps.get__title_cache().get(key)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        args = [
            "yt-dlp",
            "--no-playlist",
            "--skip-download",
            "--no-warnings",
            "--print",
            "%(title)s",
        ] + self.deps.common_ytdlp()
        self.deps._with_auth(args, url)
        args.append(url)
        try:
            out, _ = await self.deps.capture_process(args, timeout=45)
            title = (out or b"").decode("utf-8", "ignore").strip().splitlines()
            title = title[0].strip() if title else ""
            if title and title.upper() != "NA":
                if len(self.deps.get__title_cache()) >= 256:
                    self.deps.get__title_cache().pop(next(iter(self.deps.get__title_cache())))
                self.deps.get__title_cache()[key] = (time.monotonic() + 300, title[:200])
                return title[:200]
        except Exception:
            self.deps.get_logger().info("title lookup failed: %s", url)
        return None

    def want_title(self, message):
        mode = self.deps.titles_mode()
        if mode == "off":
            return False
        if mode == "all":
            return True
        return getattr(getattr(message, "chat", None), "type", None) == ChatType.PRIVATE

    async def resolve_track_title(self, url):
        """Read the PUBLIC title/artist of a Spotify/Deezer track via oEmbed.
        No login, no DRM — we only learn what the song is called."""
        plat = self.deps._platform(url)
        api = None
        if plat == "spotify":
            api = "https://open.spotify.com/oembed?url=" + url
        elif plat == "deezer":
            api = "https://api.deezer.com/oembed?url=" + url
        if not api:
            return None
        try:
            session = self.http()
            async with session.get(
                api,
                headers={"User-Agent": self.deps.get_USER_AGENT()},
                timeout=aiohttp.ClientTimeout(total=20),
            ) as resp:
                if resp.status != 200:
                    self.deps.get_logger().info("oEmbed HTTP %s for %s", resp.status, url)
                    return None
                data = await resp.json(content_type=None)
        except Exception:
            self.deps.get_logger().warning("oEmbed lookup failed for %s", url)
            return None
        title = (data or {}).get("title")
        if not title:
            return None
        author = (data or {}).get("author_name") or ""
        query = ("%s %s" % (title, author)).strip()
        self.deps.get_logger().info("Resolved track: %s", query)
        return query

    async def handle_cobalt(self, bot, message, url, api_url=None, strict=False, retries=None):
        """Try Cobalt; on a broken/empty answer retry the same request after a pause
        (Instagram frequently serves a good file a few seconds later)."""
        attempts = max(1, self.deps.tunable("cobalt_retries") if retries is None else retries)
        for attempt in range(attempts):
            _COBALT_CODE.set("")
            if await self.deps._cobalt_once(bot, message, url, api_url, strict):
                return True
            if _COBALT_CODE.get() == "sdp.unreachable" or \
                    self.deps.get__FAIL_REASON().get() in {
                        "err_private", "err_age", "err_geo", "err_gone", "err_rate"}:
                # A missing service or a verdict about the post itself:
                # waiting and asking again gives the same answer.
                # Сервісу немає, або це вердикт про сам пост: чекати й
                # питати знову — та сама відповідь.
                break
            if attempt + 1 < attempts:
                self.deps.get_logger().info(
                    "Cobalt attempt %d/%d failed, retrying in %.1fs: %s",
                    attempt + 1,
                    attempts,
                    self.deps.tunable("cobalt_retry_delay"),
                    url,
                )
                await asyncio.sleep(self.deps.tunable("cobalt_retry_delay"))
        return False

    async def _cobalt_once(self, bot, message, url, api_url=None, strict=False):
        data = await self.deps.cobalt_request(url, api_url)
        if not data or data.get("status") == "error":
            code = ""
            if data and isinstance(data.get("error"), dict):
                code = data["error"].get("code", "")
            _COBALT_CODE.set(code)
            self.deps.get_logger().warning("Cobalt error for %s: %s", url, code or "no response")
            if code and code != "sdp.unreachable":
                # error.api.content.post.private & co. carry the real reason;
                # without this the user saw a generic failure and five private
                # posts in a row paused Cobalt for public ones too.
                # error.api.content.post.private тощо несуть справжню причину;
                # без цього користувач бачив загальну помилку, а п'ять
                # приватних постів поспіль вимикали Cobalt і для публічних.
                self.deps.note_failure(code)
            return False
        status = data.get("status")
        self.deps.get_logger().info("Cobalt status=%s for %s", status, url)
        items = []
        if status == "picker":
            for it in data.get("picker", []):
                items.append((it.get("type", "photo"), it.get("url")))
        elif status in ("tunnel", "redirect"):
            items.append(("video", data.get("url")))
        elif status == "local-processing":
            self.deps.get_logger().warning(
                "Cobalt returned local-processing for %s: the instance forces on-device merging (FORCE_LOCAL_PROCESSING). Set it to 'never'.",
                url,
            )
            return False
        else:
            self.deps.get_logger().warning("Cobalt unsupported status=%s for %s", status, url)
            return False
        expects_video = self.deps._expects_video(url)
        return await self.deps.send_media(
            bot, message, items, "Cobalt",
            strict=strict and expects_video, video_only=expects_video,
        )

    async def tikwm_request(self, url):
        try:
            session = self.http()
            async with session.get(
                self.deps.get_TIKWM_API(),
                params={"url": url, "hd": "1"},
                headers={"User-Agent": self.deps.get_USER_AGENT()},
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json(content_type=None)
                if not isinstance(data, dict) or data.get("code") != 0:
                    self.deps.get_logger().warning(
                        "tikwm code=%s msg=%s",
                        (data or {}).get("code"),
                        (data or {}).get("msg"),
                    )
                    return None
                return data
        except Exception:
            self.deps.get_logger().exception("tikwm request failed")
            return None

    async def handle_tikwm(self, bot, message, url):
        data = await self.deps.tikwm_request(url)
        if not data:
            return False
        d = data.get("data") or {}
        images = d.get("images") or []
        if not images:
            return False
        items = [("photo", u) for u in images]
        return await self.deps.send_media(bot, message, items, "tikwm")

    async def try_ytdlp_send(self, bot, message, dl_url, ladder, prefer_merge, allow_silent=True):
        """One pass with the cookies file; if Instagram refused that session,
        one more pass without it (see _ANON)."""
        result = await self._try_ytdlp_send_once(
            bot, message, dl_url, ladder, prefer_merge, allow_silent)
        if result[0] == "fail" and self._retry_anonymously(dl_url):
            token = _ANON.set(True)
            try:
                self.deps.get__FAIL_REASON().set(None)
                result = await self._try_ytdlp_send_once(
                    bot, message, dl_url, ladder, prefer_merge, allow_silent)
            finally:
                _ANON.reset(token)
        return result

    def _retry_anonymously(self, url):
        if _ANON.get() or self.deps.get__FAIL_REASON().get() != "err_ig_blocked":
            return False
        if not (self.deps.get_COOKIES_FILE() and self.deps.cookies_for(url)):
            return False
        self.deps.get_logger().info("Session refused, trying without cookies: %s", url)
        return True

    async def _try_ytdlp_send_once(self, bot, message, dl_url, ladder, prefer_merge,
                                   allow_silent=True):
        """
        Download a video, VERIFY it plays (video+audio, not corrupt), and send it.
        Re-downloads (lower quality) if the file is broken or too big — better
        slow than a broken file. Never sends a corrupt file.

        With a preflight (one `yt-dlp -J`), yt-dlp picks the format of every
        rung offline first, so a rung that is known to be over the size limit
        is skipped instead of downloaded and thrown away, the same format is
        never fetched twice, and a source with no audio at all is recognised
        before any download.
        З preflight (один `yt-dlp -J`) yt-dlp спершу офлайн вибирає формат
        кожної сходинки: відома завелика сходинка пропускається, а не
        качається на смітник, той самий формат не качається двічі, а джерело
        взагалі без звуку видно ще до завантаження.

        Returns (status, sent_message): status in
        {'sent', 'sent_silent', 'toobig', 'fail'}.
        """
        video = None
        best_effort = None
        saw_toobig = False
        info = None
        try:
            fmt_order = (
                (self.deps._merge_fmt, self.deps._combined_fmt)
                if prefer_merge
                else (self.deps._combined_fmt, self.deps._merge_fmt)
            )
            info = await self.deps.ytdlp_preflight(dl_url)
            unreadable = info is False
            info = info or None
            trimmed = bool(self.deps.get__TRIM().get())
            limit = self.deps.get_MAX_FILE_SIZE()
            tried = set()
            for height in ladder:
                plan = None
                if info is not None:
                    pick = await self.deps.ytdlp_pick(info, height, fmt_order[0](height))
                    if pick is not None:
                        if pick["format_id"] in tried:
                            continue            # a lower rung chose the same file
                        tried.add(pick["format_id"])
                        if pick["size"] and not trimmed and pick["size"] > limit:
                            self.deps.get_logger().info(
                                "%dp is ~%d MB, over the limit — next rung without downloading",
                                height, pick["size"] // 1024 // 1024,
                            )
                            saw_toobig = True
                            continue
                        if pick["acodec"] == "none" and not allow_silent:
                            # Every format of this source is video-only
                            # (Instagram via yt-dlp): another engine may add
                            # the audio — do not even download it.
                            # Усі формати джерела без звуку (Instagram через
                            # yt-dlp): інший рушій може дати звук — навіть
                            # не качаємо.
                            self.deps.get_logger().info(
                                "Source has no audio track, leaving it to another engine: %s",
                                dl_url,
                            )
                            self.deps.get__SOFT_REJECT().set(True)
                            return ("fail", None)
                        plan = [pick["format_id"]]
                if plan is None:
                    plan = [fn(height) for fn in fmt_order]
                silent_source = False
                for fmt in plan:
                    f, error = await self.deps.ytdlp_download(dl_url, height, fmt, info)
                    if error and self.deps.get__FAIL_REASON().get() == "err_network":
                        await asyncio.sleep(min(3, self.deps.tunable("job_retry_delay")))
                        f, error = await self.deps.ytdlp_download(dl_url, height, fmt, info)
                        if error:
                            return ("fail", None)
                    if error:
                        if self.deps.get__FAIL_REASON().get() in {
                            "err_private",
                            "err_age",
                            "err_geo",
                            "err_gone",
                            "err_rate",
                            "err_botcheck",
                            "err_ig_blocked",
                            "err_cookies_broken",
                        }:
                            return ("fail", None)
                        if unreadable:
                            # The preflight could not read the page and the
                            # download just failed too: 360p would fail the
                            # same way. This was 3 more identical requests.
                            # Preflight не прочитав сторінку, і завантаження
                            # теж упало: 360p впаде так само. Раніше це були
                            # ще 3 однакові запити.
                            return ("fail", None)
                        if self.deps.get__FAIL_REASON().get() == "no_space":
                            self.deps.get_logger().error(
                                "Out of space in %s — stopping instead of quietly stepping down the ladder",
                                self.deps.get_WORK_DIR(),
                            )
                            return ("fail", None)
                        break
                    if f.stat().st_size > limit:
                        self.deps.cleanup(f)
                        saw_toobig = True
                        break
                    code = await self.deps.validate_media(f)
                    if code == "ok":
                        video = f
                        sent = await self.deps.send_video_with_meta(message, video)
                        self.deps.get_logger().info("Sent %s (%dp)", dl_url, height)
                        return ("sent", sent)
                    if code == "no_audio":
                        silent_source = True
                        if best_effort is None:
                            best_effort = f
                        else:
                            self.deps.cleanup(f)
                        continue
                    self.deps.get_logger().warning(
                        "Corrupt/incomplete download, retrying: %s", dl_url
                    )
                    self.deps.cleanup(f)
                if silent_source:
                    # Both selectors gave a file without audio: the source has
                    # none, and a lower rung will not grow one. This used to
                    # cost up to 6 downloads of the same Instagram reel.
                    # Обидва селектори дали файл без звуку: у джерела його
                    # немає, і нижча сходинка його не відростить. Раніше це
                    # коштувало до 6 завантажень того самого рілса.
                    break
            if best_effort is not None and (not allow_silent):
                self.deps.get_logger().info(
                    "Silent result held back, another engine may do better: %s", dl_url
                )
                self.deps.get__SOFT_REJECT().set(True)
                return ("fail", None)
            if best_effort is not None:
                video = best_effort
                best_effort = None
                sent = await self.deps.send_video_with_meta(message, video)
                self.deps.get_logger().info("Sent best-effort (no audio) %s", dl_url)
                return ("sent_silent", sent)
            if saw_toobig:
                await message.reply(
                    self.deps.t("too_big_video", mb=limit // 1024 // 1024)
                )
                return ("toobig", None)
            return ("fail", None)
        finally:
            self.deps.keep_for_soundtrack(video)
            self.deps.cleanup(video)
            self.deps.cleanup(best_effort)
            if info is not None:
                shutil.rmtree(info.parent, ignore_errors=True)

    async def try_ytdlp_audio(self, bot, message, url):
        """Extract MP3 and send it named after the source. Returns (status, sent_msg)."""
        audio_path = None
        local_src = self.deps.get__AUDIO_SRC().get()
        self.deps.get__AUDIO_SRC().set(None)
        try:
            if local_src is not None and local_src.exists():
                audio_path = await self.deps.ffmpeg_extract_mp3(local_src)
            if audio_path is None:
                audio_path, error = await self.deps.ytdlp_audio(url)
                if error:
                    return ("fail", None)
            if audio_path.stat().st_size > self.deps.get_MAX_FILE_SIZE():
                await message.reply(
                    self.deps.t("too_big_audio", mb=self.deps.get_MAX_FILE_SIZE() // 1024 // 1024)
                )
                return ("toobig", None)
            title, artist = await self.deps.probe_tags(audio_path)
            fname = ((title or "").strip()[:120] or "audio") + ".mp3"

            async def upload():
                return await message.reply_audio(
                    FSInputFile(audio_path, filename=fname),
                    title=title,
                    performer=artist,
                    disable_notification=True,
                )

            sent = await self.deps.deliver_file(upload, audio_path, "audio")
            job = self.deps.get__JOB().get()
            if job is not None:
                try:
                    job["size"] = audio_path.stat().st_size
                except Exception:
                    pass
                a = getattr(sent, "audio", None)
                th = getattr(a, "thumbnail", None) if a is not None else None
                job["thumb"] = getattr(th, "file_id", None) if th is not None else None
            self.deps.get_logger().info("Sent audio '%s' for %s", title or "?", url)
            return ("sent", sent)
        finally:
            self.deps.cleanup(audio_path)
            self.deps.cleanup(local_src)

    async def _video_with_cache(
        self, bot, message, cache_url, dl_url, ladder, prefer_merge, allow_silent=True
    ):
        """Video via cache/yt-dlp. Returns a status string
        ('sent'/'sent_silent'/'toobig'/'fail'). Only valid videos are cached."""

        async def from_cache():
            c = self.deps.cache_get(cache_url, False)
            if not c:
                return None
            try:
                await self.deps.job_stage("sending")
                await message.reply_video(c["file_id"], disable_notification=True)
                self.deps.get_logger().info("cache hit (video) %s", cache_url)
                return "sent"
            except TelegramBadRequest:
                self.deps.cache_del(cache_url, False)
                await self.deps.job_stage("queued")
            return None

        async def download():
            status, sent = await self.deps.try_ytdlp_send(
                bot, message, dl_url, ladder, prefer_merge, allow_silent=allow_silent
            )
            if status == "sent" and sent and sent.video:
                self.deps.cache_set(cache_url, False, "video", sent.video.file_id)
            return status

        hit = await from_cache()
        if hit:
            return hit
        if not self.deps.cache_enabled():
            return await download()
        async with self.deps._inflight_lock(self.deps._ckey(cache_url, False)):
            hit = await from_cache()
            return hit or await download()
