"""
Telegram-bot for downloading videos from TikTok / YouTube Shorts / Instagram Reels
(+ full YouTube videos and MP3 extraction in private chats).

aiogram 3.x + yt-dlp, with tikwm/Cobalt fallbacks for TikTok photo carousels.

Chat behaviour:
- Group chats: only short-form (TikTok / IG Reels / FB / YouTube Shorts).
  Full YouTube (`youtube.com/watch`) links are ignored to avoid heavy downloads.
- Private chat: everything above PLUS full YouTube videos and MP3 extraction
  (write "mp3" / "аудіо" / "музика" next to the link).

Other features: integrity check before sending (re-download if corrupt / no audio),
MP3 named after the source, thumbnails + aspect ratio/duration (ffprobe/ffmpeg),
per-link file cache (only valid files), /health endpoint, smart quality fallback,
admin update notifications.
"""

import asyncio
import contextvars
import hashlib
import hmac
import io
import zipfile
import ipaddress
import json
import logging
import math
import os
import re
import shutil
import signal
import socket
import sqlite3
import tempfile
import threading
import time
import uuid
from enum import StrEnum
from functools import lru_cache
from contextlib import asynccontextmanager
from http.cookiejar import LoadError, MozillaCookieJar
from importlib.metadata import PackageNotFoundError, version as pkg_version
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit
from urllib.request import Request

import aiohttp
import aiosqlite
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.enums import ChatAction, ChatMemberStatus, ChatType
from aiogram.exceptions import TelegramRetryAfter, TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    ChatMemberUpdated,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    InputMediaVideo,
    Message,
)
from aiogram.utils.chat_action import ChatActionSender

from sdp.models import (
    RuntimeSettings, DownloadRequest, FailureKind, FailureInfo, JobView, HistoryResponse, DownloadResponse, jobs_openapi,
)

from sdp import process_runtime
from sdp.web_auth import ChatTarget, verify_webapp_init_data as verify_init_data
from sdp import downloaders
from sdp import http_routes
from sdp import telegram_handlers
from sdp.access import AccessPolicy, norm_ident, boolean_setting, bounded_setting
from sdp.settings import SettingsRepository
from sdp.database import Database
from sdp.migrations import MIGRATIONS, EVENT_COLUMNS, migrate
from sdp.queue import FairJobQueue as _FairJobQueue
from sdp.engines import EngineRequest, EngineRegistry, YtdlpEngine, CobaltEngine, TikwmEngine

class FairJobQueue(_FairJobQueue):
    def __init__(self):
        super().__init__(lambda key: tunable(key))

from sdp.failures import (
    _FAIL_PATTERNS, classify_failure, failure_info,
)

from sdp.cookie_format import (
    _COOKIE_AUTH, _COOKIE_KEYS, _VOLATILE_COOKIES, _VOLATILE_DOMAINS, strip_volatile_cookies, parse_cookies_txt, normalize_cookies_txt, _COBALT_SERVICES, cobalt_cookies_from, cookie_fingerprint, cookie_lifetime, classify_instagram_session,
)

from sdp.media_metadata import (
    _best_image, photos_from_dump,
)

# ----------------------------------------------------------------------------
# Config
# ----------------------------------------------------------------------------



RUNTIME = RuntimeSettings()















def env_secret(name, default=""):
    """Read a secret from <NAME>_FILE if it is set, otherwise from <NAME>.

    Anything placed in the environment is readable by everyone who can run
    `docker inspect`, and it is shown in plain text on the stack screen in
    Portainer. A file — a Docker secret, or just a file with tight permissions
    — is not, so the file wins whenever both are present.
    Усе, що покладено в оточення, читається кожним, хто може виконати
    `docker inspect`, і показується відкритим текстом на екрані стека в
    Portainer. Файл — секрет Docker або просто файл із вузькими правами —
    ні, тому за наявності обох перемагає файл.
    """
    path = os.getenv(name + "_FILE", "").strip()
    if path:
        try:
            return Path(path).read_text(encoding="utf-8").strip()
        except OSError as exc:
            # No logger yet at import time — stderr is what there is.
            print("[config] cannot read %s_FILE (%s): %s" % (name, path, exc))
    return os.getenv(name, default).strip()


BOT_TOKEN = env_secret("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0") or 0)
# LITE: drop the bot into a group and forget about it. No database, no cache,
# no Mini App, no private chat — just short videos where they are posted.
LITE = os.getenv("LITE", "0").strip().lower() in ("1", "true", "yes", "on")
# LITE only: chats the bot may work in. Empty = any group it is added to.
ALLOWED_CHATS = {
    c.strip() for c in os.getenv("ALLOWED_CHATS", "").replace(";", ",").split(",")
    if c.strip()
}
# Defaults for the two behaviour switches that LITE cannot edit at runtime.
AUDIO_TOO = os.getenv("AUDIO_TOO", "0").strip().lower() in ("1", "true", "yes", "on")
TITLES_MODE = os.getenv("TITLES_MODE", "private").strip().lower()
# Bot language when there is no database to store it in (LITE): uk | en.
BOT_LANG = os.getenv("BOT_LANG", "uk").strip().lower()
# How often to check for updates, in minutes. CHECK_INTERVAL_HOURS is still
# honoured for older deployments that set it.
_legacy_hours = os.getenv("CHECK_INTERVAL_HOURS")
CHECK_INTERVAL_MINUTES = int(
    os.getenv("CHECK_INTERVAL_MINUTES")
    or (int(_legacy_hours) * 60 if _legacy_hours else 15)
)
# Which repo to watch for updates. Defaults to upstream, so a fresh deploy
# tells its owner "time to Pull and redeploy" without any configuration.
# Point it at your own fork, or set GITHUB_REPO=off to stay silent.
UPSTREAM_REPO = "TameyAnderson/sdp-downloader"
GITHUB_REPO = os.getenv("GITHUB_REPO", UPSTREAM_REPO).strip()
if GITHUB_REPO.lower() in ("off", "no", "none", "0"):
    GITHUB_REPO = ""
GITHUB_BRANCH = os.getenv("GITHUB_BRANCH", "main").strip()
# Personal Access Token — потрібен ЛИШЕ для приватного репозиторію
# (fine-grained, доступ лише на читання Contents цього репо).
# Для публічного апстріму токен не потрібен взагалі.
GITHUB_TOKEN = env_secret("GITHUB_TOKEN")
# Local Bot API server lifts Telegram's 50 MB upload limit up to 2 GB.
# Set TELEGRAM_API_URL to http://telegram-bot-api:8081 after migrating (see README).
TELEGRAM_API_URL = os.getenv("TELEGRAM_API_URL", "").strip()
# With a local Bot API the limit is 2 GB; otherwise Telegram's 50 MB.
# An explicit non-empty MAX_FILE_SIZE_MB always wins.
_mb = os.getenv("MAX_FILE_SIZE_MB", "").strip()
MAX_FILE_SIZE = int(_mb or ("2000" if TELEGRAM_API_URL else "50")) * 1024 * 1024

# Where downloads are assembled. In the shipped stacks /tmp is a tmpfs, i.e.
# RAM with a hard ceiling — comfortable and fast for short clips, but a file
# larger than that ceiling cannot be downloaded at all, and the failure arrives
# as "No space left on device" from somewhere deep inside yt-dlp. Point this at
# a directory on the data volume if you raised MAX_FILE_MB for the local Bot API.
# Де збираються завантаження. У наших стеках /tmp — це tmpfs, тобто RAM із
# жорсткою стелею: зручно й швидко для коротких кліпів, але файл, більший за цю
# стелю, не завантажиться взагалі, а помилка прилетить як "No space left on
# device" звідкись із глибин yt-dlp. Якщо піднімав MAX_FILE_MB заради
# локального Bot API — вкажи тут теку на постійному томі.
WORK_DIR = os.getenv("WORK_DIR", "").strip() or tempfile.gettempdir()
# Refuse to start a job with less than this much room left. A deliberate floor
# rather than "MAX_FILE_SIZE x 2": on a small tmpfs that formula would refuse
# every job, including the short clips that fit perfectly well.
# Не братися за завдання, коли лишилось менше за це. Свідома нижня межа, а не
# "MAX_FILE_SIZE x 2": на невеликому tmpfs така формула відхиляла б геть усе,
# зокрема й короткі кліпи, які чудово вміщаються.
MIN_FREE_SPACE = int(os.getenv("MIN_FREE_MB", "256")) * 1024 * 1024
# Above this size the full decode is skipped even with VERIFY_DEEP on. 0 = never skip.
# Понад цей розмір повний декод пропускається навіть із увімкненим VERIFY_DEEP.
# 0 — не пропускати ніколи.
VERIFY_DEEP_MAX_SIZE = int(os.getenv("VERIFY_DEEP_MAX_MB", "300")) * 1024 * 1024
# Whole-job time limits, seconds. Short-form content that takes fifteen minutes
# is not going to succeed on the sixteenth.
# Ліміти часу на всю джобу, секунди. Коротке відео, яке качається п'ятнадцять
# хвилин, на шістнадцятій не дозавантажиться.
# Retention in days (0 = keep forever). Finished jobs only; the statistics are
# counted from events, so their retention is off unless asked for.
# Скільки днів зберігати (0 = завжди). Лише завершені джоби; статистика
# рахується з events, тож для них очищення вимкнене, поки його не попросять.
JOB_RETENTION_DAYS = int(os.getenv("JOB_RETENTION_DAYS", "90"))
EVENT_RETENTION_DAYS = int(os.getenv("EVENT_RETENTION_DAYS", "0"))
JOB_DEADLINE_SHORT = int(os.getenv("JOB_DEADLINE_SEC", "900"))
JOB_DEADLINE_LONG = int(os.getenv("JOB_DEADLINE_LONG_SEC", "3600"))
# Circuit breaker: this many failures in a row on one (platform, engine) pair
# take that engine out for a while.
# Запобіжник: стільки збоїв поспіль на парі (платформа, рушій) — і рушій
# вимикається на певний час.
ENGINE_TRIP_AFTER = int(os.getenv("ENGINE_TRIP_AFTER", "5"))
ENGINE_TRIP_SECONDS = float(os.getenv("ENGINE_TRIP_SECONDS", "600"))
# Largest .db the bot will accept back as a restore.
# Найбільший .db, який бот прийме назад як відновлення.
RESTORE_MAX_BYTES = int(os.getenv("RESTORE_MAX_MB", "64")) * 1024 * 1024
# Where to also write the session in Cobalt's own format. Empty = do not.
# Куди ще записати сесію у власному форматі Cobalt. Порожньо — не записувати.
COBALT_COOKIES_PATH = os.getenv("COBALT_COOKIES_PATH", "").strip()
# How long a running job may finish after a stop signal. Docker waits 10s by
# default before killing the container, so staying under that is the point.
# Скільки джоба, що вже виконується, може доробляти після сигналу зупинки.
# Docker типово чекає 10 с, перш ніж убити контейнер, — тож сенс у тому,
# щоб укластися в цей час.
SHUTDOWN_GRACE = float(os.getenv("SHUTDOWN_GRACE_SEC", "8"))
# 4, not 8: each one may run ffmpeg next to yt-dlp, and eight at once is an
# OOM on a 1–2 GB VPS. Raise it on bigger machines.
# 4, а не 8: кожне може запускати ffmpeg поруч з yt-dlp, і вісім одночасно —
# це OOM на VPS з 1–2 ГБ. На більших машинах підніми.
MAX_CONCURRENT_DOWNLOADS = int(os.getenv("MAX_CONCURRENT_DOWNLOADS", "4"))
# Messages sent while the bot was restarting: 1 = drop them (old behaviour),
# 0 = process them after the start.
# Повідомлення, надіслані під час рестарту: 1 = відкинути (як раніше),
# 0 = обробити після старту.
DROP_PENDING_UPDATES = os.getenv("DROP_PENDING_UPDATES", "1").strip().lower() in (
    "1", "true", "yes", "on")
# Telegram allows ~20 messages/minute per chat. On 429 we wait and retry
# instead of losing the upload; sends to one chat are spaced out.
FLOOD_MAX_RETRIES = int(os.getenv("FLOOD_MAX_RETRIES", "5"))
CHAT_SEND_INTERVAL = float(os.getenv("CHAT_SEND_INTERVAL", "1.0"))
# Anti-abuse: cap links per message and parallel downloads per user.
MAX_LINKS_PER_MESSAGE = int(os.getenv("MAX_LINKS_PER_MESSAGE", "10"))
MAX_PER_USER = int(os.getenv("MAX_PER_USER", "3"))
# Retry a job that died on a transient error (network blip, timeout).
JOB_RETRIES = int(os.getenv("JOB_RETRIES", "1"))
JOB_RETRY_DELAY = float(os.getenv("JOB_RETRY_DELAY", "5"))
# Notify when a download took longer than this (seconds). 0 = never.
LONG_JOB_NOTIFY = int(os.getenv("LONG_JOB_NOTIFY", "60"))
MAX_HEIGHT = int(os.getenv("MAX_HEIGHT", "720"))
# Lives on the botdata volume by default, so an upload survives redeploys.
COOKIES_FILE = os.getenv("COOKIES_FILE", "/data/cookies.txt").strip()
# Max size of an uploaded cookies file (bytes).
COOKIES_MAX_BYTES = int(os.getenv("COOKIES_MAX_BYTES", "262144"))
# Remind the admin this many days before the cookies session expires. 0 = off.
COOKIES_WARN_DAYS = int(os.getenv("COOKIES_WARN_DAYS", "3"))
PROXY = os.getenv("PROXY", "").strip()
# TikTok: go through the mobile API instead of parsing the web page — see
# _with_auth(). Empty value = off, back to the HTML parser.
# TikTok: ходити в мобільний API замість парсингу сторінки — див. _with_auth().
# Порожнє значення = вимкнено, повертаємось до розбору HTML.
TIKTOK_API_HOSTNAME = os.getenv(
    "TIKTOK_API_HOSTNAME", "api22-normal-c-useast2a.tiktokv.com").strip()

# Health endpoint + persistent file cache.
HEALTH_PORT = int(os.getenv("HEALTH_PORT", "8080"))
CACHE_FILE = os.getenv("CACHE_FILE", "/data/cache.json").strip()
CACHE_MAX = int(os.getenv("CACHE_MAX", "1000"))
# Кеш file_id: за замовчуванням ВИМКНЕНО. Зберігає лише ID, не відео.
ENABLE_CACHE = os.getenv("ENABLE_CACHE", "0").strip().lower() in ("1", "true", "yes", "on")
CACHE_CLEAR_INTERVAL_DAYS = int(os.getenv("CACHE_CLEAR_INTERVAL_DAYS", "7"))

# Verify each downloaded video decodes cleanly before sending (slower, but no
# broken/silent files). Set to 0 to disable the full decode pass.
VERIFY_MEDIA = os.getenv("VERIFY_MEDIA", "1").strip().lower() in ("1", "true", "yes", "on")
# Full decode of the whole file (thorough, slow). Off = fast check (probe + tail).
VERIFY_DEEP = os.getenv("VERIFY_DEEP", "0").strip().lower() in ("1", "true", "yes", "on")
# yt-dlp: download N fragments of one video in parallel (speeds up YouTube/HLS).
CONCURRENT_FRAGMENTS = int(os.getenv("CONCURRENT_FRAGMENTS", "5"))
# Anti-block pauses between requests. Off by default = faster; enable if blocked.
YTDLP_SLEEP = os.getenv("YTDLP_SLEEP", "0").strip().lower() in ("1", "true", "yes", "on")
# Generate a custom thumbnail per video (nicer preview, small time cost).
THUMBNAILS = os.getenv("THUMBNAILS", "1").strip().lower() in ("1", "true", "yes", "on")
# Prefer H.264/AAC between formats of the SAME resolution (never lowers it):
# AV1/VP9/Opus in MP4 often does not play in Telegram on iPhone.
# Перевага H.264/AAC між форматами ОДНАКОВОЇ роздільності (не знижує її):
# AV1/VP9/Opus у MP4 часто не грає в Telegram на iPhone.
PREFER_H264 = os.getenv("PREFER_H264", "1").strip().lower() in ("1", "true", "yes", "on")
# One `yt-dlp -J` before downloading: pick formats offline, skip rungs that
# are over the size limit, never fetch the same format twice.
# Один `yt-dlp -J` перед завантаженням: вибір форматів офлайн, пропуск
# сходинок понад ліміт розміру, жодного повторного завантаження того самого.
YTDLP_PREFLIGHT = os.getenv("YTDLP_PREFLIGHT", "1").strip().lower() in ("1", "true", "yes", "on")
# Mini App (Telegram Web App), served over HTTPS via a Cloudflare tunnel.
WEBAPP_ENABLED = (os.getenv("WEBAPP_ENABLED", "0").strip().lower()
                  in ("1", "true", "yes", "on")) and not LITE
INDEX_HTML_PATH = os.getenv("INDEX_HTML_PATH", "/app/index.html")
# Reject Mini App requests whose signature is older than this (seconds). 0 = off.
# initData is re-signed by Telegram every time the Mini App opens, so a short
# window costs nothing but limits a leaked one. Was 24 h.
# Telegram перепідписує initData при кожному відкритті Mini App, тож коротке
# вікно нічого не коштує, але обмежує витеклий. Було 24 год.
WEBAPP_AUTH_TTL = int(os.getenv("WEBAPP_AUTH_TTL", "7200"))
# SQLite for events log / history / stats (kept on the botdata volume).
STATS_DB = os.getenv("STATS_DB", "/data/stats.db")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)

ENABLE_COBALT = os.getenv("ENABLE_COBALT", "1").strip().lower() in ("1", "true", "yes", "on")
COBALT_API_URL = os.getenv("COBALT_API_URL", "http://cobalt-api:9010").strip()
# Optional secondary Cobalt endpoint (e.g. a public instance) tried as last resort.
COBALT_FALLBACK_URL = os.getenv("COBALT_FALLBACK_URL", "").strip()
# Instagram often returns a broken/partial answer that becomes fine seconds later,
# so retry the same Cobalt request before moving on to another engine.
COBALT_RETRIES = int(os.getenv("COBALT_RETRIES", "2"))
COBALT_RETRY_DELAY = float(os.getenv("COBALT_RETRY_DELAY", "3"))

ENABLE_TIKWM = os.getenv("ENABLE_TIKWM", "1").strip().lower() in ("1", "true", "yes", "on")
TIKWM_API = os.getenv("TIKWM_API", "https://tikwm.com/api/").strip()

# PO-token провайдер (bgutil) — обхід YouTube-захисту. Порожньо = вимкнено.
POT_PROVIDER_URL = os.getenv("POT_PROVIDER_URL", "http://bgutil-provider:4416").strip()


def _env_bool(name, default=True):
    return os.getenv(name, "1" if default else "0").strip().lower() in ("1", "true", "yes", "on")


ENABLE_TIKTOK = _env_bool("ENABLE_TIKTOK", True)
ENABLE_YOUTUBE = _env_bool("ENABLE_YOUTUBE", True)
ENABLE_INSTAGRAM = _env_bool("ENABLE_INSTAGRAM", True)
ENABLE_FACEBOOK = _env_bool("ENABLE_FACEBOOK", True)


