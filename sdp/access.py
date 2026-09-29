"""Access decisions independent of Telegram handlers and storage."""
from dataclasses import dataclass


@dataclass(frozen=True)
class AccessPolicy:
    lite: bool
    admin_id: int
    database_healthy: bool
    whitelist: bool
    allowed_groups: frozenset[str]
    listed_chats: frozenset[str]

    def resolve(self, user_id, chat_id, is_group=False):
        if self.lite:
            if not is_group:
                return "none"
            if self.allowed_groups and str(chat_id) not in self.allowed_groups:
                return "none"
            return "lite"
        if self.admin_id and user_id == self.admin_id:
            return "admin"
        # Fail closed: unreadable settings must never disable the whitelist.
        if not self.database_healthy:
            return "none"
        if not self.whitelist:
            return "extended"
        if is_group and str(chat_id) in self.listed_chats:
            return "extended"
        return "none"


def norm_ident(kind, raw):
    """A chat id, kept as text to avoid numeric precision loss."""
    raw = (raw or "").strip().replace(" ", "")
    return raw if raw.lstrip("-").isdigit() else ""


def boolean_setting(raw):
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def bounded_setting(raw, definition):
    default, cast, low, high = definition
    if raw is None:
        return default()
    try:
        return max(low, min(high, cast(raw)))
    except (TypeError, ValueError):
        return default()
