"""Telegram command/message handlers, registered once in explicit priority order.

Each instance owns its dependencies; importing this module does not register any
handlers or create a bot, connection, task or network session.
"""

from dataclasses import dataclass
from typing import Any, Callable
from aiogram import F
from aiogram.enums import ChatType
from aiogram.filters import Command
from pathlib import Path
from sdp.cookie_format import strip_volatile_cookies, parse_cookies_txt
import asyncio


@dataclass(frozen=True)
class Dependencies:
    _extract_trim: Callable[..., Any]
    _is_admin: Callable[..., Any]
    _is_youtube_music: Callable[..., Any]
    _needs_extended: Callable[..., Any]
    _wants_audio: Callable[..., Any]
    bot_delete_safe: Callable[..., Any]
    check_cookie_authentication: Callable[..., Any]
    check_updates: Callable[..., Any]
    cookie_days_display: Callable[..., Any]
    cookies_status: Callable[..., Any]
    cookies_ready: Callable[..., Any]
    db_stats_sync: Callable[..., Any]
    expand_targets: Callable[..., Any]
    extract_urls: Callable[..., Any]
    fetch_telegram_file: Callable[..., Any]
    handle_restore: Callable[..., Any]
    process_url: Callable[..., Any]
    resolve_access: Callable[..., Any]
    restore_backup: Callable[..., Any]
    send_backup: Callable[..., Any]
    set_setting_sync: Callable[..., Any]
    setting: Callable[..., Any]
    settings_load_sync: Callable[..., Any]
    spawn: Callable[..., Any]
    store_cookies: Callable[..., Any]
    t: Callable[..., Any]
    telegram_file_error: Callable[..., Any]
    tunable: Callable[..., Any]
    write_cobalt_cookies: Callable[..., Any]
    get_COOKIES_FILE: Callable[[], Any]
    get_COOKIES_MAX_BYTES: Callable[[], Any]
    get_LITE: Callable[[], Any]
    get_RESTORE_MAX_BYTES: Callable[[], Any]
    get_STATS_DB: Callable[[], Any]
    get__job_tasks: Callable[[], Any]
    get__progress: Callable[[], Any]
    get__restoring: Callable[[], Any]
    get_logger: Callable[[], Any]
    set__restoring: Callable[[Any], None]