# ----------------------------------------------------------------------------
# Service registry. Each entry: URL patterns, engine order (cobalt/ytdlp),
# access tier and default state. New services default to OFF — enable them
# per-service from the Mini App (svc:<id> setting) or ENABLE_<ID> env.
# ----------------------------------------------------------------------------
SERVICES = {
    "youtube": {"label": "YouTube", "default": True, "tier": "yt", "merge": True,
                "engines": ("ytdlp", "cobalt"),
                "pats": [r"(?:www\.|m\.)?youtube\.com/shorts/[^\s]*",
                         r"(?:www\.|m\.|music\.)?youtube\.com/watch\?[^\s]*",
                         r"(?:www\.|m\.|music\.)?youtube\.com/playlist\?[^\s]*",
                         r"youtu\.be/[^\s]*"]},
    "tiktok": {"label": "TikTok", "default": True, "tier": "basic", "carousel": True,
               "engines": ("ytdlp", "cobalt"),
               "pats": [r"(?:www\.|vm\.|vt\.|m\.)?(?:tiktok\.com|douyin\.com)/[^\s]*"]},
    "instagram": {"label": "Instagram", "default": True, "tier": "basic", "strip": True,
                  "engines": ("cobalt", "ytdlp"),
                  "pats": [r"(?:www\.|m\.)?(?:instagram\.com|instagr\.am)/[^\s]*"]},
    # merge: Facebook's progressive "hd" file has no known height, so the
    # single-file-first selector took it at any cap; DASH + audio respects it.
    # merge: прогресивний "hd" у Facebook без відомої висоти, тож селектор
    # «спершу один файл» брав його за будь-якого капу; DASH + аудіо капу слухається.
    "facebook": {"label": "Facebook", "default": True, "tier": "basic", "merge": True,
                 "engines": ("cobalt", "ytdlp"),
                 "pats": [r"(?:www\.|m\.|web\.)?facebook\.com/[^\s]*", r"fb\.watch/[^\s]*"]},
    "twitter": {"hidden": True, "label": "Twitter / X", "default": False, "tier": "basic",
                "engines": ("cobalt", "ytdlp"),
                "pats": [r"(?:www\.|mobile\.)?(?:twitter\.com|x\.com)/[^\s]*"]},
    "reddit": {"hidden": True, "label": "Reddit", "default": False, "tier": "basic",
               "engines": ("cobalt", "ytdlp"),
               "pats": [r"(?:www\.|old\.)?reddit\.com/[^\s]*", r"redd\.it/[^\s]*"]},
    "pinterest": {"hidden": True, "label": "Pinterest", "default": False, "tier": "basic",
                  "engines": ("cobalt", "ytdlp"),
                  "pats": [r"(?:www\.|[a-z]{2}\.)?pinterest\.[a-z.]+/[^\s]*", r"pin\.it/[^\s]*"]},
    "tumblr": {"hidden": True, "label": "Tumblr", "default": False, "tier": "basic",
               "engines": ("cobalt", "ytdlp"),
               "pats": [r"[a-z0-9-]+\.tumblr\.com/[^\s]*", r"(?:www\.)?tumblr\.com/[^\s]*"]},
    "snapchat": {"hidden": True, "label": "Snapchat", "default": False, "tier": "basic",
                 "engines": ("cobalt", "ytdlp"),
                 "pats": [r"(?:www\.)?snapchat\.com/[^\s]*"]},
    "bluesky": {"hidden": True, "label": "Bluesky", "default": False, "tier": "basic",
                "engines": ("cobalt", "ytdlp"),
                "pats": [r"(?:www\.)?bsky\.app/[^\s]*"]},
    "vimeo": {"hidden": True, "label": "Vimeo", "default": False, "tier": "extended", "merge": True,
              "engines": ("ytdlp", "cobalt"),
              "pats": [r"(?:www\.|player\.)?vimeo\.com/[^\s]*"]},
    "dailymotion": {"hidden": True, "label": "Dailymotion", "default": False, "tier": "extended", "merge": True,
                    "engines": ("ytdlp", "cobalt"),
                    "pats": [r"(?:www\.)?dailymotion\.com/[^\s]*", r"dai\.ly/[^\s]*"]},
    "bilibili": {"hidden": True, "label": "Bilibili", "default": False, "tier": "extended", "merge": True,
                 "engines": ("ytdlp", "cobalt"),
                 "pats": [r"(?:www\.)?bilibili\.(?:com|tv)/[^\s]*", r"b23\.tv/[^\s]*"]},
    "twitch": {"label": "Twitch", "default": False, "tier": "extended", "merge": True,
               "engines": ("ytdlp", "cobalt"),
               "pats": [r"(?:www\.|clips\.|m\.)?twitch\.tv/[^\s]*"]},
    "soundcloud": {"label": "SoundCloud", "default": False, "tier": "basic", "audio": True,
                   "engines": ("ytdlp", "cobalt"),
                   "pats": [r"(?:www\.|m\.)?soundcloud\.com/[^\s]*", r"snd\.sc/[^\s]*"]},
    "spotify": {"label": "Spotify", "i18n": "svc_spotify", "default": False, "tier": "basic",
                "audio": True, "resolve": True, "engines": ("ytdlp",),
                "pats": [r"open\.spotify\.com/(?:intl-[a-z]+/)?track/[^\s]*"]},
    "deezer": {"label": "Deezer", "i18n": "svc_deezer", "default": False, "tier": "basic",
               "audio": True, "resolve": True, "engines": ("ytdlp",),
               "pats": [r"(?:www\.)?deezer\.com/(?:[a-z]{2}/)?track/[^\s]*",
                        r"deezer\.page\.link/[^\s]*"]},
    "bandcamp": {"hidden": True, "label": "Bandcamp", "default": False, "tier": "basic", "audio": True,
                 "engines": ("ytdlp", "cobalt"),
                 "pats": [r"[a-z0-9-]+\.bandcamp\.com/(?:track|album)/[^\s]*",
                          r"(?:www\.)?bandcamp\.com/[^\s]*"]},
    # Keep LAST: only URLs recognised by a site-specific yt-dlp extractor.
    "allin": {"label": "All-in", "i18n": "svc_allin", "default": False, "tier": "extended",
              "merge": True, "engines": ("ytdlp",), "pats": [r"[^\s]+"]},
}

for _sid, _svc in SERVICES.items():
    _svc["_re"] = re.compile(r"https?://(?:" + "|".join(_svc["pats"]) + r")", re.IGNORECASE)


def service_enabled(sid):
    svc = SERVICES.get(sid)
    if not svc:
        return False
    if svc.get("hidden"):
        # Niche platforms are not shown separately — they come with "All-in"
        # (and keep their own optimised engine chain instead of plain yt-dlp).
        return service_enabled("allin")
    v = setting("svc:" + sid, None)
    if v is not None:
        return str(v).strip().lower() in ("1", "true", "yes", "on")
    env = os.getenv("ENABLE_" + sid.upper())
    if env is not None:
        return env.strip().lower() in ("1", "true", "yes", "on")
    return bool(svc.get("default", False))

# Long videos (full YouTube in private): try up to 4K, step down, not below 1080.
LONG_MAX_HEIGHT = int(os.getenv("LONG_MAX_HEIGHT", "2160"))
LONG_MIN_HEIGHT = int(os.getenv("LONG_MIN_HEIGHT", "720"))
PLAYLIST_MAX = int(os.getenv("PLAYLIST_MAX", "20"))
_STEPS = (4320, 2160, 1440, 1080, 720, 480, 360)


def quality_ladder():
    """Short-form ladder, rebuilt on every job so the cap can change live.

    Every standard rung below the cap, not just {cap, 480, 360}: when 1080
    did not fit, the bot used to jump straight to 480 past a perfectly good 720.
    Кожна стандартна сходинка під капом, а не лише {cap, 480, 360}: коли 1080
    не вміщався, бот стрибав одразу на 480, минаючи цілком придатний 720.
    """
    cap = tunable("max_height")
    return sorted({cap} | {h for h in _STEPS if h < cap}, reverse=True)


def manual_ladder(want_h):
    """Ladder for a quality picked by hand, capped by the admin's ceiling.

    The ceiling is the larger of the two caps the admin controls, so a manual
    1080 still works with the default MAX_HEIGHT=720, but nobody pulls 4K on a
    bot whose owner limited long videos to 1080.
    Стеля — більший з двох капів адміна: ручний 1080 працює і з типовим
    MAX_HEIGHT=720, але ніхто не тягне 4K, якщо власник обмежив довгі до 1080.
    """
    ceiling = max(tunable("max_height"), tunable("long_max_height"))
    top = min(int(want_h), ceiling)
    return sorted({top} | {h for h in _STEPS if h < top}, reverse=True)


def long_ladder():
    lo, hi = tunable("long_min_height"), tunable("long_max_height")
    if lo > hi:
        lo = hi
    return [h for h in _STEPS if lo <= h <= hi] or [hi]

WATCHED_PACKAGES = ("yt-dlp", "aiogram")

class _JobIdFilter(logging.Filter):
    """Stamp every line with the job it belongs to.

    Several downloads run at once and their lines interleave, so reading a log
    meant guessing which "yt-dlp 480p" belonged to which link. The job id is
    already in a contextvar; this only puts it where it can be seen.
    Кілька завантажень ідуть одночасно, і їхні рядки перемішуються — читати лог
    означало вгадувати, до якого посилання належить котре «yt-dlp 480p».
    Ідентифікатор джоби вже лежить у contextvar, тут він лише стає видимим.
    """

    def filter(self, record):
        job = _JOB.get() if "_JOB" in globals() else None
        record.job = ("[%s] " % str(job["id"])[:8]) if job else ""
        return True


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(job)s%(message)s",
)
for _handler in logging.getLogger().handlers:
    _handler.addFilter(_JobIdFilter())
logger = logging.getLogger("video-bot")

# Set this only if you deliberately point the bot at something on your own
# network. It disables the check below entirely.
# Вмикай, лише якщо свідомо наводиш бота на щось у власній мережі.
# Це повністю вимикає перевірку нижче.
ALLOW_PRIVATE_HOSTS = os.getenv("ALLOW_PRIVATE_HOSTS", "0").strip().lower() in (
    "1", "true", "yes", "on")

# Panel API: how many requests one caller may make per window.
# API панелі: скільки запитів дозволено одному відвідувачу за вікно.
API_RATE_LIMIT = int(os.getenv("API_RATE_LIMIT", "120"))
API_RATE_WINDOW = float(os.getenv("API_RATE_WINDOW", "60"))
_api_hits = {}           # caller key -> [monotonic timestamps]


def _addr_is_public(raw):
    try:
        addr = ipaddress.ip_address(raw)
    except ValueError:
        return False
    return not (addr.is_private or addr.is_loopback or addr.is_link_local
                or addr.is_reserved or addr.is_multicast or addr.is_unspecified)


def _own_service_hosts():
    """Hosts that belong to this deployment and are internal on purpose."""
    hosts = set()
    for raw in (COBALT_API_URL, COBALT_FALLBACK_URL, TELEGRAM_API_URL, POT_PROVIDER_URL):
        if not raw:
            continue
        try:
            parts = urlsplit(raw if "//" in raw else "//" + raw)
        except ValueError:
            continue
        if parts.hostname:
            hosts.add((parts.hostname.lower(), parts.port))
    return hosts


async def url_is_safe(url, internal_ok=False):
    """Refuse a link that points back inside our own network.

    The All-in service matches any URL whatsoever, so a link dropped in a group
    can aim the downloader at the host itself: a router panel, a neighbouring
    container, or the cloud metadata service on 169.254.169.254, which hands
    credentials to anything asking from inside. yt-dlp would fail to extract
    such a page, but the request still goes out — and the request IS the attack.

    The check resolves the name here and now, so a server that answers with a
    public address and then flips to a private one (DNS rebinding) can still
    slip past. Stopping that needs pinning the resolved address for the whole
    download, which is not something yt-dlp lets us do from outside.

    Сервіс All-in підходить під будь-яке посилання взагалі, тож лінк, кинутий
    у групу, здатен навести завантажувач на сам сервер: панель роутера, сусідній
    контейнер або службу метаданих на 169.254.169.254, яка віддає облікові дані
    кожному, хто спитає зсередини. yt-dlp таку сторінку не розбере, але запит
    усе одно піде — а сам запит і є атакою.

    Перевірка резолвить ім'я тут і зараз, тому сервер, який спершу віддає
    публічну адресу, а потім приватну (DNS rebinding), ще може прослизнути.
    Щоб закрити й це, треба закріпити резолвлену адресу на весь час
    завантаження, а такої можливості yt-dlp ззовні не дає.
    """
    if ALLOW_PRIVATE_HOSTS:
        return True
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if parts.scheme not in ("http", "https"):
        logger.warning("Refused a non-http link (%s)", parts.scheme or "no scheme")
        return False
    host = (parts.hostname or "").lower()
    if not host:
        return False
    # Only a link WE produced may point at our own services. A link typed by
    # a user got the same exemption, so anyone could reach the Cobalt or Bot
    # API port from outside by simply naming it.
    # Лише посилання, яке зробили МИ, може вести на наші ж сервіси. Посилання
    # від користувача мало той самий виняток, тож будь-хто міг дотягнутись до
    # порту Cobalt чи Bot API ззовні, просто назвавши його.
    if internal_ok and (host, parts.port) in _own_service_hosts():
        return True
    try:
        infos = await asyncio.to_thread(socket.getaddrinfo, host, parts.port or None,
                                        0, socket.SOCK_STREAM)
    except Exception:  # noqa: BLE001
        logger.warning("Could not resolve %s — refusing the link", host)
        return False
    for info in infos:
        ip = info[4][0]
        if not _addr_is_public(ip):
            logger.warning("Refused a link aimed inside the network: %s -> %s", host, ip)
            return False
    return True


class Limiter:
    """Semaphore whose ceiling can be changed from the panel between jobs."""

    def __init__(self, key):
        self._key = key
        self._cond = asyncio.Condition()
        self._busy = 0

    def limit(self):
        return tunable(self._key)

    async def __aenter__(self):
        async with self._cond:
            await self._cond.wait_for(lambda: self._busy < self.limit())
            self._busy += 1
        return self

    async def __aexit__(self, *_exc):
        async with self._cond:
            self._busy -= 1
            self._cond.notify()
        return False

    def idle(self):
        return self._busy == 0


download_semaphore = Limiter("max_concurrent")
_media_gate = asyncio.Semaphore(RUNTIME.ffmpeg_concurrency)
_user_sems = {}          # user_id -> Limiter (parallel downloads per user)
_chat_last_send = {}     # chat_id -> monotonic timestamp of the last send
_chat_send_lock = {}     # chat_id -> asyncio.Lock

# Background tasks the loop must not lose. asyncio keeps only a weak reference,
# so a task nobody else holds can be collected while it is still running and
# simply stop — with no error anywhere.
# Фонові задачі, які не можна загубити. asyncio тримає лише слабке посилання,
# тож задачу, яку більше ніхто не тримає, збирач сміття може прибрати просто
# посеред роботи, і вона мовчки зникне — без жодної помилки.
_background = set()


def spawn(coro):
    """Start a background task and keep a strong reference until it finishes."""
    task = asyncio.create_task(coro)
    _background.add(task)
    task.add_done_callback(_background.discard)
    return task


def _user_gate(user_id):
    """Per-user gate for parallel downloads.

    Limiter re-reads its ceiling on every entry, so a change from the panel
    reaches the jobs already queued. Rebuilding a Semaphore instead — as this
    used to do — left the running jobs holding the old gate while a brand-new,
    completely free one stood next to it, and the limit was briefly doubled.
    Ліміт паралельних завантажень на користувача. Limiter перечитує стелю на
    кожному вході, тож зміна з панелі діє й на вже поставлені в чергу джоби.
    Перестворення Semaphore, як було раніше, лишало запущені джоби на старому
    воротарі, а поряд ставав новий і геть порожній — ліміт на мить подвоювався.
    """
    gate = _user_sems.get(user_id)
    if gate is None:
        gate = _user_sems[user_id] = Limiter("max_per_user")
    return gate


class FloodMiddleware:
    """Outgoing-request middleware: survives Telegram's rate limit (429) and
    spaces out messages sent to the same chat."""

    async def __call__(self, make_request, bot, method):
        chat_id = getattr(method, "chat_id", None)
        max_retries = tunable("flood_retries")

        async def space_out():
            """Hold the gap before an attempt and stamp the attempt that runs.

            Doing this once before the loop meant a retry after a 429 went out
            with no gap at all, and the stored timestamp kept pointing at the
            attempt Telegram had just rejected — so the next message measured
            its wait from the wrong moment and could fire too early as well.
            Витримати паузу перед спробою і зафіксувати ту спробу, що реально
            йде. Коли це робилось один раз до циклу, повтор після 429 летів
            узагалі без паузи, а збережена мітка часу лишалась на спробі, яку
            Telegram щойно відхилив, — тож наступне повідомлення рахувало
            паузу від неправильного моменту й теж могло піти зарано.
            """
            interval = tunable("chat_interval")
            if chat_id is None or interval <= 0:
                return
            lock = _chat_send_lock.setdefault(chat_id, asyncio.Lock())
            async with lock:
                last = _chat_last_send.get(chat_id, 0.0)
                wait = interval - (time.monotonic() - last)
                if wait > 0:
                    await asyncio.sleep(wait)
                _chat_last_send[chat_id] = time.monotonic()

        for attempt in range(max_retries + 1):
            await space_out()
            try:
                return await make_request(bot, method)
            except TelegramRetryAfter as exc:
                if attempt >= max_retries:
                    logger.error("Flood limit: giving up after %d retries", attempt)
                    raise
                delay = getattr(exc, "retry_after", 5) + 1
                logger.warning("Flood limit hit, waiting %ss (retry %d/%d)",
                               delay, attempt + 1, max_retries)
                await asyncio.sleep(delay)
        raise RuntimeError("unreachable")

_notified = {}


# ----------------------------------------------------------------------------
# i18n (UK / EN) - global language, switched from the Mini App settings
# ----------------------------------------------------------------------------

