"""HTTP endpoints and middleware with explicit application dependencies.

Mutable state is supplied at request time, especially database health, restore
admission and job ownership. Public route paths and response contracts are kept.
"""

from dataclasses import dataclass
from typing import Any, Callable
from aiohttp import web
from pathlib import Path
from sdp.access import norm_ident
from sdp.models import DownloadRequest
from sdp.web_auth import ChatTarget
import aiosqlite
import base64
import gzip
import hashlib
import asyncio
import json
import re
import time


_INLINE_SCRIPT = re.compile(r"<script>(.*?)</script>", re.S)


def page_security_headers(html):
    """CSP & co. for the Mini App page.

    The inline launcher is allowed by its hash, not by 'unsafe-inline'.
    Styles stay inline-able: the bundle injects its CSS at runtime.
    No frame-ancestors — Telegram Web shows Mini Apps in an iframe.
    Інлайн-лаунчер дозволено за хешем, а не 'unsafe-inline'. Стилі
    інлайнові, бо бандл вставляє CSS під час роботи. Без frame-ancestors —
    Telegram Web показує Mini App в iframe.
    """
    hashes = " ".join(
        "'sha256-%s'" % base64.b64encode(hashlib.sha256(m.encode("utf-8")).digest()).decode()
        for m in _INLINE_SCRIPT.findall(html)
    )
    csp = ("default-src 'self'; script-src 'self' https://telegram.org %s; "
           "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob: https:; "
           "connect-src 'self'; font-src 'self' data:; object-src 'none'; "
           "base-uri 'none'; form-action 'none'" % hashes)
    return {
        "Content-Security-Policy": csp,
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-cache",
    }


@dataclass(frozen=True)
class Dependencies:
    _db_query: Callable[..., Any]
    _extract_trim: Callable[..., Any]
    _is_youtube_music: Callable[..., Any]
    _needs_extended: Callable[..., Any]
    _new_job: Callable[..., Any]
    _platform: Callable[..., Any]
    _source_label: Callable[..., Any]
    _with_auth: Callable[..., Any]
    access_add_sync: Callable[..., Any]
    access_list_sync: Callable[..., Any]
    access_remove_sync: Callable[..., Any]
    audio_too_enabled: Callable[..., Any]
    cache_clear: Callable[..., Any]
    cache_enabled: Callable[..., Any]
    cache_info: Callable[..., Any]
    capture_process: Callable[..., Any]
    common_ytdlp: Callable[..., Any]
    cookies_ready: Callable[..., Any]
    cookies_status: Callable[..., Any]
    cur_lang: Callable[..., Any]
    db_events_sync: Callable[..., Any]
    db_stats_sync: Callable[..., Any]
    expand_targets: Callable[..., Any]
    extract_urls: Callable[..., Any]
    fetch_telegram_file: Callable[..., Any]
    flag: Callable[..., Any]
    job_history: Callable[..., Any]
    process_url: Callable[..., Any]
    resolve_access: Callable[..., Any]
    resolve_track_title: Callable[..., Any]
    retained_media_path: Callable[..., Any]
    save_job: Callable[..., Any]
    save_jobs: Callable[..., Any]
    send_backup: Callable[..., Any]
    service_enabled: Callable[..., Any]
    set_setting_sync: Callable[..., Any]
    setting: Callable[..., Any]
    settings_load_sync: Callable[..., Any]
    spawn: Callable[..., Any]
    svc_label: Callable[..., Any]
    titles_mode: Callable[..., Any]
    tunable: Callable[..., Any]
    url_is_safe: Callable[..., Any]
    verify_webapp_init_data: Callable[..., Any]
    whitelist_on: Callable[..., Any]
    get_ADMIN_ID: Callable[[], Any]
    get_API_RATE_LIMIT: Callable[[], Any]
    get_API_RATE_WINDOW: Callable[[], Any]
    get_BOT_TOKEN: Callable[[], Any]
    get_FLAGS: Callable[[], Any]
    get_HEALTH_PORT: Callable[[], Any]
    get_INDEX_HTML_PATH: Callable[[], Any]
    get_RUNTIME: Callable[[], Any]
    get_SERVICES: Callable[[], Any]
    get_STATS_DB: Callable[[], Any]
    get_TUNABLES: Callable[[], Any]
    get_WEBAPP_ENABLED: Callable[[], Any]
    get__api_hits: Callable[[], Any]
    get__cache: Callable[[], Any]
    get__db_healthy: Callable[[], Any]
    readiness: Callable[..., Any]
    get__job_tasks: Callable[[], Any]
    get__progress: Callable[[], Any]
    get__restoring: Callable[[], Any]
    get_logger: Callable[[], Any]


