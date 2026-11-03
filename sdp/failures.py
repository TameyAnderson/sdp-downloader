"""Application component; no entry-point imports."""
from .models import FailureKind, FailureInfo


_FAIL_PATTERNS = (
    # A broken cookies file is the bot's own problem, not the post's: yt-dlp
    # refuses to start at all and every link fails the same way.
    # Битий файл cookies — проблема самого бота, а не поста: yt-dlp узагалі не
    # стартує, і кожне посилання падає однаково.
    ("err_cookies_broken", ("does not look like a netscape format cookies file",
                            "invalid cookies file", "cookies file is not")),
    # YouTube's "Sign in to confirm you're not a bot" is an anti-bot check on
    # the server's IP / missing PO token. It was filed under err_private and
    # told the user "the post is private, update cookies" — neither is true.
    # «Sign in to confirm you're not a bot» у YouTube — антибот-перевірка IP
    # сервера / відсутнього PO-токена. Вона потрапляла в err_private і казала
    # «пост закритий, онови cookies» — ні те, ні інше не правда.
    ("err_botcheck", ("confirm you're not a bot", "confirm you’re not a bot",
                      "confirm you are not a bot", "error.api.youtube.login")),
    ("err_age", ("age-restricted", "confirm your age", "18 years old",
                 "not be comfortable for some audiences",
                 "content.post.age", "content.video.age", "youtube.age")),
    # "log in to access" and "unreachable" are how the Instagram story
    # extractor phrases it, and neither matched anything here — so a story the
    # account cannot see was reported as a plain download failure.
    # "log in to access" і "unreachable" — саме так формулює екстрактор сторіс
    # в Instagram, і жодне з них сюди не підпадало: сторіс, якої акаунт не
    # бачить, повідомлялась як звичайна невдача завантаження.
    ("err_private", ("private", "login required", "log in for access",
                     "log in to access", "you need to log in",
                     "content is unreachable",
                     "requires authentication",
                     "this account is private",
                     "content.post.private", "content.video.private")),
    # "available in your country" covers both the plain "not available in your
    # country" and yt-dlp's actual wording, "has not made this video available
    # in your country" — the negation sits far from the phrase.
    # "available in your country" покриває і просте "not available in your
    # country", і справжнє формулювання yt-dlp "has not made this video
    # available in your country" — заперечення там стоїть далеко від фрази.
    ("err_geo", ("not available from your location", "geo restrict", "geo-restrict",
                 "blocked it in your country", "available in your country",
                 "content.video.region")),
    ("err_gone", ("video unavailable", "has been removed", "no longer available",
                  "does not exist", "account has been terminated",
                  "http error 404", "post not found",
                  "content.post.unavailable", "content.video.unavailable")),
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
    # Instagram's "Please wait a few minutes before you try again" and the
    # JSON it serves instead of a page while throttling an IP.
    # «Please wait a few minutes» в Instagram і JSON, який він віддає замість
    # сторінки, коли притискає IP.
    ("err_rate", ("http error 429", "too many requests", "rate limit exceeded",
                  "wait a few minutes", "fetch.rate", "rate_exceeded")),
    ("err_network", ("connection reset", "connection refused", "timed out", "temporary failure")),
)


def classify_failure(text):
    """Map an engine's complaint onto an i18n key."""
    low = (text or "").lower()
    # Instagram answers a login/challenge page instead of JSON when it does not
    # accept the session (revoked, checkpoint) or throttles the IP. yt-dlp then
    # says "Failed to parse JSON" and "please report this issue", which read
    # like a site change and sent people to wait for a yt-dlp update.
    # Instagram віддає сторінку логіну/перевірки замість JSON, коли не приймає
    # сесію (відкликана, checkpoint) або притискає IP. yt-dlp тоді пише
    # "Failed to parse JSON" і "please report this issue", що виглядало як
    # зміна сайту й відправляло чекати оновлення yt-dlp.
    if "[instagram]" in low and "failed to parse json" in low:
        return "err_ig_blocked"
    for key, needles in _FAIL_PATTERNS:
        if any(n in low for n in needles):
            return key
    return "err_download"


def failure_info(text):
    key = classify_failure(text)
    kind = {
        "err_private": FailureKind.AUTH, "err_age": FailureKind.AUTH,
        "err_botcheck": FailureKind.BOTCHECK, "err_ig_blocked": FailureKind.AUTH, "err_cookies_broken": FailureKind.COOKIES,
        "err_gone": FailureKind.UNAVAILABLE, "err_geo": FailureKind.UNAVAILABLE,
        "err_rate": FailureKind.RATE_LIMIT, "err_network": FailureKind.NETWORK,
        "err_extractor": FailureKind.EXTRACTOR, "no_space": FailureKind.RESOURCE,
    }.get(key, FailureKind.UNKNOWN)
    return FailureInfo(kind=kind, message_key=key,
                       retryable=kind in {FailureKind.RATE_LIMIT, FailureKind.NETWORK})