T = {
    "uk": {
        "too_big_media": "⚠️ Медіа завелике (ліміт {mb} МБ).",
        "too_big_video": "⚠️ Відео завелике навіть у мінімальній якості (ліміт {mb} МБ).",
        "cant_whole_file": "⚠️ не вдалося отримати цілий файл, спробуй трохи пізніше.",
        "too_big_audio": "⚠️ Аудіо завелике (ліміт {mb} МБ).",
        "cant_audio": "⚠️ не вдалося витягти аудіо.",
        "cant_link": "⚠️ не вдалося обробити посилання.",
        "no_space": "⚠️ На сервері закінчилось місце. Спробуй трохи пізніше.",
        "err_private": "🔒 Пост закритий — потрібен доступ до акаунта.",
        "tg_file_mode": ("Увімкни TELEGRAM_LOCAL=1 у сервісі telegram-bot-api та "
                         "перествори його контейнер: сервер повернув відносний шлях замість локального файла."),
        "tg_file_mount": ("Локальний файл Telegram недоступний. Перевір спільний том "
                          "tgapi-data у контейнерах video-bot і telegram-bot-api та права читання."),
        "story_session": ("🔒 Для Instagram Stories потрібна чинна Instagram-сесія. "
                          "Адміністратору: відкрий цю сторіс у залогіненому браузері "
                          "та онови cookies.txt бота з цього акаунта."),
        "story_access": ("🔒 Instagram не надав доступ до цієї сторіс. Перевір, чи вона "
                         "ще доступна акаунту, чиї cookies використовує бот. "
                         "Якщо у браузері вона відкривається — онови cookies.txt; "
                         "якщо помилка лишиться, перевір сесію та логи на сервері."),
        "err_age": "🔞 Віковий доступ. Потрібні cookies залогіненого акаунта.",
        "err_geo": "🌍 Недоступно з країни, де стоїть сервер.",
        "err_gone": "🗑 Пост видалено або він більше не існує.",
        "err_extractor": "🛠 Сервіс змінив розмітку — чекаємо оновлення yt-dlp.",
        "cant_carousel": "⚠️ не вдалося завантажити карусель.",
        "cant_video": "⚠️ не вдалося завантажити відео за цим посиланням.",
        "proc_error": "⚠️ Сталася помилка під час обробки.",
        "no_access": "⛔ У вас немає доступу до цього бота.",
        "start_private": ("Надішли посилання на відео (TikTok, YouTube, Instagram, "
                          "Facebook) - поверну відео.\nДодай слово «mp3» поруч із "
                          "YouTube-силкою - витягну аудіо."),
        "start_group": "Кидай короткі відео (TikTok / Reels / Shorts) - завантажу.",
        "checking_versions": "Перевіряю версії…",
        "your_id": "Твій id: {id}",
        "bot_started": "✅ s.d.p працює\n\nВерсії:\n{r}",
        "lite_private": ("Я працюю в групах. Додай мене в чат — і я качатиму звідти\nкороткі відео з посилань."),
        "err_timeout": "час очікування вичерпано.",
        "err_rate": "⏳ Сервіс тимчасово обмежив запити. Спробуй пізніше.",
        "err_ig_blocked": ("📷 Instagram не віддав пост: він не прийняв сесію з cookies "
                           "(відкликана чи потрібне підтвердження) або притиснув IP сервера. "
                           "Власнику: /cookies check і, якщо треба, свіжі cookies."),
        "err_botcheck": ("🤖 YouTube вимагає підтвердити, що це не бот. Це перевірка "
                         "сервера (PO-токен/IP), а не закритий пост — спробуй пізніше."),
        "err_cookies_broken": ("🍪 Файл cookies бота пошкоджений, тож його тимчасово "
                               "не використано. Власнику варто надіслати новий."),
        "silent_note": "🔇 Звукової доріжки в джерелі немає — відео надіслано без звуку.",
        "err_network": "⚠️ Тимчасова мережева помилка. Спробуй пізніше.",
        "err_internal": "внутрішня помилка: {err}",
        "err_download": "не вдалося завантажити за цим посиланням.",
        "err_nofile": "файл не знайдено після завантаження.",
        "rep_version": "\U0001f534 нова версія: {sha} — {msg}",
        "rep_lib": "\U0001f534 {name}: {cur} \u2192 {latest} (є оновлення)",
        "rep_ck_forever": "⚪ cookies: строк не вказаний; авторизацію не перевірено",
        "queue_full": "⏳ Черга заповнена. Спробуй після завершення поточних завдань.",
        "rep_ck_expired": "\U0001f534 cookies: ЧАС ОНОВИТИ",
        "rep_ck_soon": "\U0001f7e1 cookies: лишилось ~{days} дн.",
        "rep_ck_ok": "\U0001f7e2 cookies: ще ~{days} дн.",
        "no_platforms": "ЖОДНОЇ (всі вимкнено!)",
        "svc_spotify": "Spotify (пошук на YouTube)",
        "svc_deezer": "Deezer (пошук на YouTube)",
        "svc_allin": "All-in — усі інші сайти (1500+)",
        "new_version": ("🆕 Вийшла нова версія s.d.p — час оновитись.\n"
                        "Зробіть Pull and redeploy у Portainer.\n{what}"),
        "new_lib": "🆕 Вийшла нова версія {name} ({cur} → {latest}) — зробіть Pull and redeploy.",
        "done_long": "✅ Готово (зайняло {s} с).",
        "ck_saved": ("🍪 Cookies збережено: {n} записів ({sites}).\n"
                     "Ключі: {auth}. До планового оновлення ~{days} дн. Авторизацію не перевірено.\n"
                     "yt-dlp тепер основний для Instagram/Facebook."),
        "ck_status": ("🍪 Cookies збережені: {n} записів ({sites}).\n"
                      "Ключі: {auth}. До планового оновлення ~{days} дн. Авторизацію не перевірено."),
        "ck_absent": "Cookies не підключені. Надішли файл cookies.txt сюди — я збережу.",
        "ck_no_auth": "⚠️ У файлі немає ключів сесії (sessionid/c_user). Експортуй cookies із залогіненого браузера.",
        "ck_bad": "⚠️ Не вдалося прочитати файл. Потрібен формат Netscape (cookies.txt).",
        "ck_bad_at": " Перший битий рядок: {n}.",
        "ck_fetch_fail": ("⚠️ Не вдалося забрати файл із Telegram: {err}\n"
                          "Обхід: відкрий cookies.txt у блокноті, скопіюй увесь текст "
                          "і надішли його сюди звичайним повідомленням."),
        "ck_too_big": "⚠️ Файл завеликий для cookies.",
        "ck_deleted": "🍪 Cookies видалено. Instagram знову працюватиме лише з публічними постами.",
        "bk_ok": "💾 Резервна копія бази ({kb} КБ): статистика, налаштування, білі списки.",
        "bk_none": "Базу ще не створено — немає що зберігати.",
        "rs_ok": ("♻️ Базу відновлено з копії: {n} записів.\n"
                  "Стару збережено поруч як stats.db.replaced."),
        "rs_bad": "⚠️ Не вдалося відновити базу: {why}. Поточна лишилась без змін.",
        "rs_too_big": "⚠️ Файл завеликий для відновлення.",
        "bk_fail": "⚠️ Не вдалося зробити резервну копію.",
        "ck_expiring": ("⏳ Cookies спливають приблизно через {days} дн.\n"
                        "Онови сесію: зайди в акаунт, експортуй cookies.txt "
                        "і надішли файл сюди — я збережу."),
        "ck_expired": ("🔴 Настав строк планового оновлення cookies.\n"
                       "Надішли свіжий cookies.txt сюди, щоб відновити."),
        "ck_delete_fail": "⚠️ Не вдалося видалити файл cookies.",
        "cobalt_on": "увімк.",
        "cobalt_off": "вимк.",
    },
    "en": {
        "too_big_media": "⚠️ Media too large (limit {mb} MB).",
        "too_big_video": "⚠️ Video too large even at the lowest quality (limit {mb} MB).",
        "cant_whole_file": "⚠️ couldn't fetch a complete file, please try again a bit later.",
        "too_big_audio": "⚠️ Audio too large (limit {mb} MB).",
        "cant_audio": "⚠️ couldn't extract audio.",
        "cant_link": "⚠️ couldn't process the link.",
        "no_space": "⚠️ The server has run out of space. Try again a bit later.",
        "err_private": "🔒 The post is private — it needs account access.",
        "tg_file_mode": ("Set TELEGRAM_LOCAL=1 on the telegram-bot-api service and recreate "
                         "its container: the server returned a relative path instead of a local file."),
        "tg_file_mount": ("The local Telegram file is unavailable. Check the shared tgapi-data "
                          "volume in video-bot and telegram-bot-api and its read permissions."),
        "story_session": ("🔒 Instagram Stories need a valid Instagram session. "
                          "Admin: open this story in a logged-in browser and update "
                          "the bot's cookies.txt from that account."),
        "story_access": ("🔒 Instagram did not grant access to this story. Check that it "
                         "is still available to the account whose cookies the bot uses. "
                         "If it opens in the browser, update cookies.txt; if the error "
                         "persists, check the session and logs on the server."),
        "err_age": "🔞 Age-restricted. Cookies from a logged-in account are needed.",
        "err_geo": "🌍 Not available from the country the server sits in.",
        "err_gone": "🗑 The post was deleted or no longer exists.",
        "err_extractor": "🛠 The site changed its markup — waiting for a yt-dlp update.",
        "cant_carousel": "⚠️ couldn't download the carousel.",
        "cant_video": "⚠️ couldn't download the video from this link.",
        "proc_error": "⚠️ Something went wrong while processing.",
        "no_access": "⛔ You don't have access to this bot.",
        "start_private": ("Send a video link (TikTok, YouTube, Instagram, Facebook) - "
                          "I'll return the video.\nAdd the word 'mp3' next to a YouTube "
                          "link - I'll extract the audio."),
        "start_group": "Drop short videos (TikTok / Reels / Shorts) - I'll download them.",
        "checking_versions": "Checking versions…",
        "your_id": "Your id: {id}",
        "bot_started": "✅ s.d.p is running\n\nVersions:\n{r}",
        "lite_private": ("I work in groups. Add me to a chat and I will grab\nshort videos from the links posted there."),
        "err_timeout": "timed out.",
        "err_rate": "⏳ The service is limiting requests. Try again later.",
        "err_ig_blocked": ("📷 Instagram refused the post: it did not accept the cookies "
                           "session (revoked or a checkpoint) or throttles the server IP. "
                           "Owner: /cookies check and fresh cookies if needed."),
        "err_botcheck": ("🤖 YouTube wants proof this is not a bot. It is a check on the "
                         "server (PO token/IP), not a private post — try again later."),
        "err_cookies_broken": ("🍪 The bot's cookies file is broken, so it was left out. "
                               "The owner should send a new one."),
        "silent_note": "🔇 The source has no audio track — the video was sent without sound.",
        "err_network": "⚠️ Temporary network error. Try again later.",
        "err_internal": "internal error: {err}",
        "err_download": "could not download from this link.",
        "err_nofile": "no file found after the download.",
        "rep_version": "\U0001f534 new version: {sha} — {msg}",
        "rep_lib": "\U0001f534 {name}: {cur} \u2192 {latest} (update available)",
        "rep_ck_forever": "⚪ cookies: expiry unspecified; authentication not verified",
        "queue_full": "⏳ Queue is full. Try again after current jobs finish.",
        "rep_ck_expired": "\U0001f534 cookies: REFRESH DUE",
        "rep_ck_soon": "\U0001f7e1 cookies: ~{days} days left",
        "rep_ck_ok": "\U0001f7e2 cookies: ~{days} days left",
        "no_platforms": "NONE (everything is disabled!)",
        "svc_spotify": "Spotify (searched on YouTube)",
        "svc_deezer": "Deezer (searched on YouTube)",
        "svc_allin": "All-in — every other site (1500+)",
        "new_version": ("🆕 A new s.d.p version is out — time to update.\n"
                        "Run Pull and redeploy in Portainer.\n{what}"),
        "new_lib": "🆕 A new {name} version is out ({cur} → {latest}) — please run Pull and redeploy.",
        "done_long": "✅ Done (took {s}s).",
        "ck_saved": ("🍪 Cookies saved: {n} entries ({sites}).\n"
                     "Keys: {auth}. Refresh due in ~{days} days. Authentication unverified.\n"
                     "yt-dlp is now the primary engine for Instagram/Facebook."),
        "ck_status": ("🍪 Cookies stored: {n} entries ({sites}).\n"
                      "Keys: {auth}. Refresh due in ~{days} days. Authentication unverified."),
        "ck_absent": "No cookies yet. Send a cookies.txt file here and I will store it.",
        "ck_no_auth": "⚠️ No session keys in the file (sessionid/c_user). Export cookies from a logged-in browser.",
        "ck_bad": "⚠️ Could not read the file. Netscape format (cookies.txt) is required.",
        "ck_bad_at": " First broken line: {n}.",
        "ck_fetch_fail": ("⚠️ Could not fetch the file from Telegram: {err}\n"
                          "Workaround: open cookies.txt, copy the whole text "
                          "and send it here as a normal message."),
        "ck_too_big": "⚠️ That file is too large for cookies.",
        "ck_deleted": "🍪 Cookies removed. Instagram will fall back to public posts only.",
        "bk_ok": "💾 Database backup ({kb} KB): stats, settings, access lists.",
        "bk_none": "No database yet — nothing to back up.",
        "rs_ok": ("♻️ Database restored from the backup: {n} records.\n"
                  "The old one is kept next to it as stats.db.replaced."),
        "rs_bad": "⚠️ Could not restore the database: {why}. The current one is untouched.",
        "rs_too_big": "⚠️ That file is too large to restore from.",
        "bk_fail": "⚠️ Backup failed.",
        "ck_expiring": ("⏳ Cookies expire in about {days} days.\n"
                        "Refresh the session: log in, export cookies.txt "
                        "and send the file here — I will store it."),
        "ck_expired": ("🔴 Cookies are due for a scheduled refresh.\n"
                       "Send a fresh cookies.txt here to restore access."),
        "ck_delete_fail": "⚠️ Could not delete the cookies file.",
        "cobalt_on": "on",
        "cobalt_off": "off",
    },
}


def svc_label(svc):
    """Service name in the current language (falls back to the plain label)."""
    key = svc.get("i18n")
    return t(key) if key else svc["label"]


def cur_lang():
    lang = (setting("lang", BOT_LANG) or BOT_LANG).lower()
    return lang if lang in T else "uk"


def t(key, **kw):
    d = T.get(cur_lang(), T["uk"])
    s = d.get(key) or T["uk"].get(key, key)
    return s.format(**kw) if kw else s


# ----------------------------------------------------------------------------
# Live download progress (in-memory job registry, streamed from yt-dlp)
# ----------------------------------------------------------------------------

_JOB = contextvars.ContextVar("dl_job", default=None)
# True when an engine returned a file we refused for quality reasons
# (silent / image instead of video) — only then a lenient retry makes sense.
_SOFT_REJECT = contextvars.ContextVar("soft_reject", default=False)
_TRIM = contextvars.ContextVar("dl_trim", default=None)
_QUALITY = contextvars.ContextVar("dl_quality", default=None)   # max height
_TARGET_H = contextvars.ContextVar("dl_target_h", default=None) # top rung of this job
_TITLE = contextvars.ContextVar("dl_title", default=None)       # caption for the file
_ABR = contextvars.ContextVar("dl_abr", default=None)           # mp3 kbps
_TRIM_RE = re.compile(r"(\d{1,2}:\d{2}(?::\d{2})?|\d{1,4})\s*-\s*(\d{1,2}:\d{2}(?::\d{2})?|\d{1,4})")


def _parse_ts(s):
    s = s.strip()
    if ":" in s:
        sec = 0
        for p in s.split(":"):
            sec = sec * 60 + int(p or 0)
        return sec
    return int(s or 0)


def trim_active():
    return _TRIM.get() is not None


def _extract_trim(text, urls=()):
    scrub = text or ""
    for u in urls:
        scrub = scrub.replace(u, " ")
    m = _TRIM_RE.search(scrub)
    if not m:
        return None
    try:
        a, b = _parse_ts(m.group(1)), _parse_ts(m.group(2))
    except Exception:  # noqa: BLE001
        return None
    if 0 <= a < b and (b - a) <= 3600:
        return (a, b)
    return None
_progress = {}  # job_id -> dict
_job_tasks = {}  # job_id -> isolated task; cancellation never cancels a whole batch
_disk_reservations = {}
_restoring = False




_fair_jobs = FairJobQueue()


async def dispatch_job(bot, message, url, is_private, want_audio, via, trim, quality, abr, job):
    async with _fair_jobs.slot(job["user_id"]):
        return await _execute_job(bot, message, url, is_private, want_audio,
                                  via, trim, quality, abr, job)


def reserve_job_disk(job):
    """Conservative admission budget, not a claim to know an unknown video's size."""
    available = free_space()
    reserve = max(RUNTIME.disk_reserve_mb * 1024 * 1024,
                  int((job.get("retained_from") or {}).get("size", 0)))
    if available is not None and available - sum(_disk_reservations.values()) < MIN_FREE_SPACE + reserve:
        return False
    _disk_reservations[job["id"]] = reserve
    return True
PROGRESS_TEMPLATE = ("download:JBP %(progress.downloaded_bytes)s "
                     "%(progress.total_bytes)s %(progress.total_bytes_estimate)s "
                     "%(progress.eta)s %(progress.speed)s")


def _new_job(message, source, mode):
    chat = getattr(message, "chat", None)
    fu = getattr(message, "from_user", None)
    uid = getattr(fu, "id", None) if fu else getattr(chat, "id", None)
    job = {
        "id": uuid.uuid4().hex[:12],
        "ts": time.time(),
        "updated": time.time(),
        "user_id": uid,
        "chat_id": getattr(chat, "id", None),
        "chat_title": (getattr(chat, "title", None) or getattr(chat, "first_name", None)
                       or getattr(chat, "username", None)),
        "source": source,
        "mode": mode,
        "status": "queued",
        "pct": None,
        "eta": None,
        "speed": None,
        "size": None,
        "thumb": None,
    }
    _progress[job["id"]] = job
    return job


def _num(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _eta_to_sec(s):
    total = 0
    for val, unit in re.findall(r"(\d+)\s*([hms])", s):
        total += int(val) * {"h": 3600, "m": 60, "s": 1}[unit]
    return total or _num(s)


def _size_to_bytes(num, unit):
    mult = {"B": 1, "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3,
            "K": 1000, "M": 1000**2, "G": 1000**3}.get(unit, 1)
    v = _num(num)
    return v * mult if v is not None else None


def _update_job_progress(job, line):
    line = line.strip()
    if not line:
        return
    if line.startswith("JBP "):
        p = line.split()
        dl = _num(p[1]) if len(p) > 1 else None
        total = (_num(p[2]) if len(p) > 2 else None) or (_num(p[3]) if len(p) > 3 else None)
        eta = _num(p[4]) if len(p) > 4 else None
        spd = _num(p[5]) if len(p) > 5 else None
        if total and dl is not None and total > 0:
            job["pct"] = max(0.0, min(100.0, round(dl / total * 100, 1)))
        if eta is not None:
            job["eta"] = int(eta)
        if spd is not None:
            job["speed"] = spd
        job["status"] = "downloading"
        job["updated"] = time.time()
        return
    m = re.search(r"\((\d+(?:\.\d+)?)%\)", line)  # aria2c external downloader
    if m:
        job["pct"] = float(m.group(1))
        e = re.search(r"ETA:\s*([0-9hms]+)", line)
        if e:
            job["eta"] = _eta_to_sec(e.group(1))
        d = re.search(r"DL:\s*([0-9.]+)\s*([KMGT]?i?B)", line)
        if d:
            job["speed"] = _size_to_bytes(d.group(1), d.group(2))
        job["status"] = "downloading"
        job["updated"] = time.time()


def _finish_job(job, status):
    if status in ("sent", "sent_silent"):
        job["status"] = "done"
        job["pct"] = 100.0
    elif status == "toobig":
        job["status"] = "toobig"
    elif status in ("cancelled", "interrupted"):
        job["status"] = status
    else:
        job["status"] = "error"
    job["eta"] = 0
    job["updated"] = time.time()

    async def _drop():
        await asyncio.sleep(25)
        _progress.pop(job["id"], None)

    spawn(_drop())


# ----------------------------------------------------------------------------
# Persistent file-id cache (url -> {kind, file_id})
# ----------------------------------------------------------------------------

_cache = {}


def titles_mode():
    """Where to show the post/video title: off | private | all."""
    v = str(setting("titles_mode", TITLES_MODE) or TITLES_MODE).lower()
    return v if v in ("off", "private", "all") else "private"


def audio_too_enabled():
    """Also send the soundtrack as a separate MP3 next to short videos."""
    v = setting("audio_too", None)
    if v is None:
        return AUDIO_TOO
    return str(v).lower() in ("1", "true", "yes", "on")


_cookie_view = {"key": None, "ok": False, "info": {}}


def cookie_state():
    """(ok, info) of the cookies file, re-parsed only when the file changes."""
    if not COOKIES_FILE:
        return False, {"reason": "none"}
    path = Path(COOKIES_FILE)
    try:
        st = path.stat()
    except OSError:
        return False, {"reason": "none"}
    key = (st.st_mtime_ns, st.st_size)
    if _cookie_view["key"] != key:
        try:
            text = path.read_text(encoding="utf-8-sig")
            ok, info = parse_cookies_txt(text) if text.strip() else (False, {"reason": "empty"})
        except (OSError, UnicodeDecodeError):
            ok, info = False, {"reason": "unreadable"}
        if not ok and info.get("reason") in ("empty", "malformed", "unreadable"):
            logger.warning("Cookies file %s is %s — not passing it to yt-dlp",
                           COOKIES_FILE, info["reason"])
        _cookie_view.update(key=key, ok=ok, info=info)
    return _cookie_view["ok"], _cookie_view["info"]


# yt-dlp platform id -> cookie service in sdp.cookie_format._COOKIE_AUTH
_COOKIE_HOSTS = (("twitter", ("x.com", "twitter.com")), ("reddit", ("reddit.com",)))


def cookie_service(url):
    if not url:
        return None
    plat = _platform(url)
    if plat in ("instagram", "facebook", "tiktok", "youtube"):
        return plat
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return None
    for svc, hosts in _COOKIE_HOSTS:
        if any(host == h or host.endswith("." + h) for h in hosts):
            return svc
    return None


def cookies_ready(service=None):
    """A parsed cookies file with a login; for `service`, one that is still alive.

    It used to be "the file exists and is not empty": YouTube-only, expired or
    broken cookies all counted as ready and switched Instagram/Facebook to
    yt-dlp-first for no reason.
    Раніше це було «файл є і не порожній»: cookies лише від YouTube, прострочені
    чи биті — усі вважались готовими й без причини перемикали
    Instagram/Facebook на yt-dlp першим.
    """
    ok, info = cookie_state()
    if not ok:
        return False
    if service is None:
        return True
    summary = (info.get("services") or {}).get(service)
    if not summary:
        return False
    expires = summary.get("expires")
    return not (expires and expires <= time.time())


def cookies_for(url=None):
    """Should yt-dlp get --cookies for this link?

    Yes for any file that parses (a site outside our list may still need it),
    no for an empty/broken file, and no when this very service's login has
    expired — a dead session gets "log in" pages where anonymous works.
    Так для будь-якого файла, що парситься; ні для порожнього/битого; ні,
    коли саме для цього сервісу логін прострочений.
    """
    ok, info = cookie_state()
    if not ok and info.get("reason") != "no_auth":
        return False
    service = cookie_service(url)
    if service:
        summary = (info.get("services") or {}).get(service)
        if summary and summary.get("expires") and summary["expires"] <= time.time():
            return False
    return True


_engine_state = {}       # (platform, engine) -> [failures in a row, open until]
_inflight = {}           # cache key -> asyncio.Lock, one download per link


def _inflight_lock(key):
    lock = _inflight.get(key)
    if lock is None:
        lock = _inflight[key] = asyncio.Lock()
    return lock


def engine_available(plat, eng):
    """False while an engine is tripped for this platform.

    When a site changes something, one engine starts failing on every link of
    that platform while the other still works. Without this the bot spends the
    full ladder on the broken one first, every single time, and every download
    becomes a minute slower for as long as the breakage lasts.
    Коли сайт щось міняє, один рушій починає падати на кожному посиланні цієї
    платформи, тоді як інший ще працює. Без цього бот щоразу спершу витрачає
    цілу драбину на зламаному, і кожне завантаження стає на хвилину довшим на
    весь час поломки.
    """
    if ENGINE_TRIP_AFTER <= 0:
        return True
    fails, until = _engine_state.get((plat, eng), (0, 0.0))
    if until and time.monotonic() < until:
        return False
    return True


def engine_result(plat, eng, ok):
    key = (plat, eng)
    if ok:
        _engine_state.pop(key, None)
        return
    if ENGINE_TRIP_AFTER <= 0:
        return
    fails, until = _engine_state.get(key, (0, 0.0))
    fails += 1
    if fails >= ENGINE_TRIP_AFTER:
        until = time.monotonic() + ENGINE_TRIP_SECONDS
        fails = 0
        logger.warning("Engine %s for %s failed %d times in a row — pausing it for %ds",
                       eng, plat, ENGINE_TRIP_AFTER, int(ENGINE_TRIP_SECONDS))
    _engine_state[key] = (fails, until)


def job_deadline(url):
    """Whole-job time limit. Long YouTube gets the generous one.

    Mirrors the per-subprocess timeouts: a full YouTube video may legitimately
    take half an hour, a short clip never should.
    Повторює таймаути окремих підпроцесів: повне відео з YouTube законно може
    качатись пів години, короткий кліп — ніколи.
    """
    return JOB_DEADLINE_LONG if _is_full_youtube(url) else JOB_DEADLINE_SHORT


def engine_order(sid, svc):
    """Engine order for a service, decided per service, not by "any cookies".

    Instagram: Cobalt first, always. yt-dlp hands back video-only formats for
    public Reels, so with it first every reel cost a silent download before
    Cobalt; it stays as the fallback for private posts with a live session.
    Facebook: yt-dlp first only with a live Facebook login (Cobalt supports
    public Facebook only), otherwise Cobalt.
    Override from the panel: engine_pref = auto | cobalt | ytdlp.
    Instagram: Cobalt завжди першим — yt-dlp для публічних Reels віддає
    формати без звуку. Facebook: yt-dlp першим лише з живим логіном Facebook.
    """
    engines = list(svc.get("engines", ("ytdlp", "cobalt")))
    if sid not in ("instagram", "facebook"):
        return engines
    pref = str(setting("engine_pref", "auto") or "auto").lower()
    if pref == "auto":
        pref = "ytdlp" if sid == "facebook" and cookies_ready("facebook") else "cobalt"
    if pref in ("ytdlp", "cobalt"):
        engines = [pref] + [e for e in engines if e != pref]
    return engines


def cache_enabled():
    if LITE:
        return False           # nothing is written to disk in LITE
    v = setting("cache", None)
    if v is None:
        return ENABLE_CACHE
    return str(v).strip().lower() in ("1", "true", "yes", "on")


# Bumped whenever the shape of a key changes, so old entries are dropped
# instead of never matching again and sitting there until eviction.
# Піднімається щоразу, коли міняється формат ключа, — щоб старі записи
# викидались, а не висіли мертвим вантажем до витіснення.
CACHE_FORMAT = 3


def _api_fingerprint():
    """Which Telegram API issued the file_ids in this cache.

    A file_id only works on the server that handed it out: move from the cloud
    API to a local Bot API server (or back) and every stored id turns into
    "wrong file identifier" — a cache that looks fine and answers with errors.
    Який саме Telegram API видав ці file_id. Ідентифікатор дійсний лише на
    тому сервері, що його видав: переїзд із хмарного API на локальний Bot API
    (чи назад) перетворює кожен збережений id на "wrong file identifier" —
    кеш виглядає справним, а віддає помилки.
    """
    return TELEGRAM_API_URL or "cloud"


def cache_load():
    global _cache
    _cache = {}
    if not cache_enabled():
        return
    try:
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:  # noqa: BLE001
        return
    if not isinstance(data, dict) or "items" not in data:
        logger.info("Cache from an older format dropped")
        return
    if data.get("api") != _api_fingerprint():
        logger.warning("Telegram API changed (%s -> %s): cache dropped, "
                       "its file_id values belong to the other server",
                       data.get("api"), _api_fingerprint())
        return
    if data.get("format") != CACHE_FORMAT:
        logger.info("Cache format %s -> %s: dropped", data.get("format"), CACHE_FORMAT)
        return
    _cache = data["items"]
    logger.info("Cache loaded: %d entries", len(_cache))


def cache_save():
    try:
        os.makedirs(os.path.dirname(CACHE_FILE) or ".", exist_ok=True)
        tmp = CACHE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"format": CACHE_FORMAT, "api": _api_fingerprint(),
                       "items": _cache}, f)
        os.replace(tmp, CACHE_FILE)
    except Exception:  # noqa: BLE001
        logger.warning("Cache save failed")