class HttpRoutes:
    def __init__(self, deps: Dependencies):
        self.deps = deps

    async def start_web_server(self, bot):

        async def health(_request):
            if not self.deps.get__db_healthy():
                return web.json_response({"status": "degraded", "db": "unreadable"}, status=503)
            return web.json_response({"status": "ok"})

        async def ready(_request):
            """Can the bot actually download right now? Not for Docker's
            healthcheck: an outside service going down must not restart us.
            Чи може бот зараз реально качати? Не для healthcheck Docker:
            падіння зовнішнього сервісу не має перезапускати контейнер."""
            checks = await self.deps.readiness()
            ok = all(v in (True, None) for v in checks.values())
            return web.json_response({"status": "ok" if ok else "degraded", "checks": checks},
                                     status=200 if ok else 503)

        async def serve_index(_request):
            try:
                with open(self.deps.get_INDEX_HTML_PATH(), "r", encoding="utf-8") as f:
                    html = f.read()
            except Exception:
                return web.Response(status=404, text="Mini App not available")
            return web.Response(text=html, content_type="text/html",
                                headers=page_security_headers(html))

        def _is_admin_user(user):
            return bool(
                user
                and self.deps.get_ADMIN_ID()
                and (int(user.get("id", 0)) == self.deps.get_ADMIN_ID())
            )

        async def api_download(request):
            try:
                body = DownloadRequest.model_validate(await request.json()).model_dump()
            except Exception:
                return web.json_response({"ok": False, "error": "bad_request"}, status=400)
            user = self.deps.verify_webapp_init_data(
                body.get("initData", ""), self.deps.get_BOT_TOKEN()
            )
            if not user or not user.get("id"):
                return web.json_response({"ok": False, "error": "auth_failed"}, status=403)
            uid = int(user["id"])
            level = self.deps.resolve_access(uid, user.get("username"), uid, False)
            if level == "none":
                return web.json_response({"ok": False, "error": "no_access"}, status=403)
            urls = self.deps.extract_urls(body.get("url", ""))
            if not urls:
                return web.json_response({"ok": False, "error": "no_link"}, status=400)
            is_extended = level in ("extended", "admin")
            base_audio = is_extended and body.get("mode") == "audio"
            try:
                q = int(body.get("quality") or 0) or None
            except (TypeError, ValueError):
                q = None
            try:
                abr = int(body.get("abr") or 0) or None
            except (TypeError, ValueError):
                abr = None
            urls = [u for u in urls if is_extended or not self.deps._needs_extended(u)]
            if not urls:
                return web.json_response({"ok": False, "error": "need_extended"}, status=403)
            urls = await self.deps.expand_targets(urls, is_extended)
            if not urls:
                return web.json_response({"ok": False, "error": "need_extended"}, status=403)
            urls = urls[: self.deps.tunable("max_links")]
            trim = self.deps._extract_trim(
                body.get("url", ""), self.deps.extract_urls(body.get("url", ""))
            )
            target = ChatTarget(bot, uid)
            active = [
                j
                for j in self.deps.get__progress().values()
                if j["status"] not in {"done", "error", "cancelled", "interrupted", "toobig"}
            ]
            if (
                len(active) + len(urls) > self.deps.get_RUNTIME().queue_limit
                or sum((j["user_id"] == uid for j in active)) + len(urls)
                > self.deps.get_RUNTIME().user_queue_limit
            ):
                return web.json_response({"ok": False, "error": "queue_full"}, status=429)
            if self.deps.get__restoring():
                return web.json_response({"ok": False, "error": "maintenance"}, status=503)
            jobs = []
            for u in urls:
                audio = self.deps._is_youtube_music(u) or base_audio
                job = self.deps._new_job(
                    target,
                    self.deps._source_label(u, self.deps._platform(u), audio),
                    "audio" if audio else "video",
                )
                job.update(url=u, via="miniapp", trim=trim, quality=q, abr=abr)
                jobs.append(job)
            try:
                await self.deps.save_jobs(jobs)
            except Exception:
                for job in jobs:
                    self.deps.get__progress().pop(job["id"], None)
                self.deps.get_logger().exception("Could not persist submitted batch")
                return web.json_response({"ok": False, "error": "storage_unavailable"}, status=503)
            for job in jobs:
                self.deps.spawn(
                    self.deps.process_url(
                        bot,
                        target,
                        job["url"],
                        is_extended,
                        job["mode"] == "audio",
                        "miniapp",
                        trim=trim,
                        quality=q,
                        abr=abr,
                        job=job,
                    )
                )
            self.deps.get_logger().info(
                "Mini App job from user %s (level=%s): %d link(s)", uid, level, len(urls)
            )
            return web.json_response(
                {"ok": True, "queued": len(urls), "job_ids": [j["id"] for j in jobs]}
            )

        async def api_history(request):
            user = self.deps.verify_webapp_init_data(
                request.headers.get("X-Telegram-Init-Data", ""), self.deps.get_BOT_TOKEN()
            )
            if not user or not user.get("id"):
                return web.json_response({"ok": False, "error": "forbidden"}, status=403)
            uid = int(user["id"])
            if self.deps.resolve_access(uid, user.get("username"), uid, False) == "none":
                return web.json_response({"ok": False, "error": "forbidden"}, status=403)
            try:
                before = float(request.query["before"]) if "before" in request.query else None
                before_id = request.query.get("before_id")
                if before_id is not None and (
                    before is None or not re.fullmatch("[0-9a-f]{12}", before_id)
                ):
                    raise ValueError("invalid cursor id")
                limit = int(request.query.get("limit", 50))
                if before is not None and (not 0 < before < 1000000000000.0):
                    raise ValueError("invalid cursor")
            except ValueError:
                return web.json_response({"ok": False, "error": "bad_request"}, status=400)
            jobs = await self.deps.job_history(
                uid,
                _is_admin_user(user),
                limit,
                before,
                request.query.get("status"),
                request.query.get("q", "")[:200],
                before_id,
            )
            return web.json_response(
                {
                    "ok": True,
                    "jobs": jobs,
                    "next_before": jobs[-1]["ts"] if jobs else None,
                    "next_before_id": jobs[-1]["id"] if jobs else None,
                }
            )

        async def api_cancel(request):
            user = self.deps.verify_webapp_init_data(
                request.headers.get("X-Telegram-Init-Data", ""), self.deps.get_BOT_TOKEN()
            )
            if not user or not user.get("id"):
                return web.json_response({"ok": False, "error": "forbidden"}, status=403)
            job = self.deps.get__progress().get(request.match_info["job_id"])
            uid = int(user["id"])
            if not job or not (
                _is_admin_user(user) or (job["user_id"] == uid and job["chat_id"] == uid)
            ):
                return web.json_response({"ok": False, "error": "not_found"}, status=404)
            if self.deps.resolve_access(uid, user.get("username"), uid, False) == "none":
                return web.json_response({"ok": False, "error": "forbidden"}, status=403)
            task = self.deps.get__job_tasks().get(job["id"])
            if task is None or task.done():
                return web.json_response({"ok": False, "error": "not_running"}, status=409)
            job["cancel_requested"] = True
            task.cancel()
            return web.json_response({"ok": True, "id": job["id"]}, status=202)

        async def api_retry(request):
            user = self.deps.verify_webapp_init_data(
                request.headers.get("X-Telegram-Init-Data", ""), self.deps.get_BOT_TOKEN()
            )
            if not user or not user.get("id"):
                return web.json_response({"ok": False, "error": "forbidden"}, status=403)
            uid = int(user["id"])
            level = self.deps.resolve_access(uid, user.get("username"), uid, False)
            if level == "none":
                return web.json_response({"ok": False, "error": "forbidden"}, status=403)
            async with aiosqlite.connect(self.deps.get_STATS_DB(), timeout=10) as con:
                cursor = await con.execute(
                    "SELECT payload FROM jobs WHERE id=? AND user_id=? AND chat_id=?",
                    (request.match_info["job_id"], uid, uid),
                )
                row = await cursor.fetchone()
            if not row:
                return web.json_response({"ok": False, "error": "not_found"}, status=404)
            old = json.loads(row[0])
            if old["status"] not in {"error", "cancelled", "interrupted", "toobig"}:
                return web.json_response({"ok": False, "error": "not_retryable"}, status=409)
            if old.get("delivery_uncertain"):
                try:
                    consent = await request.json()
                except Exception:
                    consent = {}
                if (
                    not isinstance(consent, dict)
                    or consent.get("confirm_duplicate_risk") is not True
                ):
                    return web.json_response(
                        {"ok": False, "error": "confirm_duplicate_risk"}, status=409
                    )
            if any(
                (
                    j.get("retry_of") == old["id"]
                    and j["status"] not in {"done", "error", "cancelled", "interrupted", "toobig"}
                    for j in self.deps.get__progress().values()
                )
            ):
                return web.json_response({"ok": False, "error": "retry_already_queued"}, status=409)
            urls = self.deps.extract_urls(old.get("url", ""))
            extended = level in ("extended", "admin")
            if not urls or (
                not extended and (self.deps._needs_extended(urls[0]) or old["mode"] == "audio")
            ):
                return web.json_response({"ok": False, "error": "no_access"}, status=403)
            active = [
                j
                for j in self.deps.get__progress().values()
                if j["status"] not in {"done", "error", "cancelled", "interrupted", "toobig"}
            ]
            if (
                len(active) >= self.deps.get_RUNTIME().queue_limit
                or sum((j["user_id"] == uid for j in active))
                >= self.deps.get_RUNTIME().user_queue_limit
            ):
                return web.json_response({"ok": False, "error": "queue_full"}, status=429)
            target = ChatTarget(bot, uid)
            if self.deps.get__restoring():
                return web.json_response({"ok": False, "error": "maintenance"}, status=503)
            job = self.deps._new_job(target, old["source"], old["mode"])
            job["retry_of"] = old["id"]
            if self.deps.retained_media_path(old.get("retained")):
                job["retained_from"] = old["retained"]
            job.update(
                url=urls[0],
                via="miniapp",
                trim=old.get("trim"),
                quality=old.get("quality"),
                abr=old.get("abr"),
            )
            try:
                await self.deps.save_job(job)
            except Exception:
                self.deps.get__progress().pop(job["id"], None)
                self.deps.get_logger().exception("Could not persist retry")
                return web.json_response({"ok": False, "error": "storage_unavailable"}, status=503)
            self.deps.spawn(
                self.deps.process_url(
                    bot,
                    target,
                    urls[0],
                    extended,
                    old["mode"] == "audio",
                    "miniapp",
                    trim=old.get("trim"),
                    quality=old.get("quality"),
                    abr=old.get("abr"),
                    job=job,
                )
            )
            return web.json_response({"ok": True, "job_id": job["id"]}, status=202)

        async def api_stats(request):
            user = self.deps.verify_webapp_init_data(
                request.headers.get("X-Telegram-Init-Data", ""), self.deps.get_BOT_TOKEN()
            )
            if not _is_admin_user(user):
                return web.json_response({"ok": False, "error": "forbidden"}, status=403)
            return web.json_response(
                {"ok": True, "stats": await asyncio.to_thread(self.deps.db_stats_sync)}
            )

        async def api_events(request):
            user = self.deps.verify_webapp_init_data(
                request.headers.get("X-Telegram-Init-Data", ""), self.deps.get_BOT_TOKEN()
            )
            if not _is_admin_user(user):
                return web.json_response({"ok": False, "error": "forbidden"}, status=403)
            try:
                limit = min(500, max(1, int(request.query.get("limit", "50"))))
            except Exception:
                limit = 50
            return web.json_response(
                {"ok": True, "events": await asyncio.to_thread(self.deps.db_events_sync, limit)}
            )

        async def api_settings(request):
            user = self.deps.verify_webapp_init_data(
                request.headers.get("X-Telegram-Init-Data", ""), self.deps.get_BOT_TOKEN()
            )
            if not _is_admin_user(user):
                return web.json_response({"ok": False, "error": "forbidden"}, status=403)
            if request.method == "POST":
                try:
                    body = await request.json()
                except Exception:
                    body = {}
                for k in (
                    "whitelist",
                    "notify_no_access",
                    "lang",
                    "cache",
                    "engine_pref",
                    "titles_mode",
                    "audio_too",
                ):
                    if k in body:
                        await asyncio.to_thread(self.deps.set_setting_sync, k, body[k])
                for k in self.deps.get_FLAGS():
                    if k in body:
                        await asyncio.to_thread(self.deps.set_setting_sync, k, body[k])
                for k, v in body.items():
                    if k.startswith("svc:") and k[4:] in self.deps.get_SERVICES():
                        await asyncio.to_thread(self.deps.set_setting_sync, k, v)
                for k in self.deps.get_TUNABLES():
                    if k in body:
                        try:
                            _, cast, lo, hi = self.deps.get_TUNABLES()[k]
                            val = max(lo, min(hi, cast(body[k])))
                        except (TypeError, ValueError):
                            continue
                        await asyncio.to_thread(self.deps.set_setting_sync, k, val)
                await asyncio.to_thread(self.deps.settings_load_sync)
            return web.json_response(
                {
                    "ok": True,
                    "settings": {
                        "whitelist": "1" if self.deps.whitelist_on() else "0",
                        "notify_no_access": self.deps.setting("notify_no_access", "0"),
                        "lang": self.deps.cur_lang(),
                        "cache": "1" if self.deps.cache_enabled() else "0",
                        "engine_pref": str(self.deps.setting("engine_pref", "auto") or "auto"),
                        "titles_mode": self.deps.titles_mode(),
                        "audio_too": "1" if self.deps.audio_too_enabled() else "0",
                        "flags": {
                            k: "1" if self.deps.flag(k) else "0" for k in self.deps.get_FLAGS()
                        },
                        "cache_info": self.deps.cache_info(),
                        "cookies": "1" if self.deps.cookies_ready() else "0",
                        "cookies_info": self.deps.cookies_status(),
                        "tunables": {k: self.deps.tunable(k) for k in self.deps.get_TUNABLES()},
                    },
                }
            )

        async def api_backup(request):
            """Panel button: build the copy and push it to the admin's private chat."""
            user = self.deps.verify_webapp_init_data(
                request.headers.get("X-Telegram-Init-Data", ""), self.deps.get_BOT_TOKEN()
            )
            if not _is_admin_user(user):
                return web.json_response({"ok": False, "error": "forbidden"}, status=403)
            if not Path(self.deps.get_STATS_DB()).exists():
                return web.json_response({"ok": False, "error": "no_db"}, status=404)
            ok, kb = await self.deps.send_backup(bot, self.deps.get_ADMIN_ID())
            if not ok:
                return web.json_response({"ok": False, "error": "failed"}, status=500)
            return web.json_response({"ok": True, "kb": kb})

        async def api_cache_clear(request):
            user = self.deps.verify_webapp_init_data(
                request.headers.get("X-Telegram-Init-Data", ""), self.deps.get_BOT_TOKEN()
            )
            if not _is_admin_user(user):
                return web.json_response({"ok": False, "error": "forbidden"}, status=403)
            n = len(self.deps.get__cache())
            self.deps.cache_clear()
            self.deps.get_logger().info("Cache cleared from the panel (%d entries)", n)
            return web.json_response({"ok": True, "cleared": n, "info": self.deps.cache_info()})

        async def api_lang(request):
            user = self.deps.verify_webapp_init_data(
                request.headers.get("X-Telegram-Init-Data", ""), self.deps.get_BOT_TOKEN()
            )
            if not user or not user.get("id"):
                return web.json_response({"ok": False, "error": "auth_failed"}, status=403)
            return web.json_response({"ok": True, "lang": self.deps.cur_lang()})

        async def api_preview(request):
            """Fetch title/duration/size for a link before downloading anything."""
            user = self.deps.verify_webapp_init_data(
                request.headers.get("X-Telegram-Init-Data", ""), self.deps.get_BOT_TOKEN()
            )
            if not user or not user.get("id"):
                return web.json_response({"ok": False, "error": "auth_failed"}, status=403)
            if not _is_admin_user(user):
                return web.json_response({"ok": False, "error": "forbidden"}, status=403)
            raw = request.query.get("url", "")
            urls = self.deps.extract_urls(raw)
            if not urls:
                return web.json_response({"ok": False, "error": "no_link"}, status=400)
            url = urls[0]
            if not await self.deps.url_is_safe(url):
                return web.json_response({"ok": False, "error": "refused"}, status=400)
            plat = self.deps._platform(url)
            if self.deps.get_SERVICES().get(plat, {}).get("resolve"):
                q = await self.deps.resolve_track_title(url)
                if not q:
                    return web.json_response({"ok": False, "error": "not_found"}, status=404)
                return web.json_response(
                    {
                        "ok": True,
                        "info": {
                            "title": q,
                            "duration": None,
                            "size": None,
                            "source": self.deps._source_label(url, plat, True),
                        },
                    }
                )
            args = [
                "yt-dlp",
                "--dump-single-json",
                "--no-playlist",
                "--skip-download",
                "--no-warnings",
            ] + self.deps.common_ytdlp()
            self.deps._with_auth(args, url)
            args.append(url)
            try:
                out, _ = await self.deps.capture_process(args, timeout=45)
                data = json.loads(out or b"{}")
            except Exception:
                return web.json_response({"ok": False, "error": "no_info"}, status=404)
            if not isinstance(data, dict) or not data:
                return web.json_response({"ok": False, "error": "no_info"}, status=404)
            size = data.get("filesize") or data.get("filesize_approx")
            return web.json_response(
                {
                    "ok": True,
                    "info": {
                        "title": data.get("title"),
                        "duration": data.get("duration"),
                        "size": size,
                        "uploader": data.get("uploader"),
                        "source": self.deps._source_label(url, plat, False),
                    },
                }
            )

        async def api_services(request):
            user = self.deps.verify_webapp_init_data(
                request.headers.get("X-Telegram-Init-Data", ""), self.deps.get_BOT_TOKEN()
            )
            if not _is_admin_user(user):
                return web.json_response({"ok": False, "error": "forbidden"}, status=403)
            out = [
                {
                    "id": sid,
                    "label": self.deps.svc_label(svc),
                    "enabled": self.deps.service_enabled(sid),
                    "tier": svc.get("tier", "basic"),
                    "default": bool(svc.get("default", False)),
                }
                for sid, svc in self.deps.get_SERVICES().items()
                if not svc.get("hidden")
            ]
            return web.json_response({"ok": True, "services": out})

        async def api_progress(request):
            user = self.deps.verify_webapp_init_data(
                request.headers.get("X-Telegram-Init-Data", ""), self.deps.get_BOT_TOKEN()
            )
            if not user or not user.get("id"):
                return web.json_response({"ok": False, "error": "auth_failed"}, status=403)
            uid = int(user["id"])
            admin = _is_admin_user(user)
            now = time.time()
            for jid in list(self.deps.get__progress()):
                j = self.deps.get__progress().get(jid)
                if not j:
                    continue
                done = j["status"] in ("done", "error", "toobig", "cancelled", "interrupted")
                if done and now - j["updated"] > 25:
                    self.deps.get__progress().pop(jid, None)
            if self.deps.resolve_access(uid, user.get("username"), uid, False) == "none":
                return web.json_response({"ok": False, "error": "forbidden"}, status=403)
            jobs = [
                j
                for j in self.deps.get__progress().values()
                if admin or (j.get("user_id") == uid and j.get("chat_id") == uid)
            ]
            jobs.sort(key=lambda j: j["ts"], reverse=True)
            out = [
                {
                    "id": j["id"],
                    "source": j["source"],
                    "mode": j["mode"],
                    "status": j["status"],
                    "pct": j["pct"],
                    "eta": j["eta"],
                    "speed": j["speed"],
                    "chat_title": j["chat_title"],
                    "ts": j["ts"],
                }
                for j in jobs[:30]
            ]
            return web.json_response({"ok": True, "jobs": out, "admin": admin})

        async def api_thumb(request):
            user = self.deps.verify_webapp_init_data(
                request.headers.get("X-Telegram-Init-Data", ""), self.deps.get_BOT_TOKEN()
            )
            if not user or not user.get("id"):
                return web.Response(status=403)
            fid = request.query.get("id", "")
            if not fid:
                return web.Response(status=404)
            uid = int(user["id"])
            if self.deps.resolve_access(uid, user.get("username"), uid, False) == "none":
                return web.Response(status=403)
            if not _is_admin_user(user):
                owned = await asyncio.to_thread(
                    self.deps._db_query,
                    "SELECT id FROM events WHERE thumb_id=? AND user_id=? AND chat_id=? LIMIT 1",
                    (fid, uid, uid),
                )
                if not owned:
                    return web.Response(status=404)
            try:
                data = await self.deps.fetch_telegram_file(bot, type("F", (), {"file_id": fid})())
                return web.Response(body=data, content_type="image/jpeg")
            except Exception:
                return web.Response(status=404)

        def chat_label(ident):
            """Name the chat from what we have already seen in the events log."""
            try:
                rows = self.deps._db_query(
                    "SELECT chat_title FROM events WHERE chat_id=? AND chat_title<>'' ORDER BY id DESC LIMIT 1",
                    (int(ident),),
                )
                return (rows[0]["chat_title"] if rows else "") or ""
            except Exception:
                return ""

        async def api_access(request):
            user = self.deps.verify_webapp_init_data(
                request.headers.get("X-Telegram-Init-Data", ""), self.deps.get_BOT_TOKEN()
            )
            if not _is_admin_user(user):
                return web.json_response({"ok": False, "error": "forbidden"}, status=403)
            if request.method == "POST":
                try:
                    body = await request.json()
                except Exception:
                    body = {}
                if body.get("action") == "remove":
                    await asyncio.to_thread(
                        self.deps.access_remove_sync, "chat", str(body.get("ident", ""))
                    )
                else:
                    ident = norm_ident("chat", body.get("ident", ""))
                    if ident:
                        label = (body.get("label") or "").strip() or chat_label(ident)
                        await asyncio.to_thread(
                            self.deps.access_add_sync, "chat", ident, "full", label
                        )
                await asyncio.to_thread(self.deps.settings_load_sync)
            rows = await asyncio.to_thread(self.deps.access_list_sync)
            return web.json_response({"ok": True, "access": rows})

        async def _init_data_from_body(request):
            """The panel sends initData in the body for downloads, not the header.

            Reading only the header put every real download into the shared "anon"
            bucket — so a hundred unauthenticated requests could stop the admin's
            own downloads, and the per-user limit protected nobody. aiohttp caches
            the body, so the handler still reads it afterwards.
            Панель надсилає initData для завантажень у тілі запиту, а не в заголовку.
            Читання лише заголовка відправляло кожне справжнє завантаження у спільний
            кошик "anon": сотня неавтентифікованих запитів зупиняла завантаження
            самому адміну, а ліміт на користувача не захищав нікого. aiohttp кешує
            тіло, тож обробник прочитає його далі як звичайно.
            """
            if request.method != "POST":
                return ""
            if not request.content_type.startswith("application/json"):
                return ""
            try:
                body = await request.json()
            except Exception:
                return ""
            return body.get("initData", "") if isinstance(body, dict) else ""

        @web.middleware
        async def rate_limit(request, handler):
            """Cap how often one caller may hit the panel API.

            initData is signed and short-lived, so it cannot be forged — but a
            valid one belongs to the admin's own session and stays usable for its
            whole TTL. Nothing above stopped that session from being replayed in a
            loop, and several endpoints start downloads or read the database.
            Requests that fail verification share one bucket of their own, so an
            unauthenticated flood cannot spend the admin's allowance.
            initData підписана й короткоживуча, тож підробити її не можна — але
            дійсна належить сесії самого адміна й лишається придатною весь свій
            строк. Ніщо вище не заважало прокрутити її в циклі, а частина
            ендпоінтів запускає завантаження або читає базу. Запити, які не
            пройшли перевірку, мають власний спільний кошик — щоб потік без
            автентифікації не з'їдав ліміт адміна.
            """
            if not request.path.startswith("/api/"):
                return await handler(request)
            user = self.deps.verify_webapp_init_data(
                request.headers.get("X-Telegram-Init-Data", "")
                or await _init_data_from_body(request),
                self.deps.get_BOT_TOKEN(),
            )
            key = str(user.get("id")) if user and user.get("id") else "anon"
            now = time.monotonic()
            hits = [
                t
                for t in self.deps.get__api_hits().get(key, ())
                if now - t < self.deps.get_API_RATE_WINDOW()
            ]
            if len(hits) >= self.deps.get_API_RATE_LIMIT():
                self.deps.get_logger().warning("Rate limit hit by %s on %s", key, request.path)
                return web.json_response({"ok": False, "error": "rate_limited"}, status=429)
            hits.append(now)
            self.deps.get__api_hits()[key] = hits
            return await handler(request)

        app = web.Application(middlewares=[rate_limit])
        app.router.add_get("/health", health)
        app.router.add_get("/ready", ready)
        if self.deps.get_WEBAPP_ENABLED():
            app.router.add_get("/", serve_index)

            bundle = {}

            async def serve_material(request):
                """The ~0.5 MB bundle: gzip once, then 304 on every reopen.

                It went out uncompressed and in full on every Mini App start.
                Бандл ішов нестиснутим і повністю при кожному відкритті Mini App.
                """
                asset = (
                    Path(self.deps.get_INDEX_HTML_PATH()).resolve().parent
                    / "static"
                    / "material.js"
                )
                try:
                    st = asset.stat()
                except OSError:
                    return web.Response(status=404, text="Mini App bundle not built")
                key = (st.st_mtime_ns, st.st_size)
                if bundle.get("key") != key:
                    raw = await asyncio.to_thread(asset.read_bytes)
                    bundle.update(
                        key=key, raw=raw, gz=gzip.compress(raw, 9),
                        etag='"%s"' % hashlib.sha256(raw).hexdigest()[:32],
                    )
                headers = {
                    "Cache-Control": "no-cache",
                    "ETag": bundle["etag"],
                    "Vary": "Accept-Encoding",
                    "X-Content-Type-Options": "nosniff",
                }
                if bundle["etag"] in request.headers.get("If-None-Match", ""):
                    return web.Response(status=304, headers=headers)
                body = bundle["raw"]
                if "gzip" in request.headers.get("Accept-Encoding", ""):
                    body = bundle["gz"]
                    headers["Content-Encoding"] = "gzip"
                return web.Response(body=body, headers=headers,
                                    content_type="application/javascript")

            app.router.add_get("/assets/material.js", serve_material)
            app.router.add_post("/api/download", api_download)
            app.router.add_get("/api/history", api_history)
            app.router.add_post("/api/jobs/{job_id}/cancel", api_cancel)
            app.router.add_post("/api/jobs/{job_id}/retry", api_retry)
            app.router.add_get("/api/stats", api_stats)
            app.router.add_get("/api/events", api_events)
            app.router.add_get("/api/settings", api_settings)
            app.router.add_post("/api/settings", api_settings)
            app.router.add_get("/api/access", api_access)
            app.router.add_post("/api/access", api_access)
            app.router.add_post("/api/cache/clear", api_cache_clear)
            app.router.add_post("/api/backup", api_backup)
            app.router.add_get("/api/lang", api_lang)
            app.router.add_get("/api/progress", api_progress)
            app.router.add_get("/api/thumb", api_thumb)
            app.router.add_get("/api/services", api_services)
            app.router.add_get("/api/preview", api_preview)
            app.router.add_post("/api/services", api_settings)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        site = web.TCPSite(runner, "0.0.0.0", self.deps.get_HEALTH_PORT())
        await site.start()
        self.deps.get_logger().info(
            "Web server on :%d/health%s",
            self.deps.get_HEALTH_PORT(),
            " + Mini App /" if self.deps.get_WEBAPP_ENABLED() else "",
        )
        return runner