class TelegramHandlers:
    def __init__(self, deps: Dependencies):
        self.deps = deps

    async def cmd_version(self, message, bot):
        if not self.deps._is_admin(message):
            return
        await message.reply(self.deps.t("checking_versions"), disable_notification=True)
        report = await self.deps.check_updates(bot)
        await message.reply(report, disable_notification=True)

    async def cmd_id(self, message):
        if message.from_user:
            await message.reply(
                self.deps.t("your_id", id=message.from_user.id), disable_notification=True
            )

    async def cmd_backup(self, message, bot):
        """Send the SQLite database (stats, settings, access lists) to the admin."""
        if (
            self.deps.get_LITE()
            or not self.deps._is_admin(message)
            or message.chat.type != ChatType.PRIVATE
        ):
            return
        if not Path(self.deps.get_STATS_DB()).exists():
            await message.reply(self.deps.t("bk_none"), disable_notification=True)
            return
        ok, _kb = await self.deps.send_backup(bot, message.chat.id)
        if not ok:
            await message.reply(self.deps.t("bk_fail"), disable_notification=True)

    async def cmd_cookies(self, message):
        """Show cookies status. /cookies delete removes the stored file."""
        if self.deps.get_LITE() or not self.deps._is_admin(message):
            return
        arg = (message.text or "").split(maxsplit=1)
        if len(arg) > 1 and arg[1].strip().lower() == "check":
            if message.chat.type != ChatType.PRIVATE:
                return
            result = await self.deps.check_cookie_authentication()
            await message.reply(
                "Instagram cookies: "
                + result["authentication"]
                + ". Це результат перевірки зараз, не гарантія строку сесії.",
                disable_notification=True,
            )
            return
        path = Path(self.deps.get_COOKIES_FILE())
        if len(arg) > 1 and arg[1].strip().lower() in ("delete", "remove", "видалити"):
            try:
                path.unlink(missing_ok=True)
                self.deps.write_cobalt_cookies("")
                await message.reply(self.deps.t("ck_deleted"), disable_notification=True)
            except Exception:
                await message.reply(self.deps.t("ck_delete_fail"), disable_notification=True)
            return
        if not self.deps.cookies_ready():
            await message.reply(self.deps.t("ck_absent"), disable_notification=True)
            return
        try:
            ok, info = parse_cookies_txt(path.read_text(encoding="utf-8", errors="ignore"))
        except Exception:
            ok, info = (False, {})
        if not ok:
            await message.reply(self.deps.t("ck_absent"), disable_notification=True)
            return
        await message.reply(
            self.deps.t(
                "ck_status",
                n=info["count"],
                sites=", ".join(info["domains"]) or "?",
                auth=", ".join(info["auth"]),
                days=self.deps.cookie_days_display(),
            ),
            disable_notification=True,
        )

    async def on_cookies_text(self, message):
        """Fallback: admin pastes the cookies file contents straight into the chat."""
        if self.deps.get_LITE():
            return
        if not self.deps._is_admin(message) or message.chat.type != ChatType.PRIVATE:
            return
        text, dropped = strip_volatile_cookies(message.text or "")
        ok, info = parse_cookies_txt(text)
        if not ok:
            await message.reply(
                self.deps.t("ck_no_auth")
                if info.get("reason") == "no_auth"
                else self.deps.t("ck_bad")
                + (self.deps.t("ck_bad_at", n=info["first_bad_line"])
                   if info.get("first_bad_line") else ""),
                disable_notification=True,
            )
            return
        try:
            self.deps.store_cookies(text)
        except Exception:
            self.deps.get_logger().exception("cookies store failed")
            await message.reply(self.deps.t("ck_bad"), disable_notification=True)
            return
        self.deps.get_logger().info(
            "Cookies updated by admin (pasted): %d entries, %d volatile dropped",
            info["count"],
            dropped,
        )
        # The real state: an already-expired file must not be marked "ok" and
        # then trigger "TIME TO UPDATE" again on the next check.
        # Справжній стан: уже прострочений файл не можна позначати «ok», щоб
        # наступна перевірка знову не слала «ЧАС ОНОВИТИ».
        await asyncio.to_thread(
            self.deps.set_setting_sync, "ck_state",
            self.deps.cookies_status().get("state") or "ok")
        await asyncio.to_thread(self.deps.settings_load_sync)
        await message.reply(
            self.deps.t(
                "ck_saved",
                n=info["count"],
                sites=", ".join(info["domains"]) or "?",
                auth=", ".join(info["auth"]),
                days=self.deps.cookie_days_display(),
            ),
            disable_notification=True,
        )
        try:
            await self.deps.bot_delete_safe(message)
        except Exception:
            pass

    async def bot_delete_safe(self, message):
        await message.bot.delete_message(message.chat.id, message.message_id)

    async def handle_restore(self, message, bot, doc):
        """Admin sent a .db back — check it, put it in place, reload."""
        size = getattr(doc, "file_size", 0) or 0
        if size > self.deps.get_RESTORE_MAX_BYTES():
            await message.reply(self.deps.t("rs_too_big"), disable_notification=True)
            return
        try:
            raw = await self.deps.fetch_telegram_file(bot, doc)
        except Exception as exc:
            await message.reply(
                self.deps.t("ck_fetch_fail", err=self.deps.telegram_file_error(exc)),
                disable_notification=True,
            )
            return
        if (
            self.deps.get__restoring()
            or self.deps.get__job_tasks()
            or any(
                (
                    j["status"] not in {"done", "error", "cancelled", "interrupted", "toobig"}
                    for j in self.deps.get__progress().values()
                )
            )
        ):
            await message.reply(
                self.deps.t("rs_bad", why="Active jobs: wait for the queue to finish."),
                disable_notification=True,
            )
            return
        self.deps.set__restoring(True)
        try:
            task = self.deps.spawn(asyncio.to_thread(self.deps.restore_backup, raw))
            try:
                ok, reason = await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise
        finally:
            self.deps.set__restoring(False)
        if not ok:
            await message.reply(self.deps.t("rs_bad", why=reason), disable_notification=True)
            return
        stats = await asyncio.to_thread(self.deps.db_stats_sync)
        await message.reply(
            self.deps.t("rs_ok", n=stats.get("total", 0)), disable_notification=True
        )

    async def on_cookies_document(self, message, bot):
        """Admin sends a cookies file in private -> validate, store, delete the message."""
        if self.deps.get_LITE():
            return
        if not self.deps._is_admin(message) or message.chat.type != ChatType.PRIVATE:
            return
        doc = message.document
        name = (getattr(doc, "file_name", "") or "").lower()
        if name.endswith(".db"):
            await self.deps.handle_restore(message, bot, doc)
            return
        if not (name.endswith(".txt") or "cookie" in name):
            return
        if (getattr(doc, "file_size", 0) or 0) > self.deps.get_COOKIES_MAX_BYTES():
            await message.reply(self.deps.t("ck_too_big"), disable_notification=True)
            return
        try:
            raw = await self.deps.fetch_telegram_file(bot, doc)
            text, dropped = strip_volatile_cookies(raw.decode("utf-8", "ignore"))
        except Exception as exc:
            reason = self.deps.telegram_file_error(exc)
            self.deps.get_logger().warning("cookies download failed: %s", reason)
            await message.reply(self.deps.t("ck_fetch_fail", err=reason), disable_notification=True)
            return
        if not text.strip():
            await message.reply(self.deps.t("ck_bad"), disable_notification=True)
            return
        ok, info = parse_cookies_txt(text)
        if not ok:
            await message.reply(
                self.deps.t("ck_no_auth")
                if info.get("reason") == "no_auth"
                else self.deps.t("ck_bad")
                + (self.deps.t("ck_bad_at", n=info["first_bad_line"])
                   if info.get("first_bad_line") else ""),
                disable_notification=True,
            )
            return
        try:
            self.deps.store_cookies(text)
        except Exception:
            self.deps.get_logger().exception("cookies store failed")
            await message.reply(self.deps.t("ck_bad"), disable_notification=True)
            return
        self.deps.get_logger().info(
            "Cookies updated by admin: %d entries, auth=%s, %d volatile dropped",
            info["count"],
            ",".join(info["auth"]),
            dropped,
        )
        # The real state: an already-expired file must not be marked "ok" and
        # then trigger "TIME TO UPDATE" again on the next check.
        # Справжній стан: уже прострочений файл не можна позначати «ok», щоб
        # наступна перевірка знову не слала «ЧАС ОНОВИТИ».
        await asyncio.to_thread(
            self.deps.set_setting_sync, "ck_state",
            self.deps.cookies_status().get("state") or "ok")
        await asyncio.to_thread(self.deps.settings_load_sync)
        await message.reply(
            self.deps.t(
                "ck_saved",
                n=info["count"],
                sites=", ".join(info["domains"]) or "?",
                auth=", ".join(info["auth"]),
                days=self.deps.cookie_days_display(),
            ),
            disable_notification=True,
        )
        try:
            await bot.delete_message(message.chat.id, message.message_id)
        except Exception:
            pass

    async def cmd_start(self, message):
        is_private = message.chat.type == ChatType.PRIVATE
        if self.deps.get_LITE():
            await message.reply(
                self.deps.t("lite_private") if is_private else self.deps.t("start_group"),
                disable_notification=True,
            )
            return
        await message.reply(
            self.deps.t("start_private") if is_private else self.deps.t("start_group"),
            disable_notification=True,
        )

    async def handle_message(self, message, bot):
        text = message.text or message.caption or ""
        urls = self.deps.extract_urls(text)
        if not urls:
            return
        is_group = message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP)
        fu = message.from_user
        level = self.deps.resolve_access(
            fu.id if fu else None, fu.username if fu else None, message.chat.id, is_group
        )
        if level == "none":
            if self.deps.setting("notify_no_access", "0") == "1":
                await message.reply(self.deps.t("no_access"))
            return
        is_extended = level in ("extended", "admin")
        text_audio = self.deps._wants_audio(text) and (not self.deps.get_LITE())
        targets = [u for u in urls if is_extended or not self.deps._needs_extended(u)]
        if not targets:
            return
        targets = await self.deps.expand_targets(targets, is_extended)
        if not targets:
            return
        _cap = self.deps.tunable("max_links")
        if len(targets) > _cap:
            self.deps.get_logger().info(
                "Capping %d links to %d in chat %s", len(targets), _cap, message.chat.id
            )
            targets = targets[:_cap]
        trim = None if self.deps.get_LITE() else self.deps._extract_trim(text, urls)
        self.deps.get_logger().info(
            "Processing %d link(s) in chat %s (level=%s)", len(targets), message.chat.id, level
        )
        await asyncio.gather(
            *(
                self.deps.process_url(
                    bot,
                    message,
                    u,
                    is_extended,
                    self.deps._is_youtube_music(u) or (is_extended and text_audio),
                    trim=trim,
                )
                for u in targets
            ),
            return_exceptions=True,
        )


def register_handlers(dp, handlers):
    dp.message(Command("version"))(handlers.cmd_version)
    dp.message(Command("id"))(handlers.cmd_id)
    dp.message(Command("backup"))(handlers.cmd_backup)
    dp.message(Command("cookies"))(handlers.cmd_cookies)
    dp.message(
        F.text.func(
            lambda s: (
                bool(s)
                and (
                    s.lstrip().startswith("# Netscape")
                    or s.lstrip().startswith("# HTTP Cookie File")
                    # A pasted export of any supported site, not only Instagram:
                    # a YouTube-only paste used to fall through to the link
                    # handler and vanish without a word.
                    or ("\t" in s and any(k in s for k in (
                        ".instagram.com", "sessionid", ".youtube.com", ".google.com",
                        ".tiktok.com", ".facebook.com", "auth_token", "reddit_session")))
                )
            )
        )
    )(handlers.on_cookies_text)
    dp.message(F.document)(handlers.on_cookies_document)
    dp.message(Command("start", "help"))(handlers.cmd_start)
    dp.message(F.text | F.caption)(handlers.handle_message)