_cache_dirty = False


def cache_save_soon():
    """Mark the cache as changed; the write happens off the event loop.

    json.dump of the whole cache ran inline on every stored file_id — blocking
    I/O in the middle of the loop, on the path of every single download. With
    no loop running (tests, shutdown) there is nothing to block, so the write
    happens immediately and behaviour stays predictable.
    json.dump усього кеша виконувався прямо на місці при кожному збереженому
    file_id — блокуючий запис посеред циклу подій, на шляху кожного окремого
    завантаження. Коли циклу немає (тести, зупинка), блокувати нічого, тож
    запис іде одразу й поведінка лишається передбачуваною.
    """
    global _cache_dirty
    _cache_dirty = True
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        cache_flush_sync()


def cache_flush_sync():
    global _cache_dirty
    if _cache_dirty:
        _cache_dirty = False
        cache_save()


async def cache_flush():
    global _cache_dirty
    if _cache_dirty:
        _cache_dirty = False
        await asyncio.to_thread(cache_save)


def _ckey(url, audio):
    """Quality is part of the identity of a cached file, not a detail.

    Without it one download at 480p answers every later request for the same
    link — including one asking for maximum quality — and the user gets 480p
    with nothing to indicate why.
    Якість — частина того, ЩО саме лежить у кеші, а не подробиця. Без неї одне
    завантаження в 480p відповідає на всі наступні запити того самого лінка,
    зокрема на запит максимальної якості, і користувач отримує 480p без жодної
    підказки, чому.
    """
    if audio:
        return "a:%s:%s" % (_ABR.get() or "auto", url)
    # "auto" means whatever the caps are right now: raising MAX_HEIGHT must
    # not keep serving the 720p copies made under the old cap.
    # «auto» — це поточні капи: підняття MAX_HEIGHT не має й далі віддавати
    # 720p-копії, зроблені під старим капом.
    quality = _QUALITY.get() or "auto%d-%d" % (tunable("max_height"),
                                               tunable("long_max_height"))
    return "v:%s:%s" % (quality, url)


def cache_get(url, audio):
    if not cache_enabled() or trim_active():
        return None
    return _cache.get(_ckey(url, audio))


def cache_set(url, audio, kind, file_id):
    if not cache_enabled() or trim_active():
        return
    _cache[_ckey(url, audio)] = {"kind": kind, "file_id": file_id}
    while len(_cache) > tunable("cache_max"):
        _cache.pop(next(iter(_cache)))
    cache_save_soon()


def cache_del(url, audio):
    _cache.pop(_ckey(url, audio), None)
    cache_save_soon()


def cache_clear():
    _cache.clear()
    cache_save_soon()


def cache_info():
    """What the panel shows: entries kept and the size of cache.json on disk."""
    try:
        size = Path(CACHE_FILE).stat().st_size
    except Exception:  # noqa: BLE001
        size = 0
    return {"entries": len(_cache), "bytes": int(size), "max": tunable("cache_max")}


# How long a chat or a user may sit idle before its bookkeeping is dropped.
# Скільки чат чи користувач можуть простоювати, поки їхній облік не приберуть.
STATE_TTL = 3600.0


def prune_state():
    """Drop per-chat and per-user bookkeeping nobody is using any more.

    Each of these is keyed by a chat or a user and nothing ever removed an
    entry: a bot living in a busy group collects one lock, one timestamp and
    one gate per participant and keeps them until it restarts. Each is tiny;
    together they are a process that only grows.
    (_notified is deliberately absent — its keys are the fixed set of package
    names, so it cannot grow.)
    Кожен із цих словників має ключем чат або користувача, і жоден запис ніколи
    не видалявся: бот у жвавій групі збирає по замку, мітці часу й воротарю на
    кожного учасника й тримає їх до перезапуску. Кожен запис крихітний, разом —
    процес, який лише росте.
    (_notified тут свідомо немає — його ключі це фіксований набір імен пакетів,
    тож він рости не може.)
    """
    now = time.monotonic()
    for chat_id, last in list(_chat_last_send.items()):
        if now - last < STATE_TTL:
            continue
        lock = _chat_send_lock.get(chat_id)
        if lock is not None and lock.locked():
            continue                      # a send is going out right now
        _chat_last_send.pop(chat_id, None)
        _chat_send_lock.pop(chat_id, None)
    for chat_id, lock in list(_chat_send_lock.items()):
        if chat_id not in _chat_last_send and not lock.locked():
            _chat_send_lock.pop(chat_id, None)     # lock without a timestamp
    for uid, gate in list(_user_sems.items()):
        if gate.idle():
            _user_sems.pop(uid, None)
    for key, lock in list(_inflight.items()):
        if not lock.locked():
            _inflight.pop(key, None)
    for key, hits in list(_api_hits.items()):
        fresh = [t for t in hits if now - t < API_RATE_WINDOW]
        if fresh:
            _api_hits[key] = fresh
        else:
            _api_hits.pop(key, None)


def free_space():
    """Bytes left in the work directory, or None if it cannot be measured."""
    try:
        return shutil.disk_usage(WORK_DIR).free
    except OSError:
        return None


