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


class Downloaders:
    def __init__(self, deps: Dependencies):
        self.deps = deps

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
            async with aiohttp.ClientSession() as session:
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
        return "bv*[height<={h}]+ba/b[height<={h}]/b".format(h=height)

    def _combined_fmt(self, height):
        return "b[height<={h}]/b".format(h=height)

    def _with_auth(self, args, url=None):
        if self.deps.get_COOKIES_FILE() and Path(self.deps.get_COOKIES_FILE()).exists():
            args += ["--cookies", self.deps.get_COOKIES_FILE()]
        if self.deps.get_PROXY():
            args += ["--proxy", self.deps.get_PROXY()]
        if url and self.deps.get_TIKTOK_API_HOSTNAME() and ("tiktok" in url.lower()):
            args += [
                "--extractor-args",
                "tiktok:api_hostname=" + self.deps.get_TIKTOK_API_HOSTNAME(),
            ]
        return args

    def _build_ytdlp_args(self, url, out_template, fmt):
        args = [
            "yt-dlp",
            "-f",
            fmt,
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
        args.append(url)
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

    async def ytdlp_download(self, url, height, fmt=None):
        work_dir = Path(self.deps.get_WORK_DIR()) / ("vbot_" + uuid.uuid4().hex)
        work_dir.mkdir(parents=True, exist_ok=True)
        out_template = str(work_dir / "%(id)s.%(ext)s")
        return await self.deps._run_ytdlp(
            self.deps._build_ytdlp_args(url, out_template, fmt or self.deps._merge_fmt(height)),
            work_dir,
            "%dp" % height,
            url,
        )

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
            "videoQuality": str(self.deps.tunable("max_height")),
            "filenameStyle": "basic",
            "localProcessing": "disabled",
        }
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    (api_url or self.deps.get_COBALT_API_URL()).rstrip("/") + "/",
                    json=payload,
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=60),
                ) as resp:
                    return await resp.json()
        except Exception:
            self.deps.get_logger().exception("Cobalt request failed")
            return None

    async def download_file(self, url, path):
        if not await self.deps.url_is_safe(url, internal_ok=True):
            return False
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=180)) as resp:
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
                return False
            return True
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
            for idx, (mtype, link) in enumerate(items):
                if not link:
                    continue
                path = tmp / ("item_%d" % idx)
                if mtype == "photo":
                    if not await self.deps.download_file(link, path):
                        continue
                    if path.stat().st_size > self.deps.get_MAX_FILE_SIZE():
                        skipped_big += 1
                        continue
                    media.append(InputMediaPhoto(media=FSInputFile(path)))
                    continue
                ok = False
                for attempt in range(3):
                    if not await self.deps.download_file(link, path):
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
            self.deps.get_logger().info("photo lookup failed: %s", url)
            return []
        return photos_from_dump(data)[: self.deps.tunable("playlist_max")]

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
            async with aiohttp.ClientSession() as session:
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
            if await self.deps._cobalt_once(bot, message, url, api_url, strict):
                return True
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
            self.deps.get_logger().warning("Cobalt error for %s: %s", url, code or "no response")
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
            async with aiohttp.ClientSession() as session:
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
        """
        Download a video, VERIFY it plays (video+audio, not corrupt), and send it.
        Re-downloads (different format / lower quality) if the file is broken or
        silent — better slow than a broken file. Never sends a corrupt file.

        Returns (status, sent_message): status in
        {'sent', 'sent_silent', 'toobig', 'fail'}.
        """
        video = None
        best_effort = None
        saw_toobig = False
        try:
            fmt_order = (
                (self.deps._merge_fmt, self.deps._combined_fmt)
                if prefer_merge
                else (self.deps._combined_fmt, self.deps._merge_fmt)
            )
            for height in ladder:
                for fmt in (fn(height) for fn in fmt_order):
                    f, error = await self.deps.ytdlp_download(dl_url, height, fmt)
                    if error and self.deps.get__FAIL_REASON().get() == "err_network":
                        await asyncio.sleep(min(3, self.deps.tunable("job_retry_delay")))
                        f, error = await self.deps.ytdlp_download(dl_url, height, fmt)
                        if error:
                            return ("fail", None)
                    if error:
                        if self.deps.get__FAIL_REASON().get() in {
                            "err_private",
                            "err_age",
                            "err_geo",
                            "err_gone",
                            "err_rate",
                        }:
                            return ("fail", None)
                        if self.deps.get__FAIL_REASON().get() == "no_space":
                            self.deps.get_logger().error(
                                "Out of space in %s — stopping instead of quietly stepping down the ladder",
                                self.deps.get_WORK_DIR(),
                            )
                            return ("fail", None)
                        break
                    if f.stat().st_size > self.deps.get_MAX_FILE_SIZE():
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
                        if best_effort is None:
                            best_effort = f
                        else:
                            self.deps.cleanup(f)
                        continue
                    self.deps.get_logger().warning(
                        "Corrupt/incomplete download, retrying: %s", dl_url
                    )
                    self.deps.cleanup(f)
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
                    self.deps.t("too_big_video", mb=self.deps.get_MAX_FILE_SIZE() // 1024 // 1024)
                )
                return ("toobig", None)
            return ("fail", None)
        finally:
            self.deps.keep_for_soundtrack(video)
            self.deps.cleanup(video)
            self.deps.cleanup(best_effort)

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
