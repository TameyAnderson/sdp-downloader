"""Telegram Mini App signature validation and private-chat delivery facade."""
import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl
from aiogram.enums import ChatType

def verify_webapp_init_data(init_data, bot_token, ttl):
    """Verify Telegram WebApp initData signature. Returns the user dict or None."""
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True))
        received = pairs.pop("hash", "")
        if not received:
            return None
        check = "\n".join("%s=%s" % (k, pairs[k]) for k in sorted(pairs))
        secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
        calc = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc, received):
            return None
        if ttl > 0:
            auth_date = int(pairs.get("auth_date", "0") or 0)
            if not auth_date or (time.time() - auth_date) > ttl:
                return None
        return json.loads(pairs["user"]) if pairs.get("user") else {}
    except Exception:  # noqa: BLE001
        return None


class _Chat:
    def __init__(self, chat_id):
        self.id = chat_id
        self.type = ChatType.PRIVATE


class ChatTarget:
    """Message-like adapter so the download pipeline can send to a chat_id the
    same way it replies to an incoming Message."""

    def __init__(self, bot, chat_id):
        self._bot = bot
        self.chat = _Chat(chat_id)
        self.from_user = None

    async def reply(self, text, **kw):
        return await self._bot.send_message(self.chat.id, text, **kw)

    async def reply_video(self, video, **kw):
        return await self._bot.send_video(self.chat.id, video, **kw)

    async def reply_audio(self, audio, **kw):
        return await self._bot.send_audio(self.chat.id, audio, **kw)

    async def reply_document(self, document, **kw):
        return await self._bot.send_document(self.chat.id, document, **kw)

    async def reply_photo(self, photo, **kw):
        return await self._bot.send_photo(self.chat.id, photo, **kw)

    async def reply_media_group(self, media, **kw):
        return await self._bot.send_media_group(self.chat.id, media, **kw)