def check_workdir_capacity():
    """Say at startup whether the work directory can hold what we promise.

    In the shipped stacks /tmp is a 1 GB tmpfs while MAX_FILE_MB goes up to
    2000 with the local Bot API. Nothing checks that those two agree, so the
    mismatch surfaces much later as "No space left on device" from inside
    yt-dlp, on a link that looks perfectly ordinary.
    Сказати на старті, чи вміщає робоча тека те, що ми обіцяємо. У наших стеках
    /tmp — це tmpfs на 1 ГБ, тоді як MAX_FILE_MB із локальним Bot API сягає
    2000. Ніщо не звіряє ці два числа, тож розбіжність спливає значно пізніше —
    як "No space left on device" зсередини yt-dlp, на цілком звичайному лінку.
    """
    try:
        total = shutil.disk_usage(WORK_DIR).total
    except OSError:
        logger.warning("Work directory %s is not reachable", WORK_DIR)
        return
    need = MAX_FILE_SIZE * 2          # video + audio, then the merged result
    mb = 1024 * 1024
    if total < need:
        logger.warning(
            "Work dir %s holds %d MB, but MAX_FILE_MB=%d needs about %d MB while "
            "merging. Large downloads will fail with 'No space left on device' — "
            "raise the tmpfs size or point WORK_DIR at a disk.",
            WORK_DIR, total // mb, MAX_FILE_SIZE // mb, need // mb)
    else:
        logger.info("Work dir: %s (%d MB)", WORK_DIR, total // mb)


_last_db_prune = [float("-inf")]


async def housekeeping_loop():
    """Sweep the in-memory bookkeeping and flush the cache to disk."""
    while True:
        await asyncio.sleep(300)
        try:
            prune_state()
            await cache_flush()
            await asyncio.to_thread(clean_retained_media)
            if not LITE and time.monotonic() - _last_db_prune[0] > 6 * 3600:
                _last_db_prune[0] = time.monotonic()
                jobs, events = await asyncio.to_thread(
                    _database.prune, JOB_RETENTION_DAYS, EVENT_RETENTION_DAYS)
                if jobs or events:
                    logger.info("Retention: removed %d old job(s), %d event(s)", jobs, events)
        except Exception:  # noqa: BLE001
            logger.exception("housekeeping failed")


async def cache_cleaner_loop():
    """Periodically wipe the file-id cache; the period is editable in the panel."""
    while True:
        days = tunable("cache_clear_days")
        if days <= 0 or not cache_enabled():
            await asyncio.sleep(3600)      # off for now — look again in an hour
            continue
        await asyncio.sleep(days * 86400)
        if tunable("cache_clear_days") > 0 and cache_enabled():
            cache_clear()
            logger.info("Cache cleared (scheduled every %d days)", days)


_database = Database(lambda: STATS_DB, lambda: RUNTIME.history_limit)
_db_local = _database.local

# ----------------------------------------------------------------------------
# Stats / events (SQLite)
# ----------------------------------------------------------------------------


# Bumped when the file underneath is swapped (a restore). Every thread notices
# on its next call and reopens instead of holding a handle to a deleted file.
# Піднімається, коли файл під нами підмінили (відновлення). Кожен потік помічає
# це на наступному виклику й перевідкриває зʼєднання замість того, щоб тримати
# дескриптор видаленого файлу.


def db_conn():
    return _database.connection()


def db_reopen():
    _database.reopen()


# Schema history. Each step runs once, in order, and the file remembers how far
# it got in PRAGMA user_version.
# Історія схеми. Кожен крок виконується один раз і по порядку, а файл памʼятає,
# де зупинився, у PRAGMA user_version.












async def save_job(job):
    await save_jobs([job])


async def save_jobs(jobs):
    if not LITE:
        await _database.save_jobs(jobs)


async def job_history(uid, admin=False, limit=50, before=None, status=None, search="", before_id=None):
    return await _database.history(uid, admin, limit, before, status, search, before_id)


async def recover_jobs():
    if not LITE:
        await _database.recover_jobs()


async def resume_queued_jobs(bot):
    """Resume only private jobs durably known not to have begun delivery."""
    if LITE:
        return
    async with aiosqlite.connect(STATS_DB, timeout=10) as con:
        cursor = await con.execute("SELECT payload FROM jobs WHERE status='interrupted' ORDER BY created,id")
        rows = await cursor.fetchall()
    for row in rows:
        job = json.loads(row[0])
        uid = job.get("user_id")
        if (job.get("interrupted_stage") != "queued" or job.get("delivery_uncertain")
                or job.get("cancel_requested") or not uid or job.get("chat_id") != uid):
            continue
        level = resolve_access(uid, None, uid, False)
        urls = extract_urls(job.get("url", ""))
        extended = level in ("extended", "admin")
        if (level == "none" or len(urls) != 1 or
                (not extended and (_needs_extended(urls[0]) or job["mode"] == "audio"))):
            continue
        active = [j for j in _progress.values() if j["status"] == "queued"]
        if (len(active) >= RUNTIME.queue_limit or
                sum(j["user_id"] == uid for j in active) >= RUNTIME.user_queue_limit):
            continue
        job.update(status="queued", updated=time.time())
        _progress[job["id"]] = job
        await save_job(job)
        spawn(process_url(bot, ChatTarget(bot, uid), urls[0], extended, job["mode"] == "audio",
                          job.get("via", "miniapp"), job.get("trim"), job.get("quality"),
                          job.get("abr"), job))


async def persist_progress_loop():
    """Write the progress of every running job in ONE transaction.

    One connection per job every 3 s was a lot of SQLite churn with a busy
    queue; save_jobs() already takes a list.
    Одне з'єднання на кожну джобу кожні 3 с — забагато для SQLite при
    завантаженій черзі; save_jobs() і так приймає список.
    """
    while True:
        await asyncio.sleep(3)
        running = [dict(job) for job in list(_progress.values()) if job["id"] in _job_tasks]
        if not running:
            continue
        try:
            await save_jobs(running)
        except Exception:
            logger.exception("Could not persist job progress")


async def job_stage(stage):
    job = _JOB.get()
    if job is not None:
        job.update(status=stage, updated=time.time())
        await save_job(job)


def retained_media_path(item):
    """Only our generated basenames inside persistent storage are ever accepted."""
    if not isinstance(item, dict):
        return None
    name = item.get("name", "")
    if not isinstance(name, str) or not re.fullmatch(r"[a-f0-9]{12}\.(video|audio|album)", name):
        return None
    root = Path(STATS_DB).resolve().parent / "retained-media"
    path = root / name
    if path.is_symlink() or root.is_symlink() or not path.is_file():
        return None
    if item.get("expires", 0) <= time.time():
        return None
    return path


_retention_lock = threading.Lock()


def retain_failed_upload(path, kind, job_id):
    """Keep a failed single-file upload briefly; bounded, private, no source fetch."""
    if LITE or not RUNTIME.retention_seconds or not RUNTIME.retention_max_mb:
        return None
    if kind not in {"video", "audio", "album"} or not re.fullmatch(r"[a-f0-9]{12}", job_id):
        return None
    root = Path(STATS_DB).resolve().parent / "retained-media"
    with _retention_lock:
        if root.is_symlink():
            return None
        root.mkdir(mode=0o700, exist_ok=True)
        files = [p for p in root.iterdir() if p.is_file() and not p.is_symlink()
                 and re.fullmatch(r"[a-f0-9]{12}\.(video|audio|album)", p.name)]
        for old in files:
            if old.stat().st_mtime + RUNTIME.retention_seconds <= time.time():
                old.unlink(missing_ok=True)
        size = path.stat().st_size
        used = sum(p.stat().st_size for p in files if p.exists() and p != path)
        if used + size > RUNTIME.retention_max_mb * 1024 * 1024:
            return None
        dst = root / (job_id + "." + kind)
        shutil.move(str(path), str(dst))
        os.chmod(dst, 0o600)
        os.utime(dst, None)
        return {"name": dst.name, "kind": kind, "size": size,
                "expires": int(time.time()) + RUNTIME.retention_seconds}


async def deliver_file(send, path, kind):
    await job_stage("sending")
    try:
        return await send()
    except Exception as exc:
        job = _JOB.get()
        if job is not None:
            job["delivery_uncertain"] = not isinstance(exc, (TelegramBadRequest, TelegramForbiddenError))
            try:
                job["retained"] = await asyncio.to_thread(retain_failed_upload, path, kind, job["id"])
            except Exception:
                logger.warning("Could not retain failed upload for job %s", job["id"])
        raise


def clean_retained_media():
    if LITE:
        return
    root = Path(STATS_DB).resolve().parent / "retained-media"
    with _retention_lock:
        if not root.is_dir() or root.is_symlink():
            return
        for path in root.iterdir():
            if (path.is_file() and not path.is_symlink()
                    and re.fullmatch(r"[a-f0-9]{12}\.(video|audio|album)", path.name)
                    and path.stat().st_mtime + RUNTIME.retention_seconds <= time.time()):
                path.unlink(missing_ok=True)


async def send_retained(message, item):
    src = retained_media_path(item)
    if src is None:
        raise FileNotFoundError("Retained media expired")
    with tempfile.TemporaryDirectory(prefix="vbot_retry_", dir=WORK_DIR) as work:
        if item["kind"] == "album":
            media = await asyncio.to_thread(read_retained_album, src, Path(work))
            await send_album_files(message, media)
            try:
                src.unlink(missing_ok=True)
            except OSError:
                logger.warning("Retained album cleanup deferred")
            return "sent"
        path = Path(work) / ("media.mp3" if item["kind"] == "audio" else "media.mp4")
        await asyncio.to_thread(shutil.copyfile, src, path)
        if item["kind"] == "video":
            await send_video_with_meta(message, path)
        else:
            await deliver_file(lambda: message.reply_audio(FSInputFile(path), disable_notification=True),
                               path, "audio")
        try:
            src.unlink(missing_ok=True)
        except OSError:
            logger.warning("Retained upload cleanup deferred")
        return "sent"


def retain_album(media, job_id):
    if not RUNTIME.retention_seconds or not RUNTIME.retention_max_mb:
        return None
    if sum(Path(one.media.path).stat().st_size for one in media) > RUNTIME.retention_max_mb * 1024 * 1024:
        return None
    with tempfile.TemporaryDirectory(prefix="vbot_album_", dir=WORK_DIR) as work:
        archive = Path(work) / "album.zip"
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as output:
            for index, one in enumerate(media):
                kind = "photo" if isinstance(one, InputMediaPhoto) else "video"
                output.write(one.media.path, f"{index:06d}.{kind}")
        return retain_failed_upload(archive, "album", job_id)


def read_retained_album(archive, root):
    media = []
    with zipfile.ZipFile(archive) as source:
        entries = source.infolist()
        if (not entries or len(entries) > 1000 or
                sum(entry.file_size for entry in entries) > RUNTIME.retention_max_mb * 1024 * 1024):
            raise ValueError("Invalid retained album size")
        for index, entry in enumerate(entries):
            if not re.fullmatch(r"[0-9]{6}\.(photo|video)", entry.filename):
                raise ValueError("Invalid retained album entry")
            path = root / str(index)
            with source.open(entry) as incoming, path.open("xb") as output:
                shutil.copyfileobj(incoming, output)
            cls = InputMediaPhoto if entry.filename.endswith(".photo") else InputMediaVideo
            media.append(cls(media=FSInputFile(path)))
    return media


async def send_album_files(message, media):
    sent_count = 0
    try:
        for group in _chunked(media, 10):
            await job_stage("sending")
            if len(group) == 1:
                one = group[0]
                if isinstance(one, InputMediaPhoto):
                    await message.reply_photo(one.media, disable_notification=True)
                else:
                    w, h, duration = await probe_video(Path(one.media.path))
                    await message.reply_video(one.media, supports_streaming=True,
                                              width=w or None, height=h or None,
                                              duration=duration or None, disable_notification=True)
            else:
                await message.reply_media_group(group, disable_notification=True)
            sent_count += len(group)
    except (Exception, asyncio.CancelledError) as exc:
        job = _JOB.get()
        if job is not None:
            job["delivery_uncertain"] = not isinstance(exc, (TelegramBadRequest, TelegramForbiddenError))
            job["album_sent_count"] = job.get("album_sent_count", 0) + sent_count
            try:
                job["retained"] = await asyncio.to_thread(retain_album, media[sent_count:], job["id"])
            except Exception:
                logger.warning("Could not retain album for job %s", job["id"])
        raise

# What every event row is written with. Used to vet a restored file before it
# replaces the live one — see restore_backup().
# Чим записується кожна подія. Використовується, щоб перевірити файл
# відновлення, перш ніж він замінить робочий — див. restore_backup().


def db_migrate(con):
    return migrate(con, MIGRATIONS)


def db_init():
    if LITE:
        logger.info("LITE: no database, nothing is stored")
        return
    try:
        con = db_conn()
        old_version = con.execute("PRAGMA user_version").fetchone()[0]
        if 0 < old_version < len(MIGRATIONS):
            backup_path = Path(STATS_DB + ".schema-v%d.bak" % old_version)
            if not backup_path.exists():
                backup = sqlite3.connect(str(backup_path))
                try:
                    con.backup(backup)
                finally:
                    backup.close()
        db_migrate(con)
        logger.info("Stats DB ready: %s (schema v%d)", STATS_DB,
                    con.execute("PRAGMA user_version").fetchone()[0])
    except Exception:  # noqa: BLE001
        global _db_healthy
        _db_healthy = False
        logger.exception("db_init failed — access is now admin-only")


def _db_record_sync(row):
    if LITE:
        return
    try:
        con = db_conn()
        con.execute(
            "INSERT INTO events(ts,user_id,chat_id,chat_type,chat_title,platform,"
            "source,url,status,via,size,thumb_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", row,
        )
        con.commit()
    except Exception:  # noqa: BLE001
        logger.exception("db_record failed")


async def record_event(message, url, platform, source, status, via):
    try:
        chat = getattr(message, "chat", None)
        chat_id = getattr(chat, "id", None)
        ctype = getattr(chat, "type", None)
        ctype = getattr(ctype, "value", ctype)
        title = (
            getattr(chat, "title", None)
            or getattr(chat, "username", None)
            or getattr(chat, "first_name", None)
        )
        fu = getattr(message, "from_user", None)
        user_id = getattr(fu, "id", None) if fu else None
        job = _JOB.get() or {}
        row = (int(time.time()), user_id, chat_id, str(ctype) if ctype else None,
               title, platform, source, url, status, via,
               job.get("size"), job.get("thumb"))
        await asyncio.to_thread(_db_record_sync, row)
    except Exception:  # noqa: BLE001
        logger.exception("record_event failed")


def _source_label(url, platform, want_audio):
    if want_audio:
        return "audio"
    if platform == "youtube":
        return "youtube_shorts" if "/shorts/" in url.lower() else "youtube_video"
    if platform == "tiktok":
        return "tiktok_video"
    return platform or "other"


def _db_query(sql, params=()):
    return _database.query(sql, params)


def db_stats_sync():
    return _database.stats()


def db_events_sync(limit):
    return _database.events(limit)


# ----------------------------------------------------------------------------
# Access control & live settings
# ----------------------------------------------------------------------------

# False once the database could not be read. Access then falls back to
# admin-only instead of "no restrictions found" — see resolve_access().
# Стає False, коли базу не вдалось прочитати. Доступ тоді падає до «лише
# адмін», а не до «обмежень не знайдено» — див. resolve_access().
_db_healthy = True

_settings_repository = SettingsRepository(lambda: db_conn(), lambda sql, params=(): _db_query(sql, params))
_settings = {}
_access = {}  # ("chat", chat_id) -> "full"  — the whitelist, no tiers


def settings_load_sync():
    global _settings, _access
    if LITE:
        rebuild_url_pattern()
        return
    try:
        _settings, _access = _settings_repository.load()
        rebuild_url_pattern()
    except Exception:  # noqa: BLE001
        global _db_healthy
        _db_healthy = False
        logger.exception("settings_load failed — access is now admin-only")


def setting(key, default=None):
    return _settings.get(key, default)


# Knobs editable from the Mini App: key -> (env default, type, min, max)
TUNABLES = {
    "flood_retries":     (lambda: FLOOD_MAX_RETRIES, int, 0, 20),
    "chat_interval":     (lambda: CHAT_SEND_INTERVAL, float, 0.0, 10.0),
    "max_links":         (lambda: MAX_LINKS_PER_MESSAGE, int, 1, 50),
    "max_per_user":      (lambda: MAX_PER_USER, int, 1, 20),
    "job_retries":       (lambda: JOB_RETRIES, int, 0, 5),
    "job_retry_delay":   (lambda: JOB_RETRY_DELAY, float, 0.0, 60.0),
    "cobalt_retries":    (lambda: COBALT_RETRIES, int, 1, 5),
    "cobalt_retry_delay": (lambda: COBALT_RETRY_DELAY, float, 0.0, 30.0),
    "cookies_warn_days": (lambda: COOKIES_WARN_DAYS, int, 0, 60),
    # quality / scope
    "max_height":        (lambda: MAX_HEIGHT, int, 240, 4320),
    "long_max_height":   (lambda: LONG_MAX_HEIGHT, int, 360, 4320),
    "long_min_height":   (lambda: LONG_MIN_HEIGHT, int, 144, 4320),
    "playlist_max":      (lambda: PLAYLIST_MAX, int, 1, 100),
    "long_job_notify":   (lambda: LONG_JOB_NOTIFY, int, 0, 600),
    # load
    "max_concurrent":    (lambda: MAX_CONCURRENT_DOWNLOADS, int, 1, 32),
    "frag_concurrency":  (lambda: CONCURRENT_FRAGMENTS, int, 1, 16),
    # cache / upkeep
    "cache_max":         (lambda: CACHE_MAX, int, 10, 100000),
    "cache_clear_days":  (lambda: CACHE_CLEAR_INTERVAL_DAYS, int, 0, 365),
    "check_minutes":     (lambda: CHECK_INTERVAL_MINUTES, int, 0, 10080),
}


# Live on/off switches: DB value wins, otherwise the env default.
FLAGS = {
    "verify_media":  lambda: VERIFY_MEDIA,
    "verify_deep":   lambda: VERIFY_DEEP,
    "thumbnails":    lambda: THUMBNAILS,
    "ytdlp_sleep":   lambda: YTDLP_SLEEP,
    "prefer_h264":   lambda: PREFER_H264,
    "ytdlp_preflight": lambda: YTDLP_PREFLIGHT,
    "eng_cobalt":    lambda: ENABLE_COBALT,
    "eng_tikwm":     lambda: ENABLE_TIKWM,
}


def flag(key):
    raw = _settings.get(key)
    return bool(FLAGS[key]()) if raw is None else boolean_setting(raw)


def verify_media():
    return flag("verify_media")


def cobalt_on():
    return flag("eng_cobalt")


def tunable(key):
    return bounded_setting(_settings.get(key), TUNABLES[key])


def set_setting_sync(key, value):
    if not LITE:
        _settings_repository.set(key, value)


def access_add_sync(kind, ident, level, label):
    _settings_repository.add_access(kind, ident, level, label)


def access_remove_sync(kind, ident):
    _settings_repository.remove_access(kind, ident)


def access_list_sync():
    return _settings_repository.list_access()




def whitelist_on():
    """Whitelist off -> the bot works everywhere; on -> only listed chats."""
    return str(setting("whitelist", "0") or "0").lower() in ("1", "true", "yes", "on")


def chat_allowed(chat_id):
    return ("chat", str(chat_id)) in _access


def resolve_access(user_id, username, chat_id, is_group=False):
    policy = AccessPolicy(
        lite=LITE, admin_id=ADMIN_ID, database_healthy=_db_healthy,
        whitelist=whitelist_on(), allowed_groups=frozenset(ALLOWED_CHATS),
        listed_chats=frozenset(ident for kind, ident in _access if kind == "chat"),
    )
    return policy.resolve(user_id, chat_id, is_group)


# ----------------------------------------------------------------------------
# Link detection
# ----------------------------------------------------------------------------


def _build_url_pattern():
    global _URL_SERVICES
    _URL_SERVICES = frozenset(sid for sid in SERVICES if service_enabled(sid))
    if not _URL_SERVICES:
        return re.compile(r"(?!x)x")
    # Capture whole URLs first. Searching service patterns within text would
    # mistake example.org/?next=https://youtube.com/... for a YouTube link.
    return re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)


URL_PATTERN = _build_url_pattern()


def rebuild_url_pattern():
    global URL_PATTERN
    URL_PATTERN = _build_url_pattern()
_AUDIO_RE = re.compile(r"\bmp3\b|\bмп3\b|\baudio\b|\bаудіо\b|\bмузик\w*", re.IGNORECASE)


def extract_urls(text):
    if not text:
        return []
    seen = set()
    result = []
    for url in URL_PATTERN.findall(text):
        url = url.rstrip(").,!?»\"']}")
        if url not in seen:
            seen.add(url)
            platform = _platform(url)
            if platform in _URL_SERVICES:
                result.append(url)
    return result


def _wants_audio(text):
    return bool(_AUDIO_RE.search(text or ""))


@lru_cache(maxsize=1)
def _site_extractors():
    """Use the installed yt-dlp registry, not a separately maintained list.

    Class suitability checks are local regex checks: no network or download.
    Generic accepts everything; error-only extractors are not supported sites.
    """
    try:
        from yt_dlp.extractor import gen_extractor_classes
    except ImportError:
        logger.warning("yt-dlp registry unavailable; All-in links will be ignored")
        return ()
    excluded = {"Generic", "UnsupportedURL", "CommonMistakes", "UnicodeBOM", "Blob"}
    return tuple(ie for ie in gen_extractor_classes() if ie.ie_key() not in excluded)


@lru_cache(maxsize=2048)
def _supported_ytdlp_url(url):
    return any(ie.suitable(url) for ie in _site_extractors())


def _platform(url):
    try:
        parts = urlsplit(url)
        if (parts.scheme not in ("http", "https") or not parts.hostname
                or parts.username is not None or parts.password is not None):
            return None
    except ValueError:
        return None
    for sid, svc in SERVICES.items():
        if sid != "allin" and svc["_re"].match(url):
            return sid
    if "allin" in _URL_SERVICES and _supported_ytdlp_url(url):
        return "allin"
    return None


def _is_instagram_story(url):
    try:
        parts = urlsplit(url)
        return (parts.scheme in ("http", "https")
                and parts.hostname in ("instagram.com", "www.instagram.com", "m.instagram.com")
                and parts.path.startswith("/stories/"))
    except ValueError:
        return False


def instagram_session_ready():
    """Check local session presence/expiry, not whether Instagram accepts it.

    Use cookie scope rules and support Netscape #HttpOnly_ session cookies.
    A TikTok sessionid or an Instagram csrftoken alone cannot log in to Stories.
    """
    if not COOKIES_FILE:
        return False
    try:
        jar = MozillaCookieJar(COOKIES_FILE)
        jar.load(ignore_discard=True, ignore_expires=True)
        now = time.time()
        for cookie in list(jar):
            # Netscape exporters (and yt-dlp) also use 0 for session cookies.
            if cookie.expires == 0:
                cookie.expires = None
            elif cookie.is_expired(now):
                jar.clear(cookie.domain, cookie.path, cookie.name)
        request = Request("https://www.instagram.com/stories/")
        jar.add_cookie_header(request)
        header = request.get_header("Cookie", "")
        return any(part.strip().startswith("sessionid=") and part.strip()[10:]
                   for part in header.split(";"))
    except (OSError, LoadError, ValueError):
        return False


def _is_long_youtube(url):
    """Full YouTube video — heavy, allowed only in private chats.

    youtu.be counts too: it used to slip past both the access check and the
    long-video ladder (720/480/360 instead of up to 4K).
    youtu.be теж: раніше він проходив повз перевірку доступу і довгу драбину.
    """
    return _is_full_youtube(url) and "music.youtube.com" not in url.lower()


def _is_full_youtube(url):
    """A full (non-Shorts) YouTube video — watch page or youtu.be short link."""
    u = url.lower()
    return ("youtube.com/watch" in u or "youtu.be/" in u) and "/shorts/" not in u


def _expects_video(url):
    """URL that must yield a video (reel/short/watch) — an image is a failure."""
    u = url.lower()
    return any(k in u for k in ("/reel/", "/reels/", "/video/", "/videos/", "/shorts/",
                                "/watch", "/tv/", "/clip/", "fb.watch/", "youtu.be/",
                                "/live/"))


def _is_youtube_music(url):
    """YouTube Music link — always delivered as audio, allowed at basic level."""
    return "music.youtube.com" in url.lower()


def _needs_extended(url):
    """Content requiring extended access: full YouTube + extended-tier services.
    YouTube Music is exempt — it is audio, allowed for everyone (incl. groups)."""
    if _is_youtube_music(url):
        return False
    if _is_long_youtube(url):
        return True
    svc = SERVICES.get(_platform(url) or "", {})
    if svc.get("audio"):
        return False
    return svc.get("tier") == "extended"


def _is_playlist(url):
    u = url.lower()
    return "/playlist?" in u or ("list=" in u and "watch?v=" not in u and "/shorts/" not in u)


async def ytdlp_playlist_entries(url):
    return await _downloaders.ytdlp_playlist_entries(url)


async def expand_targets(urls, allow_playlist):
    return await _downloaders.expand_targets(urls, allow_playlist)


async def resolve_redirect(url):
    return await _downloaders.resolve_redirect(url)


# ----------------------------------------------------------------------------
# yt-dlp (async subprocess)
# ----------------------------------------------------------------------------

_COMMON_YTDLP = [
    "--no-playlist",
    "--no-warnings",
    "--restrict-filenames",
    "--no-progress",
    "--retries",
    "3",
    "--fragment-retries",
    "3",
    "--user-agent",
    USER_AGENT,
    "--geo-bypass",
]

# Підключаємо PO-token провайдера (обхід YouTube-захисту) до всіх викликів yt-dlp.
if POT_PROVIDER_URL:
    _COMMON_YTDLP += [
        "--extractor-args",
        "youtubepot-bgutilhttp:base_url=" + POT_PROVIDER_URL,
    ]

def common_ytdlp():
    return _downloaders.common_ytdlp()


def _merge_fmt(height):
    return _downloaders._merge_fmt(height)


def _combined_fmt(height):
    return _downloaders._combined_fmt(height)


def _with_auth(args, url=None):
    return _downloaders._with_auth(args, url)


def cobalt_quality():
    """Height Cobalt should aim for in this job (see _TARGET_H)."""
    return _TARGET_H.get() or tunable("max_height")


async def ytdlp_preflight(url):
    return await _downloaders.ytdlp_preflight(url)


async def ytdlp_pick(info, height, fmt):
    return await _downloaders.ytdlp_pick(info, height, fmt)


@asynccontextmanager
async def managed_process(args, **kwargs):
    async with process_runtime.managed_process(args, work_dir=WORK_DIR, media_gate=_media_gate, **kwargs) as proc:
        yield proc


async def capture_process(args, timeout):
    return await process_runtime.capture_process(args, timeout, process_factory=managed_process,
                                                 download_limiter=download_semaphore)


def _build_ytdlp_args(url, out_template, fmt, height=None, info=None):
    return _downloaders._build_ytdlp_args(url, out_template, fmt, height, info)


def _build_ytdlp_audio_args(url, out_template):
    return _downloaders._build_ytdlp_audio_args(url, out_template)


# Why a download failed. One message for every cause told the user nothing and
# sent them to the logs — which, for a self-hosted bot, means asking the owner.
# Order matters: the first match wins, so the specific ones come first.
# Чому завантаження впало. Одне повідомлення на всі причини не говорило
# користувачу нічого й відправляло його в логи — а для self-hosted бота це
# означає «питай власника». Порядок важливий: перемагає перший збіг, тож
# конкретні йдуть раніше.

# The reason for the last failure inside this job, so the final message can
# name it instead of shrugging.
# Причина останнього збою в межах цієї джоби — щоб фінальне повідомлення могло
# її назвати, а не розвести руками.
_FAIL_REASON = contextvars.ContextVar("fail_reason", default=None)




def note_failure(text):
    info = failure_info(text)
    key = info.message_key
    if key != "err_download" or _FAIL_REASON.get() is None:
        _FAIL_REASON.set(key)
        job = _JOB.get()
        if job is not None:
            job["failure_reason"] = key
            job["failure"] = info.model_dump(mode="json")
    return key




async def _run_ytdlp(args, work_dir, label, url):
    return await _downloaders._run_ytdlp(args, work_dir, label, url)


async def ytdlp_download(url, height, fmt=None, info=None):
    return await _downloaders.ytdlp_download(url, height, fmt, info)


# The video we just sent, kept aside so the separate MP3 can be cut out of it.
# Відео, яке щойно відправили, лишається збоку — щоб вирізати з нього MP3.
_AUDIO_SRC = contextvars.ContextVar("audio_src", default=None)


def keep_for_soundtrack(path):
    return _downloaders.keep_for_soundtrack(path)


async def ffmpeg_extract_mp3(src):
    return await _downloaders.ffmpeg_extract_mp3(src)


async def ytdlp_audio(url):
    return await _downloaders.ytdlp_audio(url)


def cleanup(path):
    return _downloaders.cleanup(path)


# ----------------------------------------------------------------------------
# ffprobe / ffmpeg (metadata, integrity check, thumbnail)
# ----------------------------------------------------------------------------


async def _ffprobe_json(path, entries):
    return await _downloaders._ffprobe_json(path, entries)


async def _count_video_frames(path):
    return await _downloaders._count_video_frames(path)


async def validate_media(path, deep=None):
    return await _downloaders.validate_media(path, deep)


async def probe_video(path):
    return await _downloaders.probe_video(path)


async def probe_tags(path):
    return await _downloaders.probe_tags(path)


async def make_thumbnail(path, tmp_dir):
    return await _downloaders.make_thumbnail(path, tmp_dir)


async def send_video_with_meta(message, path):
    return await _downloaders.send_video_with_meta(message, path)


# ----------------------------------------------------------------------------
# Cobalt / tikwm (TikTok photo carousels)
# ----------------------------------------------------------------------------


async def cobalt_request(url, api_url=None):
    return await _downloaders.cobalt_request(url, api_url)


async def download_file(url, path):
    return await _downloaders.download_file(url, path)


def _chunked(seq, n):
    return _downloaders._chunked(seq, n)


def _is_image_file(path):
    return _downloaders._is_image_file(path)


async def send_media(bot, message, items, source, strict=False, video_only=False):
    return await _downloaders.send_media(bot, message, items, source, strict,
                                         video_only=video_only)


async def ytdlp_photos(url):
    return await _downloaders.ytdlp_photos(url)






_title_cache = {}


async def fetch_title(url):
    return await _downloaders.fetch_title(url)


def want_title(message):
    return _downloaders.want_title(message)


async def resolve_track_title(url):
    return await _downloaders.resolve_track_title(url)


async def handle_cobalt(bot, message, url, api_url=None, strict=False, retries=None):
    return await _downloaders.handle_cobalt(bot, message, url, api_url, strict, retries)


async def _cobalt_once(bot, message, url, api_url=None, strict=False):
    return await _downloaders._cobalt_once(bot, message, url, api_url, strict)


async def tikwm_request(url):
    return await _downloaders.tikwm_request(url)


async def handle_tikwm(bot, message, url):
    return await _downloaders.handle_tikwm(bot, message, url)


# ----------------------------------------------------------------------------
# yt-dlp send helpers (video + audio), with integrity check + quality fallback
# ----------------------------------------------------------------------------


async def try_ytdlp_send(bot, message, dl_url, ladder, prefer_merge, allow_silent=True):
    return await _downloaders.try_ytdlp_send(bot, message, dl_url, ladder, prefer_merge, allow_silent)


async def try_ytdlp_audio(bot, message, url):
    return await _downloaders.try_ytdlp_audio(bot, message, url)


async def _video_with_cache(bot, message, cache_url, dl_url, ladder, prefer_merge, allow_silent=True):
    return await _downloaders._video_with_cache(bot, message, cache_url, dl_url, ladder, prefer_merge, allow_silent)


# ----------------------------------------------------------------------------
# Route one link
# ----------------------------------------------------------------------------


async def process_url(bot, message, url, is_private, want_audio, via="chat", trim=None,
                      quality=None, abr=None, job=None):
    if _restoring:
        await message.reply(t("queue_full"))
        return "fail", _source_label(url, _platform(url), want_audio)
    if job is None:
        uid = getattr(getattr(message, "from_user", None), "id", message.chat.id)
        active = [j for j in _progress.values()
                  if j["status"] not in {"done", "error", "cancelled", "interrupted", "toobig"}]
        if (len(active) >= RUNTIME.queue_limit or
                sum(j["user_id"] == uid for j in active) >= RUNTIME.user_queue_limit):
            await message.reply(t("queue_full"))
            return "fail", _source_label(url, _platform(url), want_audio)
        job = _new_job(message, _source_label(url, _platform(url), want_audio),
                       "audio" if want_audio else "video")
    job.update(url=url, via=via, trim=trim, quality=quality, abr=abr)
    try:
        await save_job(job)
        task = spawn(dispatch_job(bot, message, url, is_private, want_audio,
                                  via, trim, quality, abr, job))
        _job_tasks[job["id"]] = task
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        task = _job_tasks.get(job["id"])
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        raise
    finally:
        _job_tasks.pop(job["id"], None)
        if job["status"] not in {"done", "error", "cancelled", "interrupted", "toobig"}:
            job["interrupted_stage"] = job["status"]
            _finish_job(job, "cancelled" if job.get("cancel_requested") else "interrupted")
        await save_job(job)


async def _execute_job(bot, message, url, is_private, want_audio, via, trim,
                       quality, abr, job):
    plat = _platform(url)
    source = _source_label(url, plat, want_audio)
    _JOB.set(job)
    _FAIL_REASON.set(None)
    _TRIM.set(trim)
    _QUALITY.set(quality)
    _ABR.set(abr)
    fu = getattr(message, "from_user", None)
    uid = getattr(fu, "id", None) if fu else getattr(message.chat, "id", 0)
    status = "fail"
    if not await url_is_safe(url):
        _finish_job(job, "error")
        await message.reply(t("cant_link"))
        return "fail", source
    free = free_space()
    if free is not None and free < MIN_FREE_SPACE:
        logger.warning("Only %d MB left in %s — refusing to start",
                       free // 1024 // 1024, WORK_DIR)
        _finish_job(job, "error")
        await message.reply(t("no_space"))
        return "fail", source
    try:
        async with _user_gate(uid):
            if not reserve_job_disk(job):
                await message.reply(t("no_space"))
                return "fail", source
            job_retries = tunable("job_retries")
            for attempt in range(job_retries + 1):
                try:
                    # A job holds a slot of the per-user gate for its whole
                    # life. Every yt-dlp call has its own timeout, but a job
                    # runs a whole ladder of them across several engines, so a
                    # link that fails slowly could occupy the slot for the sum
                    # of all of them — half an hour on a short clip.
                    # Джоба тримає місце у воротаря на весь свій час. У кожного
                    # виклику yt-dlp є власний таймаут, але джоба проганяє цілу
                    # драбину таких викликів по кількох рушіях, тож посилання,
                    # яке падає повільно, займало б слот на суму всіх — пів
                    # години на короткому кліпі.
                    status, source = await asyncio.wait_for(
                        _do_process(bot, message, url, is_private,
                                    want_audio, plat, source),
                        timeout=job_deadline(url),
                    )
                    job["source"] = source
                    break
                except asyncio.TimeoutError:
                    if job["status"] == "sending":
                        job["delivery_uncertain"] = True
                    logger.warning("Job deadline of %ds reached: %s",
                                   job_deadline(url), url)
                    status = "error"
                    await message.reply(t("err_timeout"))
                    break
                except TelegramRetryAfter:
                    raise            # already handled by the middleware
                except Exception:  # noqa: BLE001
                    if job["status"] == "sending":
                        job.setdefault("delivery_uncertain", True)
                        raise  # Do not redownload/resend an upload with an unknown outcome.
                    if attempt < job_retries:
                        logger.warning("Transient error on %s, retry %d/%d in %.0fs",
                                       url, attempt + 1, job_retries,
                                       tunable("job_retry_delay"))
                        await asyncio.sleep(tunable("job_retry_delay"))
                        continue
                    raise
    except asyncio.CancelledError:
        if job["status"] == "sending":
            job["delivery_uncertain"] = True
        job["interrupted_stage"] = job["status"]
        status = "cancelled" if job.get("cancel_requested") else "interrupted"
        return status, source
    except Exception:  # noqa: BLE001
        logger.exception("Error processing %s", url)
        status = "error"
        try:
            await message.reply(t("proc_error"))
        except Exception:  # noqa: BLE001
            pass
    finally:
        _disk_reservations.pop(job["id"], None)
        job["failure_reason"] = _FAIL_REASON.get() or job.get("failure_reason")
        _finish_job(job, status)
        took = time.time() - job["ts"]
        _notify_after = tunable("long_job_notify")
        if (status in ("sent", "sent_silent") and _notify_after > 0
                and took >= _notify_after):
            try:
                await message.reply(t("done_long", s=int(took)))
            except Exception:  # noqa: BLE001
                pass
        await record_event(message, url, plat, source, status, via)
    return status, source


def engine_registry():
    async def secondary(bot, message, url, strict=False):
        return await handle_cobalt(bot, message, url, COBALT_FALLBACK_URL, strict=strict)
    return EngineRegistry([
        YtdlpEngine(_video_with_cache, try_ytdlp_audio, try_ytdlp_send),
        CobaltEngine(handle_cobalt, cobalt_on),
        TikwmEngine(handle_tikwm),
        CobaltEngine(secondary, lambda: bool(COBALT_FALLBACK_URL), name="cobalt_secondary"),
    ])


async def _do_process(bot, message, url, is_private, want_audio, plat, source):
    registry = engine_registry()
    if (_JOB.get() or {}).get("retained_from"):
        return await send_retained(message, _JOB.get()["retained_from"]), source
    story = _is_instagram_story(url)
    if story and not await asyncio.to_thread(instagram_session_ready):
        _FAIL_REASON.set("err_private")
        await message.reply(t("story_session"))
        return "fail", source
    if SERVICES.get(plat, {}).get("audio"):
        want_audio = True
    if SERVICES.get(plat, {}).get("resolve"):
        query = await resolve_track_title(url)
        if not query:
            await message.reply(t("cant_link"))
            return "fail", source
        url = "ytsearch1:" + query          # download the match from YouTube
        want_audio = True
    # --- Audio (MP3) mode ---
    if want_audio:
        async with ChatActionSender(
            bot=bot, chat_id=message.chat.id, action=ChatAction.UPLOAD_DOCUMENT
        ):
            c = cache_get(url, True)
            if c:
                try:
                    await job_stage("sending")
                    await message.reply_audio(c["file_id"], disable_notification=True)
                    return "sent", source
                except TelegramBadRequest:
                    cache_del(url, True)
                    await job_stage("queued")
            result = await registry.run("ytdlp", EngineRequest(bot, message, url, audio=True))
            status, sent = result.status, result.sent_message
            if status == "sent" and sent and sent.audio:
                cache_set(url, True, "audio", sent.audio.file_id)
            elif status == "fail":
                await message.reply(t("story_access") if story and _FAIL_REASON.get() == "err_private"
                                    else t("cant_audio"))
            return status, source

    # --- Video mode ---
    async with ChatActionSender(
        bot=bot, chat_id=message.chat.id, action=ChatAction.UPLOAD_VIDEO
    ):
        svc = SERVICES.get(plat, {})
        if not story and want_title(message) and _TITLE.get() is None:
            _TITLE.set(await fetch_title(url))
        long_video = _needs_extended(url)
        ladder = long_ladder() if long_video else quality_ladder()
        want_h = _QUALITY.get()
        if want_h:
            # Requested cap first, then every lower rung as fallback.
            ladder = manual_ladder(want_h)
        _TARGET_H.set(ladder[0])
        prefer_merge = bool(svc.get("merge"))
        dl_url = url.split("?", 1)[0] if svc.get("strip") else url

        # TikTok photo carousels: tikwm -> Cobalt -> yt-dlp (/photo/ -> /video/).
        if svc.get("carousel"):
            canon = url
            if "vt.tiktok" in url.lower() or "vm.tiktok" in url.lower():
                canon = await resolve_redirect(url)
            canon = canon.split("?", 1)[0]
            if "/photo/" in canon.lower():
                source = "tiktok_carousel"
                if flag("eng_tikwm"):
                    logger.info("TikTok carousel -> tikwm: %s", canon)
                    if (await registry.run("tikwm", EngineRequest(bot, message, canon, strict=False))).delivered:
                        return "sent", source
                    logger.info("tikwm failed -> fallback Cobalt")
                if (await registry.run("cobalt", EngineRequest(bot, message, canon, strict=False))).delivered:
                    return "sent", source
                result = await registry.run("ytdlp", EngineRequest(
                    bot, message, canon.replace("/photo/", "/video/"), False,
                    tuple(ladder), prefer_merge, use_cache=False))
                st = result.status
                if st in ("sent", "sent_silent", "toobig"):
                    return st, source
                await message.reply(t("cant_carousel"))
                return "fail", source
            dl_url = canon

        async def _maybe_soundtrack():
            """Optionally send the audio of a short video as a separate MP3."""
            if not audio_too_enabled() or svc.get("audio") or long_video:
                # Nobody will cut a soundtrack out of it — do not leave it lying around.
                # Ніхто не різатиме з нього доріжку — не лишаємо файл валятися.
                cleanup(_AUDIO_SRC.get())
                _AUDIO_SRC.set(None)
                return
            try:
                audio_result = await registry.run("ytdlp", EngineRequest(bot, message, dl_url, audio=True))
                if audio_result.delivered:
                    logger.info("Soundtrack sent separately: %s", dl_url)
            except Exception:  # noqa: BLE001
                logger.info("soundtrack extraction failed: %s", dl_url)

        async def _tell_silent():
            """A video without sound is not a full success — say so.
            Відео без звуку — не повний успіх, про це треба сказати."""
            job = _JOB.get()
            if job is not None:
                job["silent"] = True
            try:
                await message.reply(t("silent_note"), disable_notification=True)
            except Exception:  # noqa: BLE001
                pass

        if story:
            # Cobalt rejects /stories/ outright. Keep story access failures out
            # of the shared Instagram circuit breaker: Reels may still work.
            result = await registry.run("ytdlp", EngineRequest(
                bot, message, dl_url, False, tuple(ladder), prefer_merge))
            st = result.status
            if st == "sent_silent":
                await _tell_silent()
            if st in ("sent", "sent_silent"):
                await _maybe_soundtrack()
            elif st == "fail":
                await message.reply(t("story_access") if _FAIL_REASON.get() == "err_private"
                                    else t(_FAIL_REASON.get() or "cant_video"))
            return st, source

        # Pass 1 - strict: every engine must return a complete video (with audio,
        # not an image). Pass 2 — lenient: accept a silent best-effort file.
        engines = engine_order(plat, svc)
        _SOFT_REJECT.set(False)
        for strict in (True, False):
            if not strict and not _SOFT_REJECT.get():
                # Every engine failed outright — a lenient retry would just
                # repeat the same requests and waste ~20 seconds.
                logger.info("All engines failed hard, skipping lenient pass: %s", dl_url)
                break
            for eng in engines:
                if not engine_available(plat, eng):
                    logger.info("Skipping %s for %s — paused after repeated failures",
                                eng, plat)
                    continue
                _FAIL_REASON.set(None)
                job = _JOB.get()
                if job is not None:
                    job["engine"] = eng
                    if eng == "ytdlp":
                        job["engine_version"] = installed_version("yt-dlp")
                    else:
                        job.pop("engine_version", None)
                result = await registry.run(eng, EngineRequest(
                    bot, message, dl_url, strict, tuple(ladder), prefer_merge))
                if result.terminal:
                    engine_result(plat, eng, True)
                    if result.status == "sent_silent":
                        await _tell_silent()
                    if result.delivered:
                        await _maybe_soundtrack()
                    return result.status, source
                if (result.status != "unavailable" and _FAIL_REASON.get() not in
                        {"err_private", "err_age", "err_geo", "err_gone", "no_space"}):
                    engine_result(plat, eng, False)
        reason = _FAIL_REASON.get() or (_JOB.get() or {}).get("failure_reason")
        # Not err_ig_blocked: the post may be photos, and the photo lookup below
        # retries without the refused session.
        # Не err_ig_blocked: у пості можуть бути фото, а пошук фото нижче
        # повторює запит без відхиленої сесії.
        if reason in {"err_private", "err_age", "err_geo", "err_gone", "no_space", "err_rate",
                      "err_botcheck"}:
            await message.reply(t(reason))
            return "fail", source
        if (await registry.run("cobalt_secondary", EngineRequest(bot, message, dl_url, strict=False))).delivered:
            logger.info("Sent via secondary Cobalt: %s", dl_url)
            return "sent", source
        # Last resort: the post may simply have no video in it. Photo posts and
        # photo carousels fail every engine above with "No video formats found",
        # which reads like a breakage while the post is fine — it is pictures.
        # Остання спроба: у пості може просто не бути відео. Фото-пости й фото-
        # каруселі валять усі рушії вище з "No video formats found", і це схоже
        # на поломку, хоча пост цілий — там картинки.
        # Never for a reel/short/video link: when every engine failed there, the
        # only "photo" left is the cover frame, and sending it looks like success.
        # Ніколи для рілса/шортса/відео: коли там упали всі рушії, єдине «фото»,
        # що лишилось, — обкладинка, а її відправка виглядає як успіх.
        photos = [] if _expects_video(dl_url) else await ytdlp_photos(dl_url)
        if photos:
            logger.info("No video, sending %d photo(s): %s", len(photos), dl_url)
            if await send_media(bot, message, [("photo", p) for p in photos],
                                "%s_photos" % plat):
                return "sent", "%s_photos" % plat
        # Say what actually went wrong, if any engine told us.
        # Сказати, що саме сталося, якщо хоч один рушій це повідомив.
        await message.reply(t(_FAIL_REASON.get() or "cant_video"))
        return "fail", source


# ----------------------------------------------------------------------------
# Update check + admin notification
# ----------------------------------------------------------------------------


def installed_version(package):
    try:
        return pkg_version(package)
    except PackageNotFoundError:
        return "?"


async def latest_pypi_version(session, package):
    url = "https://pypi.org/pypi/{}/json".format(package)
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=15)) as resp:
            if resp.status != 200:
                return None
            data = await resp.json()
            return data.get("info", {}).get("version")
    except Exception:  # noqa: BLE001
        logger.warning("Failed to check %s on PyPI", package)
        return None


