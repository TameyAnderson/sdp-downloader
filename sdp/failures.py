"""Application component; no entry-point imports."""
from .models import FailureKind, FailureInfo


_FAIL_PATTERNS = (
    ("err_age", ("age-restricted", "confirm your age", "18 years old",
                 "not be comfortable for some audiences")),
    # "log in to access" and "unreachable" are how the Instagram story
    # extractor phrases it, and neither matched anything here — so a story the
    # account cannot see was reported as a plain download failure.
    # "log in to access" і "unreachable" — саме так формулює екстрактор сторіс
    # в Instagram, і жодне з них сюди не підпадало: сторіс, якої акаунт не
    # бачить, повідомлялась як звичайна невдача завантаження.
    ("err_private", ("private", "login required", "log in for access",
                     "log in to access", "you need to log in",
                     "content is unreachable",
                     "sign in to confirm", "requires authentication",
                     "this account is private")),
    # "available in your country" covers both the plain "not available in your
    # country" and yt-dlp's actual wording, "has not made this video available
    # in your country" — the negation sits far from the phrase.
    # "available in your country" покриває і просте "not available in your
    # country", і справжнє формулювання yt-dlp "has not made this video
    # available in your country" — заперечення там стоїть далеко від фрази.
    ("err_geo", ("not available from your location", "geo restrict", "geo-restrict",
                 "blocked it in your country", "available in your country")),
    ("err_gone", ("video unavailable", "has been removed", "no longer available",
                  "does not exist", "account has been terminated",
                  "http error 404", "post not found")),
    ("err_extractor", ("unable to extract", "unexpected response",
                       "please report this issue", "no video formats found",
                       "unsupported url")),
    # Not a property of the link at all — the machine ran out of room. It has
    # to be told apart from the rest, because every lower rung of the quality
    # ladder will hit the same wall.
    # Взагалі не властивість посилання — на машині скінчилось місце. Це треба
    # відрізняти від решти, бо кожна нижча сходинка драбини впреться в ту саму
    # стіну.
    ("no_space", ("no space left on device", "errno 28", "disk quota exceeded")),
    ("err_rate", ("http error 429", "too many requests", "rate limit exceeded")),
    ("err_network", ("connection reset", "connection refused", "timed out", "temporary failure")),
)


def classify_failure(text):
    """Map an engine's complaint onto an i18n key."""
    low = (text or "").lower()
    for key, needles in _FAIL_PATTERNS:
        if any(n in low for n in needles):
            return key
    return "err_download"


def failure_info(text):
    key = classify_failure(text)
    kind = {
        "err_private": FailureKind.AUTH, "err_age": FailureKind.AUTH,
        "err_gone": FailureKind.UNAVAILABLE, "err_geo": FailureKind.UNAVAILABLE,
        "err_rate": FailureKind.RATE_LIMIT, "err_network": FailureKind.NETWORK,
        "err_extractor": FailureKind.EXTRACTOR, "no_space": FailureKind.RESOURCE,
    }.get(key, FailureKind.UNKNOWN)
    return FailureInfo(kind=kind, message_key=key,
                       retryable=kind in {FailureKind.RATE_LIMIT, FailureKind.NETWORK})