def _version_tuple(v):
    return tuple(int(c) if c.isdigit() else 0 for c in re.split(r"[.\-]", v))


def _num_version(s):
    m = re.search(r"\d+(?:\.\d+)*", s or "")
    return m.group(0) if m else ""


async def cobalt_installed_version(session):
    try:
        async with session.get(
            COBALT_API_URL.rstrip("/") + "/", timeout=aiohttp.ClientTimeout(total=15)
        ) as resp:
            if resp.status != 200:
                return None
            data = await resp.json()
            return data.get("cobalt", {}).get("version")
    except Exception:  # noqa: BLE001
        logger.warning("Failed to read Cobalt version")
        return None


def _gh_headers():
    h = {"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT}
    if GITHUB_TOKEN:
        h["Authorization"] = "Bearer " + GITHUB_TOKEN   # avoids anonymous rate limits
    return h


async def cobalt_latest_version(session):
    """Latest Cobalt version, taken from tags.

    Cobalt does not publish GitHub releases — /releases/latest answers 404 —
    so we read the tags directly (they are named web-x.y.z / api-x.y.z).
    One request instead of two, and no 404 noise in the log.
    """
    try:
        async with session.get(
            "https://api.github.com/repos/imputnet/cobalt/tags?per_page=30",
            headers=_gh_headers(), timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            if resp.status != 200:
                return None
            tags = await resp.json()
    except Exception:  # noqa: BLE001
        return None
    best = None
    for t in tags or []:
        name = (t or {}).get("name") or ""
        num = _num_version(name)
        if not num:
            continue
        if best is None or _version_tuple(num) > _version_tuple(_num_version(best)):
            best = name
    return best


async def notify_admin(bot, text):
    if not ADMIN_ID:
        return
    try:
        await bot.send_message(ADMIN_ID, text, disable_notification=True)
    except Exception:  # noqa: BLE001
        logger.warning("Failed to message admin %s", ADMIN_ID)


async def github_latest_commit(session):
    """Latest commit on the watched branch: (sha, short message, author date)."""
    if not GITHUB_REPO:
        return None
    url = "https://api.github.com/repos/{}/commits/{}".format(GITHUB_REPO, GITHUB_BRANCH)
    headers = _gh_headers()
    try:
        async with session.get(
            url, headers=headers, timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            if resp.status in (401, 403):
                logger.warning("GitHub: token rejected (HTTP %s) for %s",
                               resp.status, GITHUB_REPO)
                return None
            if resp.status == 404:
                logger.warning("GitHub: repo %s not found — a private one needs "
                               "GITHUB_TOKEN with read access", GITHUB_REPO)
                return None
            if resp.status != 200:
                logger.info("GitHub check HTTP %s for %s", resp.status, GITHUB_REPO)
                return None
            data = await resp.json()
    except Exception:  # noqa: BLE001
        logger.warning("GitHub check failed for %s", GITHUB_REPO)
        return None
    sha = (data or {}).get("sha")
    if not sha:
        return None
    commit = (data.get("commit") or {})
    msg = (commit.get("message") or "").splitlines()[0][:120]
    when = ((commit.get("author") or {}).get("date") or "")[:10]
    return sha, msg, when


def github_change_note(running, sha, msg):
    """What changed + a link to the diff, so the notice is worth acting on."""
    parts = []
    if msg:
        parts.append("\n\u2022 {}".format(msg))
    if running and sha:
        parts.append("\nhttps://github.com/{}/compare/{}...{}".format(
            GITHUB_REPO, running[:7], sha[:7]))
    return "".join(parts)


async def check_github_update(bot, session, baseline=False):
    """Notify the admin once per new commit that a redeploy is pending."""
    info = await github_latest_commit(session)
    if not info:
        return None
    sha, msg, when = info

    if baseline:
        # Startup: whatever is on the branch right now is what we just deployed.
        await asyncio.to_thread(set_setting_sync, "gh_running_sha", sha)
        await asyncio.to_thread(set_setting_sync, "gh_notified_sha", sha)
        await asyncio.to_thread(settings_load_sync)
        logger.info("Running commit: %s", sha[:7])
        return None

    running = setting("gh_running_sha")
    if running is None:
        # No baseline yet (e.g. GitHub was unreachable at startup) — set it now.
        await asyncio.to_thread(set_setting_sync, "gh_running_sha", sha)
        await asyncio.to_thread(set_setting_sync, "gh_notified_sha", sha)
        await asyncio.to_thread(settings_load_sync)
        return None

    if sha == running:
        return None            # up to date -> stay silent, no line in the report

    if setting("gh_notified_sha") != sha:
        await asyncio.to_thread(set_setting_sync, "gh_notified_sha", sha)
        await asyncio.to_thread(settings_load_sync)
        await notify_admin(bot, t("new_version", what=github_change_note(running, sha, msg)))
    return t("rep_version", sha=sha[:7], msg=msg or "")


async def check_updates(bot):
    lines = []
    async with aiohttp.ClientSession() as session:
        for pkg in WATCHED_PACKAGES:
            cur = installed_version(pkg)
            latest = await latest_pypi_version(session, pkg)
            if latest and cur != "?" and _version_tuple(latest) > _version_tuple(cur):
                lines.append(t("rep_lib", name=pkg, cur=cur, latest=latest))
                if _notified.get(pkg) != latest:
                    _notified[pkg] = latest
                    await notify_admin(
                        bot,
                        t("new_lib", name=pkg, cur=cur, latest=latest),
                    )
            else:
                # Up to date (or unknown) — no point showing "latest", it is the same.
                mark = "\U0001f7e2" if latest else "⚪️"
                lines.append("{} {}: {}".format(mark, pkg, cur))

        if cobalt_on():
            cur = await cobalt_installed_version(session)
            latest = await cobalt_latest_version(session)
            cur_n, latest_n = _num_version(cur), _num_version(latest)
            if cur_n and latest_n and _version_tuple(latest_n) > _version_tuple(cur_n):
                lines.append(t("rep_lib", name="cobalt", cur=cur, latest=latest))
                if _notified.get("cobalt") != latest:
                    _notified["cobalt"] = latest
                    await notify_admin(
                        bot,
                        t("new_lib", name="cobalt", cur=cur, latest=latest),
                    )
            else:
                mark = "\U0001f7e2" if (cur and latest) else "⚪️"
                lines.append("{} cobalt: {}".format(mark, cur or "?"))

        line = await check_cookies_expiry(bot)
        if line:
            lines.append(line)

        if GITHUB_REPO:
            gh_line = await check_github_update(bot, session)
            if gh_line:
                lines.append(gh_line)

    return "\n".join(lines)




_cookie_health = {}
_cookie_health_lock = asyncio.Lock()




async def check_cookie_authentication():
    """Explicit admin check; fixed origin, no redirects, no credentials in logs."""
    async with _cookie_health_lock:
        if not cookies_ready():
            return {"authentication": "absent"}
        text = Path(COOKIES_FILE).read_text(encoding="utf-8")
        fingerprint = cookie_fingerprint(text)
        previous = _cookie_health.get(fingerprint)
        if previous and time.time() - previous["checked_at"] < 900:
            return previous
        jar = MozillaCookieJar()
        try:
            jar._really_load(io.StringIO(text), "cookies", True, True)
        except (LoadError, ValueError):
            return {"authentication": "invalid_file"}
        cookies = {c.name: c.value for c in jar
                   if (c.domain.lstrip(".") == "instagram.com" or
                       c.domain.lstrip(".") == "www.instagram.com")
                   and (not c.expires or c.expires > time.time())}
        state = "unsupported"
        if cookies.get("sessionid"):
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
                    async with session.get("https://www.instagram.com/graphql/query/",
                            params={"query_hash": "d6f4427fbe92d846298cf93df0b937d3", "variables": "{}"},
                            headers={"User-Agent": USER_AGENT}, cookies=cookies,
                            allow_redirects=False) as response:
                        raw = await response.content.read(65537)
                        try:
                            data = json.loads(raw) if len(raw) <= 65536 else None
                        except (ValueError, UnicodeError):
                            data = None
                        state = classify_instagram_session(response.status, data)
            except Exception:
                state = "unknown"
        result = {"service": "instagram", "authentication": state, "checked_at": int(time.time())}
        _cookie_health.clear()
        _cookie_health[fingerprint] = result
        return result


def cookies_status():
    """Summary for the panel: present / days left / which keys / state."""
    if not cookies_ready():
        return {"present": False}
    try:
        text = Path(COOKIES_FILE).read_text(encoding="utf-8")
        ok, info = parse_cookies_txt(text)
    except Exception:  # noqa: BLE001
        return {"present": False}
    if not ok:
        return {"present": False}
    try:
        row = db_conn().execute(
            "SELECT uploaded_at FROM cookie_metadata WHERE fingerprint=?",
            (cookie_fingerprint(text),)).fetchone() if not LITE else None
        updated = row[0] if row else None
    except Exception:  # noqa: BLE001
        updated = None
    info = cookie_lifetime(info, updated)
    days = info.get("days")
    warn = tunable("cookies_warn_days")
    if days is None:
        state = "ok"
    elif days <= 0:
        state = "expired"
    elif warn and days <= warn:
        state = "soon"
    else:
        state = "ok"
    return {
        "present": True,
        "days": days,
        "state": state,
        "count": info.get("count"),
        "sites": info.get("domains", []),
        "keys": info.get("auth", []),
        "updated": updated,
        "uploaded_at": updated,
        "checked_at": None,
        "authentication": "unverified",
        "expiry_is_estimate": True,
        "expires": info.get("expires"),
        "file_expires": info.get("file_expires"),
        "expiry_basis": info.get("expiry_basis"),
        "expires_key": info.get("expires_key"),
        "services": info.get("services", {}),
        "health_check": _cookie_health.get(cookie_fingerprint(text)),
    }


def cookie_days_display():
    days = cookies_status().get("days")
    return days if days is not None else "?"


async def check_cookies_expiry(bot):
    """Warn once before the session dies, and once after it already has."""
    warn_days = tunable("cookies_warn_days")
    if warn_days <= 0:
        return None
    path = Path(COOKIES_FILE)
    if not cookies_ready():
        if setting("ck_state") not in (None, "absent"):
            await asyncio.to_thread(set_setting_sync, "ck_state", "absent")
            await asyncio.to_thread(settings_load_sync)
        return None
    try:
        ok, info = parse_cookies_txt(path.read_text(encoding="utf-8", errors="ignore"))
    except Exception:  # noqa: BLE001
        return None
    if not ok:
        return None
    days = cookies_status().get("days")
    if days is None:
        return t("rep_ck_forever")

    if days <= 0:
        state, mark = "expired", "\U0001f534"
        line = t("rep_ck_expired")
    elif days <= warn_days:
        state, mark = "soon", "\U0001f7e1"
        line = t("rep_ck_soon", days=days)
    else:
        state, mark = "ok", "\U0001f7e2"
        line = t("rep_ck_ok", days=days)

    # Notify only when the state changes, so it is never spammy.
    if state != setting("ck_state") and state in ("soon", "expired"):
        await notify_admin(
            bot,
            t("ck_expired") if state == "expired" else t("ck_expiring", days=days),
        )
    if state != setting("ck_state"):
        await asyncio.to_thread(set_setting_sync, "ck_state", state)
        await asyncio.to_thread(settings_load_sync)
    return line


async def github_baseline(bot):
    """Record the commit we are running right after start."""
    if not GITHUB_REPO:
        return
    try:
        async with aiohttp.ClientSession() as session:
            await check_github_update(bot, session, baseline=True)
    except Exception:  # noqa: BLE001
        logger.exception("GitHub baseline failed")


async def update_checker_loop(bot):
    if not ADMIN_ID:
        return
    await asyncio.sleep(10)
    while True:
        minutes = tunable("check_minutes")
        if minutes <= 0:
            await asyncio.sleep(600)       # checks disabled — poll the setting
            continue
        try:
            await check_updates(bot)
        except Exception:  # noqa: BLE001
            logger.exception("Update check error")
        await asyncio.sleep(minutes * 60)


# ----------------------------------------------------------------------------
# Web server: /health + (optional) Mini App
# ----------------------------------------------------------------------------


def verify_webapp_init_data(init_data, bot_token):
    return verify_init_data(init_data, bot_token, WEBAPP_AUTH_TTL)






async def start_web_server(bot):
    return await _http_routes.start_web_server(bot)


# ----------------------------------------------------------------------------
# aiogram handlers
# ----------------------------------------------------------------------------

dp = Dispatcher()


def _is_admin(message):
    return bool(ADMIN_ID) and message.from_user and message.from_user.id == ADMIN_ID


async def cmd_version(message, bot):
    return await _telegram_handlers.cmd_version(message, bot)



# TikTok hands out short-lived technical cookies next to the login ones. They
# are bound to the browser and the IP that created them and die within minutes,
# so by the time a file reaches the server they are already stale — and a stale
# one makes TikTok answer 403 Forbidden to everything, no matter how valid the
# sessionid sitting next to it is. Worse, they stop yt-dlp from solving the JS
# challenge on its own, which is what makes TikTok work without cookies at all.
# TikTok видає короткоживучі технічні cookies поряд із логін-ключами. Вони
# прив'язані до браузера та IP, де створені, і живуть хвилини — тож на сервер
# приїжджають уже протухлими, а протухлий такий ключ змушує TikTok відповідати
# 403 Forbidden на будь-який запит, хоч би який валідний sessionid лежав поруч.
# Гірше: вони не дають yt-dlp самому розв'язати JS-виклик, а саме на цьому
# тримається завантаження з TikTok узагалі без cookies.






# Cobalt keeps cookies in its own shape: service name -> a list of cookie
# strings. Ours live in the Netscape format yt-dlp wants, so the same session
# has to be written out twice.
# Cobalt тримає cookies у власному вигляді: назва сервісу -> список рядків із
# cookie. Наші лежать у форматі Netscape, потрібному yt-dlp, тож одну й ту саму
# сесію доводиться записувати двічі.




def write_cobalt_cookies(text):
    """Hand the same session to Cobalt. Returns how many services were written.

    Cobalt is the fallback for exactly the sites that need a login, so without
    this it lost access at the moment it was supposed to help: yt-dlp fails on
    a private post, the bot falls back to Cobalt, and Cobalt is logged out.
    Cobalt — це запасний варіант саме для тих сайтів, де потрібен логін, тож без
    цього він втрачав доступ рівно тоді, коли мав виручити: yt-dlp падає на
    закритому пості, бот переходить на Cobalt, а Cobalt незалогінений.
    """
    if not COBALT_COOKIES_PATH:
        return 0
    try:
        jar = cobalt_cookies_from(text)
        path = Path(COBALT_COOKIES_PATH)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(jar, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except Exception:  # noqa: BLE001
            pass
        os.replace(tmp, path)
        logger.info("Cobalt cookies written for: %s", ", ".join(sorted(jar)) or "nothing")
        return len(jar)
    except Exception:  # noqa: BLE001
        logger.exception("could not write cookies for Cobalt")
        return 0




def sync_cobalt_cookies():
    """Give Cobalt the session of a cookies file that did not come via the bot.

    write_cobalt_cookies() ran only after an upload through Telegram, so a
    cookies.txt mounted from the host (a documented setup) left Cobalt logged
    out while yt-dlp had the session. TikTok's short-lived cookies are dropped
    from such a file here too.
    write_cobalt_cookies() викликався лише після завантаження через Telegram,
    тож змонтований з хоста cookies.txt лишав Cobalt розлогіненим.
    """
    if not COBALT_COOKIES_PATH or not cookies_ready():
        return 0
    try:
        text = Path(COOKIES_FILE).read_text(encoding="utf-8-sig")
    except OSError:
        return 0
    return write_cobalt_cookies(strip_volatile_cookies(text)[0])


def store_cookies(text):
    """Write the cookies file with tight permissions. Returns the path."""
    text, _ = strip_volatile_cookies(text)
    ok, info = parse_cookies_txt(text)
    if not ok:
        raise ValueError("Invalid cookies file: " + info.get("reason", "invalid"))
    # Rebuilt from the lines that parse: Python's cookie reader (and the
    # check below) rejects a whole file over one odd line or a BOM.
    # Зібраний з рядків, що парсяться: читач cookies у Python (і перевірка
    # нижче) відкидає весь файл через один дивний рядок чи BOM.
    text = normalize_cookies_txt(text)
    # Validate using the actual Netscape reader before replacing a working file.
    path = Path(COOKIES_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".cookies-", dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as output:
            output.write(text)
        jar = MozillaCookieJar(str(tmp))
        jar.load(ignore_discard=True, ignore_expires=True)
        if not LITE:
            con = db_conn()
            db_migrate(con)
            con.execute("INSERT OR IGNORE INTO cookie_metadata VALUES(?,?)",
                        (cookie_fingerprint(text), int(time.time())))
            con.commit()
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    write_cobalt_cookies(text)      # the fallback needs the same session
    return path


async def cmd_id(message):
    return await _telegram_handlers.cmd_id(message)


TGAPI_ROOTS = ("/var/lib/telegram-bot-api", "/tgapi")


def _find_local_file(file_path):
    """Locate a file the local Bot API saved. Its file_path may be absolute or
    relative (e.g. "documents/file_5.txt"), so try every sensible shape and,
    as a last resort, search the mounted volume by name."""
    fp = (file_path or "").strip()
    if not fp:
        return None
    rel = fp.lstrip("/")
    tried = []
    if fp.startswith("/"):
        tried.append(Path(fp))
    for base in TGAPI_ROOTS:
        b = Path(base)
        tried.append(b / rel)
        if BOT_TOKEN:
            tried.append(b / BOT_TOKEN / rel)
    for p in tried:
        try:
            if p.is_file():
                return p
        except OSError:
            continue
    # fall back to a name search across the volume (files live under <token>/…)
    name = Path(fp).name
    for base in TGAPI_ROOTS:
        b = Path(base)
        if not b.is_dir():
            continue
        try:
            for p in b.rglob(name):
                if p.is_file():
                    return p
        except OSError:
            continue
    return None


class TelegramFileFetchError(RuntimeError):
    """Safe, actionable error that contains no URL, token or file contents."""


def telegram_file_error(exc):
    if isinstance(exc, TelegramFileFetchError):
        return str(exc)
    # aiohttp exception strings contain /file/bot<TOKEN>/ URLs. Do not print
    # them, even truncated, in chat replies or exception tracebacks.
    status = getattr(exc, "status", None)
    return f"Telegram HTTP {status}" if isinstance(status, int) else type(exc).__name__


async def fetch_telegram_file(bot, file_obj):
    """Return the bytes of a Telegram file.

    With the local Bot API the file lives on the shared volume — HTTP download
    does not work there, so read it straight from disk.
    """
    if TELEGRAM_API_URL:
        info = await bot.get_file(file_obj.file_id)
        fp = getattr(info, "file_path", None) or ""
        p = await asyncio.to_thread(_find_local_file, fp)
        if p is not None:
            try:
                return await asyncio.to_thread(p.read_bytes)
            except OSError:
                raise TelegramFileFetchError(t("tg_file_mount")) from None
        # The stock local API does not serve /file/bot<TOKEN>/ URLs.
        # Retrying via bot.download only adds a 404 and leaks the token.
        key = "tg_file_mount" if Path(fp).is_absolute() or not fp else "tg_file_mode"
        raise TelegramFileFetchError(t(key))

    buf = io.BytesIO()
    await bot.download(file_obj, destination=buf)
    return buf.getvalue()


async def send_backup(bot, chat_id):
    """Online copy of the SQLite file, delivered to the admin in private.

    Returns (ok, kb). Used by the /backup command and by the panel button —
    the file always goes through Telegram, never over the Mini App tunnel.
    """
    if not Path(STATS_DB).exists():
        return False, 0
    tmp = Path(tempfile.gettempdir()) / ("sdp-backup-%s.db" % time.strftime("%Y%m%d-%H%M"))
    try:
        # Proper online backup — safe even while the bot is writing.
        def _dump():
            con = sqlite3.connect(STATS_DB, timeout=15)
            dst = sqlite3.connect(str(tmp))
            with dst:
                con.backup(dst)
            dst.close()
            con.close()
        await asyncio.to_thread(_dump)
        kb = max(1, tmp.stat().st_size // 1024)
        await bot.send_document(
            chat_id, FSInputFile(tmp, filename=tmp.name),
            caption=t("bk_ok", kb=kb), disable_notification=True)
        logger.info("Backup sent to admin (%d KB)", kb)
        return True, kb
    except Exception:  # noqa: BLE001
        logger.exception("backup failed")
        return False, 0
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass


def restore_backup(raw):
    return _database.restore(raw, db_migrate, settings_load_sync)


async def cmd_backup(message, bot):
    return await _telegram_handlers.cmd_backup(message, bot)


async def cmd_cookies(message):
    return await _telegram_handlers.cmd_cookies(message)


async def on_cookies_text(message):
    return await _telegram_handlers.on_cookies_text(message)


async def bot_delete_safe(message):
    return await _telegram_handlers.bot_delete_safe(message)


async def handle_restore(message, bot, doc):
    return await _telegram_handlers.handle_restore(message, bot, doc)


async def on_cookies_document(message, bot):
    return await _telegram_handlers.on_cookies_document(message, bot)


async def cmd_start(message):
    return await _telegram_handlers.cmd_start(message)


async def handle_message(message, bot):
    return await _telegram_handlers.handle_message(message, bot)


async def probe_http(url, timeout=5):
    """Is this service answering at all? Returns True/False."""
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=timeout)) as r:
                return r.status < 500
    except Exception:  # noqa: BLE001
        return False


async def readiness():
    """Dependencies a download needs. None = not configured / not applicable."""
    free = free_space()
    checks = {
        "db": bool(_db_healthy) if not LITE else None,
        "disk": None if free is None else free >= MIN_FREE_SPACE,
        "ffmpeg": shutil.which("ffmpeg") is not None,
        "cobalt": None,
        "po_provider": None,
    }
    probes = []
    if cobalt_on() and COBALT_API_URL:
        probes.append(("cobalt", COBALT_API_URL))
    if POT_PROVIDER_URL:
        probes.append(("po_provider", POT_PROVIDER_URL.rstrip("/") + "/ping"))
    results = await asyncio.gather(*(probe_http(u, timeout=3) for _, u in probes))
    for (name, _), ok in zip(probes, results):
        checks[name] = ok
    return checks


async def self_check(bot, me):
    """Say out loud what is wired up and what silently is not.

    The one that matters most is group privacy. With it on — which is the
    default for a new bot — Telegram delivers only commands and replies, so the
    bot sits in the group seeing nothing, logs nothing, and looks broken in a
    way no error message explains. getMe knows the answer, so there is no
    reason to make anyone guess.
    Найважливіше тут — режим приватності в групах. Коли він увімкнений (а для
    нового бота це типово), Telegram віддає лише команди й відповіді: бот сидить
    у групі, нічого не бачить, нічого не пише в лог і виглядає зламаним так, що
    жодне повідомлення про помилку цього не пояснює. getMe знає відповідь, тож
    змушувати когось гадати немає причин.
    """
    lines = []

    if TELEGRAM_API_URL:
        readable = False
        for root in TGAPI_ROOTS:
            path = Path(root)
            if not path.is_dir():
                continue
            try:
                readable = os.access(path, os.R_OK | os.X_OK) and all(
                    os.access(entry, os.R_OK | (os.X_OK if entry.is_dir() else 0))
                    for entry in path.iterdir())
            except OSError:
                readable = False
            if readable:
                break
        lines.append("Telegram shared storage: " + ("readable" if readable else "CHECK MOUNT/UID"))
        if not readable:
            logger.warning("Local Telegram storage is not readable; check shared volume and matching UID, not chmod 777")

    if not getattr(me, "can_read_all_group_messages", False):
        logger.warning(
            "Group privacy is ON: in groups this bot only sees commands and "
            "replies to itself, so plain links will be ignored. Turn it off in "
            "@BotFather: /setprivacy -> pick the bot -> Disable, then remove the "
            "bot from the group and add it back.")
        lines.append("group privacy: ON (links in groups will be ignored)")
    else:
        lines.append("group privacy: off (sees all messages)")

    ff = shutil.which("ffmpeg") and shutil.which("ffprobe")
    if not ff:
        logger.error("ffmpeg/ffprobe not found — merging, thumbnails and mp3 will fail")
    lines.append("ffmpeg: %s" % ("ok" if ff else "MISSING"))

    if cobalt_on():
        ok = await probe_http(COBALT_API_URL.rstrip("/") + "/")
        if not ok:
            logger.warning("Cobalt at %s is not answering — the fallback engine is down",
                           COBALT_API_URL)
        lines.append("cobalt: %s" % ("ok" if ok else "unreachable"))

    if ENABLE_YOUTUBE and POT_PROVIDER_URL:
        ok = await probe_http(POT_PROVIDER_URL.rstrip("/") + "/ping")
        if not ok:
            logger.info("PO token provider at %s is not answering — YouTube may "
                        "start asking to confirm you are not a bot", POT_PROVIDER_URL)
        lines.append("po-token provider: %s" % ("ok" if ok else "unreachable"))

    # Say the number and where it comes from: "50 MB" with no explanation is
    # the single most common misunderstanding about this bot.
    # Назвати число й пояснити, звідки воно: «50 МБ» без пояснення — найчастіше
    # непорозуміння щодо цього бота.
    lines.append("file limit: %d MB (%s)" % (
        MAX_FILE_SIZE // 1024 // 1024,
        "local Bot API" if TELEGRAM_API_URL else "Telegram cloud limit; "
        "run the local Bot API for 2 GB"))

    logger.info("Self-check | %s", " | ".join(lines))
    return lines


def clean_orphans():
    """Remove work directories left behind by a previous run.

    A container killed mid-download leaves its temp directory behind. On a
    tmpfs that space is gone until reboot, and on a disk it accumulates
    quietly — nothing ever looked for these again.
    Контейнер, убитий посеред завантаження, лишає по собі тимчасову теку. На
    tmpfs це місце зникає до перезавантаження, на диску тихо накопичується —
    ніхто ніколи не приходив по ці теки знову.
    """
    removed = 0
    try:
        for path in Path(WORK_DIR).glob("vbot_*"):
            try:
                if path.is_dir():
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    path.unlink(missing_ok=True)
                removed += 1
            except OSError:
                continue
    except OSError:
        return 0
    if removed:
        logger.info("Removed %d leftover work director%s from a previous run",
                    removed, "y" if removed == 1 else "ies")
    return removed


async def shutdown(bot):
    """Stop taking work, let what is running finish, then close cleanly.

    Docker sends SIGTERM and waits ten seconds. Without this the process was
    killed mid-download: the file went nowhere, the temp directory stayed, and
    a cache entry could be half-written.
    Docker надсилає SIGTERM і чекає десять секунд. Без цього процес убивало
    посеред завантаження: файл нікуди не йшов, тимчасова тека лишалась, а запис
    у кеш міг бути недописаний.
    """
    logger.info("Shutting down: no new jobs, finishing %d running one(s)",
                len(_background))
    try:
        await dp.stop_polling()
    except Exception:  # noqa: BLE001
        pass
    jobs = [t for t in _background if not t.done()]
    if jobs:
        done, pending = await asyncio.wait(jobs, timeout=SHUTDOWN_GRACE)
        for task in pending:
            task.cancel()
        if pending:
            logger.warning("%d job(s) did not finish in %ss and were cancelled",
                           len(pending), SHUTDOWN_GRACE)
    cache_flush_sync()
    try:
        await _downloaders.close()
    except Exception:  # noqa: BLE001
        pass
    try:
        await bot.session.close()
    except Exception:  # noqa: BLE001
        pass
    logger.info("Stopped cleanly")


async def main():
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN is not set.")

    db_init()
    settings_load_sync()
    await recover_jobs()
    await asyncio.to_thread(clean_retained_media)
    cache_load()
    if TELEGRAM_API_URL:
        session = AiohttpSession(api=TelegramAPIServer.from_base(TELEGRAM_API_URL))
        bot = Bot(
            token=BOT_TOKEN,
            session=session,
            default=DefaultBotProperties(parse_mode=None),
        )
        logger.info(
            "Local Bot API: %s (limit %d MB)", TELEGRAM_API_URL, MAX_FILE_SIZE // 1024 // 1024
        )
    else:
        bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=None))
    bot.session.middleware(FloodMiddleware())
    await resume_queued_jobs(bot)
    logger.info("Instagram/Facebook engines: %s / %s (cookies: %s)",
                " -> ".join(engine_order("instagram", SERVICES["instagram"])),
                " -> ".join(engine_order("facebook", SERVICES["facebook"])),
                ", ".join(s for s in ("instagram", "facebook", "youtube", "tiktok")
                          if cookies_ready(s)) or "none")
    sync_cobalt_cookies()
    logger.info("Flood control: %d retries, %.1fs between sends per chat",
                tunable("flood_retries"), tunable("chat_interval"))
    me = await bot.get_me()

    enabled = [
        name
        for name, on in (
            ("TikTok", ENABLE_TIKTOK),
            ("YouTube", ENABLE_YOUTUBE),
            ("Instagram", ENABLE_INSTAGRAM),
            ("Facebook", ENABLE_FACEBOOK),
        )
        if on
    ]
    platforms = ", ".join(enabled) if enabled else t("no_platforms")
    logger.info(
        "Bot @%s | platforms: %s | cobalt: %s | ladder: %s | verify: %s",
        me.username, platforms, "on" if cobalt_on() else "off",
        quality_ladder(), verify_media(),
    )
    if LITE:
        logger.info("LITE mode: groups only%s, no database, no cache, no Mini App",
                    " (%d allowed chats)" % len(ALLOWED_CHATS) if ALLOWED_CHATS else "")

    web_runner = await start_web_server(bot)

    await github_baseline(bot)

    if ADMIN_ID:
        report = await check_updates(bot)
        await notify_admin(
            bot,
            t("bot_started", u=me.username, p=platforms,
              c=t("cobalt_on") if cobalt_on() else t("cobalt_off"), r=report),
        )

    check_workdir_capacity()
    clean_orphans()
    await self_check(bot, me)
    spawn(update_checker_loop(bot))
    spawn(cache_cleaner_loop())
    spawn(housekeeping_loop())
    if not LITE:
        spawn(persist_progress_loop())

    # Docker sends SIGTERM on stop and SIGINT on Ctrl+C; both should mean
    # "finish what you started", not "die where you stand".
    # Docker надсилає SIGTERM при зупинці й SIGINT на Ctrl+C; обидва мають
    # означати «доробіть почате», а не «помріть де стоїте».
    stopping = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signame in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, signame, None)
        if sig is None:
            continue
        try:
            loop.add_signal_handler(sig, stopping.set)
        except (NotImplementedError, RuntimeError):
            pass          # Windows has no such thing; polling just ends on Ctrl+C

    await bot.delete_webhook(drop_pending_updates=DROP_PENDING_UPDATES)
    polling = spawn(dp.start_polling(bot, handle_signals=False))
    await asyncio.wait([polling, spawn(stopping.wait())],
                       return_when=asyncio.FIRST_COMPLETED)
    await shutdown(bot)
    await web_runner.cleanup()



_downloaders = downloaders.Downloaders(downloaders.Dependencies(
    _build_ytdlp_args=lambda *args, **kwargs: _build_ytdlp_args(*args, **kwargs),
    _build_ytdlp_audio_args=lambda *args, **kwargs: _build_ytdlp_audio_args(*args, **kwargs),
    _ckey=lambda *args, **kwargs: _ckey(*args, **kwargs),
    _cobalt_once=lambda *args, **kwargs: _cobalt_once(*args, **kwargs),
    _combined_fmt=lambda *args, **kwargs: _combined_fmt(*args, **kwargs),
    _count_video_frames=lambda *args, **kwargs: _count_video_frames(*args, **kwargs),
    _expects_video=lambda *args, **kwargs: _expects_video(*args, **kwargs),
    _ffprobe_json=lambda *args, **kwargs: _ffprobe_json(*args, **kwargs),
    _inflight_lock=lambda *args, **kwargs: _inflight_lock(*args, **kwargs),
    _is_full_youtube=lambda *args, **kwargs: _is_full_youtube(*args, **kwargs),
    _is_image_file=lambda *args, **kwargs: _is_image_file(*args, **kwargs),
    _is_playlist=lambda *args, **kwargs: _is_playlist(*args, **kwargs),
    _merge_fmt=lambda *args, **kwargs: _merge_fmt(*args, **kwargs),
    _platform=lambda *args, **kwargs: _platform(*args, **kwargs),
    _run_ytdlp=lambda *args, **kwargs: _run_ytdlp(*args, **kwargs),
    _update_job_progress=lambda *args, **kwargs: _update_job_progress(*args, **kwargs),
    _with_auth=lambda *args, **kwargs: _with_auth(*args, **kwargs),
    audio_too_enabled=lambda *args, **kwargs: audio_too_enabled(*args, **kwargs),
    cache_del=lambda *args, **kwargs: cache_del(*args, **kwargs),
    cache_enabled=lambda *args, **kwargs: cache_enabled(*args, **kwargs),
    cache_get=lambda *args, **kwargs: cache_get(*args, **kwargs),
    cache_set=lambda *args, **kwargs: cache_set(*args, **kwargs),
    capture_process=lambda *args, **kwargs: capture_process(*args, **kwargs),
    cleanup=lambda *args, **kwargs: cleanup(*args, **kwargs),
    cobalt_request=lambda *args, **kwargs: cobalt_request(*args, **kwargs),
    common_ytdlp=lambda *args, **kwargs: common_ytdlp(*args, **kwargs),
    cookies_ready=lambda *args, **kwargs: cookies_ready(*args, **kwargs),
    cookies_for=lambda *args, **kwargs: cookies_for(*args, **kwargs),
    cobalt_quality=lambda *args, **kwargs: cobalt_quality(*args, **kwargs),
    ytdlp_preflight=lambda *args, **kwargs: ytdlp_preflight(*args, **kwargs),
    ytdlp_pick=lambda *args, **kwargs: ytdlp_pick(*args, **kwargs),
    deliver_file=lambda *args, **kwargs: deliver_file(*args, **kwargs),
    download_file=lambda *args, **kwargs: download_file(*args, **kwargs),
    ffmpeg_extract_mp3=lambda *args, **kwargs: ffmpeg_extract_mp3(*args, **kwargs),
    flag=lambda *args, **kwargs: flag(*args, **kwargs),
    job_stage=lambda *args, **kwargs: job_stage(*args, **kwargs),
    keep_for_soundtrack=lambda *args, **kwargs: keep_for_soundtrack(*args, **kwargs),
    make_thumbnail=lambda *args, **kwargs: make_thumbnail(*args, **kwargs),
    managed_process=lambda *args, **kwargs: managed_process(*args, **kwargs),
    note_failure=lambda *args, **kwargs: note_failure(*args, **kwargs),
    probe_tags=lambda *args, **kwargs: probe_tags(*args, **kwargs),
    probe_video=lambda *args, **kwargs: probe_video(*args, **kwargs),
    send_album_files=lambda *args, **kwargs: send_album_files(*args, **kwargs),
    send_media=lambda *args, **kwargs: send_media(*args, **kwargs),
    send_video_with_meta=lambda *args, **kwargs: send_video_with_meta(*args, **kwargs),
    t=lambda *args, **kwargs: t(*args, **kwargs),
    tikwm_request=lambda *args, **kwargs: tikwm_request(*args, **kwargs),
    titles_mode=lambda *args, **kwargs: titles_mode(*args, **kwargs),
    try_ytdlp_send=lambda *args, **kwargs: try_ytdlp_send(*args, **kwargs),
    tunable=lambda *args, **kwargs: tunable(*args, **kwargs),
    url_is_safe=lambda *args, **kwargs: url_is_safe(*args, **kwargs),
    validate_media=lambda *args, **kwargs: validate_media(*args, **kwargs),
    verify_media=lambda *args, **kwargs: verify_media(*args, **kwargs),
    ytdlp_audio=lambda *args, **kwargs: ytdlp_audio(*args, **kwargs),
    ytdlp_download=lambda *args, **kwargs: ytdlp_download(*args, **kwargs),
    ytdlp_playlist_entries=lambda *args, **kwargs: ytdlp_playlist_entries(*args, **kwargs),
    get_COBALT_API_URL=lambda: COBALT_API_URL,
    get_COOKIES_FILE=lambda: COOKIES_FILE,
    get_MAX_FILE_SIZE=lambda: MAX_FILE_SIZE,
    get_PROGRESS_TEMPLATE=lambda: PROGRESS_TEMPLATE,
    get_PROXY=lambda: PROXY,
    get_TIKTOK_API_HOSTNAME=lambda: TIKTOK_API_HOSTNAME,
    get_TIKWM_API=lambda: TIKWM_API,
    get_USER_AGENT=lambda: USER_AGENT,
    get_VERIFY_DEEP_MAX_SIZE=lambda: VERIFY_DEEP_MAX_SIZE,
    get_WORK_DIR=lambda: WORK_DIR,
    get__ABR=lambda: _ABR,
    get__AUDIO_SRC=lambda: _AUDIO_SRC,
    get__COMMON_YTDLP=lambda: _COMMON_YTDLP,
    get__FAIL_REASON=lambda: _FAIL_REASON,
    get__JOB=lambda: _JOB,
    get__SOFT_REJECT=lambda: _SOFT_REJECT,
    get__TITLE=lambda: _TITLE,
    get__TRIM=lambda: _TRIM,
    get__title_cache=lambda: _title_cache,
    get_download_semaphore=lambda: download_semaphore,
    get_logger=lambda: logger,
))


_http_routes = http_routes.HttpRoutes(http_routes.Dependencies(
    _db_query=lambda *args, **kwargs: _db_query(*args, **kwargs),
    _extract_trim=lambda *args, **kwargs: _extract_trim(*args, **kwargs),
    _is_youtube_music=lambda *args, **kwargs: _is_youtube_music(*args, **kwargs),
    _needs_extended=lambda *args, **kwargs: _needs_extended(*args, **kwargs),
    _new_job=lambda *args, **kwargs: _new_job(*args, **kwargs),
    _platform=lambda *args, **kwargs: _platform(*args, **kwargs),
    _source_label=lambda *args, **kwargs: _source_label(*args, **kwargs),
    _with_auth=lambda *args, **kwargs: _with_auth(*args, **kwargs),
    access_add_sync=lambda *args, **kwargs: access_add_sync(*args, **kwargs),
    access_list_sync=lambda *args, **kwargs: access_list_sync(*args, **kwargs),
    access_remove_sync=lambda *args, **kwargs: access_remove_sync(*args, **kwargs),
    audio_too_enabled=lambda *args, **kwargs: audio_too_enabled(*args, **kwargs),
    cache_clear=lambda *args, **kwargs: cache_clear(*args, **kwargs),
    cache_enabled=lambda *args, **kwargs: cache_enabled(*args, **kwargs),
    cache_info=lambda *args, **kwargs: cache_info(*args, **kwargs),
    capture_process=lambda *args, **kwargs: capture_process(*args, **kwargs),
    common_ytdlp=lambda *args, **kwargs: common_ytdlp(*args, **kwargs),
    cookies_ready=lambda *args, **kwargs: cookies_ready(*args, **kwargs),
    cookies_status=lambda *args, **kwargs: cookies_status(*args, **kwargs),
    cur_lang=lambda *args, **kwargs: cur_lang(*args, **kwargs),
    db_events_sync=lambda *args, **kwargs: db_events_sync(*args, **kwargs),
    db_stats_sync=lambda *args, **kwargs: db_stats_sync(*args, **kwargs),
    expand_targets=lambda *args, **kwargs: expand_targets(*args, **kwargs),
    extract_urls=lambda *args, **kwargs: extract_urls(*args, **kwargs),
    fetch_telegram_file=lambda *args, **kwargs: fetch_telegram_file(*args, **kwargs),
    flag=lambda *args, **kwargs: flag(*args, **kwargs),
    job_history=lambda *args, **kwargs: job_history(*args, **kwargs),
    process_url=lambda *args, **kwargs: process_url(*args, **kwargs),
    resolve_access=lambda *args, **kwargs: resolve_access(*args, **kwargs),
    resolve_track_title=lambda *args, **kwargs: resolve_track_title(*args, **kwargs),
    retained_media_path=lambda *args, **kwargs: retained_media_path(*args, **kwargs),
    save_job=lambda *args, **kwargs: save_job(*args, **kwargs),
    save_jobs=lambda *args, **kwargs: save_jobs(*args, **kwargs),
    send_backup=lambda *args, **kwargs: send_backup(*args, **kwargs),
    service_enabled=lambda *args, **kwargs: service_enabled(*args, **kwargs),
    set_setting_sync=lambda *args, **kwargs: set_setting_sync(*args, **kwargs),
    setting=lambda *args, **kwargs: setting(*args, **kwargs),
    settings_load_sync=lambda *args, **kwargs: settings_load_sync(*args, **kwargs),
    spawn=lambda *args, **kwargs: spawn(*args, **kwargs),
    svc_label=lambda *args, **kwargs: svc_label(*args, **kwargs),
    titles_mode=lambda *args, **kwargs: titles_mode(*args, **kwargs),
    tunable=lambda *args, **kwargs: tunable(*args, **kwargs),
    url_is_safe=lambda *args, **kwargs: url_is_safe(*args, **kwargs),
    verify_webapp_init_data=lambda *args, **kwargs: verify_webapp_init_data(*args, **kwargs),
    whitelist_on=lambda *args, **kwargs: whitelist_on(*args, **kwargs),
    get_ADMIN_ID=lambda: ADMIN_ID,
    get_API_RATE_LIMIT=lambda: API_RATE_LIMIT,
    get_API_RATE_WINDOW=lambda: API_RATE_WINDOW,
    get_BOT_TOKEN=lambda: BOT_TOKEN,
    get_FLAGS=lambda: FLAGS,
    get_HEALTH_PORT=lambda: HEALTH_PORT,
    get_INDEX_HTML_PATH=lambda: INDEX_HTML_PATH,
    get_RUNTIME=lambda: RUNTIME,
    get_SERVICES=lambda: SERVICES,
    get_STATS_DB=lambda: STATS_DB,
    get_TUNABLES=lambda: TUNABLES,
    get_WEBAPP_ENABLED=lambda: WEBAPP_ENABLED,
    get__api_hits=lambda: _api_hits,
    get__cache=lambda: _cache,
    get__db_healthy=lambda: _db_healthy,
    readiness=lambda *args, **kwargs: readiness(*args, **kwargs),
    get__job_tasks=lambda: _job_tasks,
    get__progress=lambda: _progress,
    get__restoring=lambda: _restoring,
    get_logger=lambda: logger,
))


def _set_restoring(value):
    global _restoring
    _restoring = value

_telegram_handlers = telegram_handlers.TelegramHandlers(telegram_handlers.Dependencies(
    _extract_trim=lambda *args, **kwargs: _extract_trim(*args, **kwargs),
    _is_admin=lambda *args, **kwargs: _is_admin(*args, **kwargs),
    _is_youtube_music=lambda *args, **kwargs: _is_youtube_music(*args, **kwargs),
    _needs_extended=lambda *args, **kwargs: _needs_extended(*args, **kwargs),
    _wants_audio=lambda *args, **kwargs: _wants_audio(*args, **kwargs),
    bot_delete_safe=lambda *args, **kwargs: bot_delete_safe(*args, **kwargs),
    check_cookie_authentication=lambda *args, **kwargs: check_cookie_authentication(*args, **kwargs),
    check_updates=lambda *args, **kwargs: check_updates(*args, **kwargs),
    cookie_days_display=lambda *args, **kwargs: cookie_days_display(*args, **kwargs),
    cookies_status=lambda *args, **kwargs: cookies_status(*args, **kwargs),
    cookies_ready=lambda *args, **kwargs: cookies_ready(*args, **kwargs),
    db_stats_sync=lambda *args, **kwargs: db_stats_sync(*args, **kwargs),
    expand_targets=lambda *args, **kwargs: expand_targets(*args, **kwargs),
    extract_urls=lambda *args, **kwargs: extract_urls(*args, **kwargs),
    fetch_telegram_file=lambda *args, **kwargs: fetch_telegram_file(*args, **kwargs),
    handle_restore=lambda *args, **kwargs: handle_restore(*args, **kwargs),
    process_url=lambda *args, **kwargs: process_url(*args, **kwargs),
    resolve_access=lambda *args, **kwargs: resolve_access(*args, **kwargs),
    restore_backup=lambda *args, **kwargs: restore_backup(*args, **kwargs),
    send_backup=lambda *args, **kwargs: send_backup(*args, **kwargs),
    set_setting_sync=lambda *args, **kwargs: set_setting_sync(*args, **kwargs),
    setting=lambda *args, **kwargs: setting(*args, **kwargs),
    settings_load_sync=lambda *args, **kwargs: settings_load_sync(*args, **kwargs),
    spawn=lambda *args, **kwargs: spawn(*args, **kwargs),
    store_cookies=lambda *args, **kwargs: store_cookies(*args, **kwargs),
    t=lambda *args, **kwargs: t(*args, **kwargs),
    telegram_file_error=lambda *args, **kwargs: telegram_file_error(*args, **kwargs),
    tunable=lambda *args, **kwargs: tunable(*args, **kwargs),
    write_cobalt_cookies=lambda *args, **kwargs: write_cobalt_cookies(*args, **kwargs),
    get_COOKIES_FILE=lambda: COOKIES_FILE,
    get_COOKIES_MAX_BYTES=lambda: COOKIES_MAX_BYTES,
    get_LITE=lambda: LITE,
    get_RESTORE_MAX_BYTES=lambda: RESTORE_MAX_BYTES,
    get_STATS_DB=lambda: STATS_DB,
    get__job_tasks=lambda: _job_tasks,
    get__progress=lambda: _progress,
    get__restoring=lambda: _restoring,
    get_logger=lambda: logger,
    set__restoring=_set_restoring,
))
telegram_handlers.register_handlers(dp, _telegram_handlers)

if __name__ == "__main__":
    asyncio.run(main())
