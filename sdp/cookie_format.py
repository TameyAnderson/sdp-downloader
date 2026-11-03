"""Application component; no entry-point imports."""
import hashlib
import math
import time


_COOKIE_AUTH = {
    "instagram": (("instagram.com",), ("sessionid",)),
    "facebook": (("facebook.com",), ("c_user", "xs")),
    "tiktok": (("tiktok.com", "douyin.com"), ("sessionid", "sessionid_ss", "sid_tt")),
    "youtube": (("youtube.com", "google.com"), ("SID", "HSID", "SSID", "SAPISID", "__Secure-3PSID")),
    "twitter": (("x.com", "twitter.com"), ("auth_token",)),
    "reddit": (("reddit.com",), ("reddit_session",)),
}


_COOKIE_KEYS = tuple(dict.fromkeys(key for _, keys in _COOKIE_AUTH.values() for key in keys))


# TikTok's short-lived browser cookies can cause HTTP 403 on otherwise public
# videos; remove them only on TikTok/Douyin, never from another service.
_VOLATILE_COOKIES = frozenset((
    "msToken", "ttwid", "tt_chain_token",
    "odin_tt", "s_v_web_id", "tt_csrf_token",
))


_VOLATILE_DOMAINS = ("tiktok", "douyin")


def strip_volatile_cookies(text):
    """Drop the short-lived TikTok cookies. Returns (clean text, dropped count).

    Only TikTok domains are touched: the same names must never be stripped
    from another site's session by accident.
    """
    kept, dropped = [], 0
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) >= 7 and parts[5] in _VOLATILE_COOKIES \
                and any(d in parts[0].lower() for d in _VOLATILE_DOMAINS):
            dropped += 1
            continue
        kept.append(line)
    return "\n".join(kept).rstrip("\n") + "\n", dropped


def _cookie_line(line):
    """One Netscape line -> (httponly, [7 fields]) or None if it is not usable.

    Lenient like yt-dlp's own reader: case-insensitive TRUE/FALSE and extra
    trailing fields are accepted. Whitespace-only and comment lines are the
    caller's business.
    Поблажливо, як власний читач yt-dlp: TRUE/FALSE без огляду на регістр і
    зайві поля в кінці приймаються.
    """
    httponly = line.startswith("#HttpOnly_")
    if httponly:
        line = line[len("#HttpOnly_"):]
    parts = line.split("\t")
    if len(parts) < 7:
        return None
    parts = parts[:7]
    parts[1], parts[3] = parts[1].strip().upper(), parts[3].strip().upper()
    if parts[1] not in {"TRUE", "FALSE"} or parts[3] not in {"TRUE", "FALSE"}:
        return None
    if not parts[0].strip() or not parts[5]:
        return None
    if not parts[2].startswith("/"):
        parts[2] = "/" + parts[2]
    try:
        parts[4] = str(int(float(parts[4] or 0)))
    except (TypeError, ValueError):
        return None
    return httponly, parts


def _cookie_lines(text):
    """(line number, httponly, fields | None) for every non-comment line."""
    text = (text or "").lstrip("﻿")
    for no, line in enumerate(text.splitlines(), 1):
        line = line.rstrip("\r\n")
        if not line.strip() or (line.lstrip().startswith("#")
                                and not line.startswith("#HttpOnly_")):
            continue
        parsed = _cookie_line(line)
        yield no, parsed


def normalize_cookies_txt(text):
    """A clean Netscape file: BOM, broken lines and odd casing removed.

    Python's MozillaCookieJar refuses a whole file over one bad line, so the
    stored copy is rebuilt from the lines that parse.
    MozillaCookieJar у Python відкидає весь файл через один битий рядок,
    тож збережена копія збирається з рядків, що парсяться.
    """
    out = ["# Netscape HTTP Cookie File"]
    for _, parsed in _cookie_lines(text):
        if parsed is None:
            continue
        httponly, parts = parsed
        out.append(("#HttpOnly_" if httponly else "") + "\t".join(parts))
    return "\n".join(out) + "\n"


def parse_cookies_txt(text):
    """Validate a Netscape cookies file. Returns (ok, summary) — never logs values.

    One broken line no longer rejects the whole file (yt-dlp skips such lines
    too); it is counted and the first one is reported, so the owner can fix it.
    Один битий рядок більше не відкидає весь файл (yt-dlp теж такі пропускає);
    їх пораховано, а перший названо, щоб власник міг виправити.
    """
    rows, bad, first_bad = [], 0, None
    for no, parsed in _cookie_lines(text):
        if parsed is None:
            bad += 1
            first_bad = first_bad or no
            continue
        parts = parsed[1]
        rows.append((parts[0], parts[4], parts[5], parts[6]))
    if not rows:
        return False, {"reason": "malformed" if bad else "empty",
                       "bad_lines": bad, "first_bad_line": first_bad}
    domains, names, soonest, soonest_key = set(), set(), None, None
    services = {}
    now = time.time()
    for dom, exp, name, val in rows:
        if not val:
            continue
        domains.add(dom.lstrip("."))
        try:
            e = int(exp or 0)
        except (TypeError, ValueError):
            return False, {"reason": "malformed"}
        host = dom.lstrip(".").lower()
        service = next((svc for svc, (hosts, keys) in _COOKIE_AUTH.items()
                        if name in keys and any(host == h or host.endswith("." + h) for h in hosts)), None)
        if service is None:
            continue
        names.add(name)
        summary = services.setdefault(service, {"keys": [], "expires": None, "authentication": "unverified"})
        if name not in summary["keys"]:
            summary["keys"].append(name)
        if e and (summary["expires"] is None or e < summary["expires"]):
            summary["expires"] = e
        # Only auth cookies matter for the lifetime: technical ones (wd, rur…)
        # expire quickly and would understate how long the session lasts.
        if e and name in _COOKIE_KEYS and (soonest is None or e < soonest):
            soonest, soonest_key = e, name
    have = [k for k in _COOKIE_KEYS if k in names]
    if not have:
        return False, {"reason": "no_auth", "domains": sorted(domains),
                       "count": len(rows), "bad_lines": bad, "first_bad_line": first_bad}
    # Round UP: 23 hours left is still "1 day", not "expired".
    if soonest:
        secs = soonest - now
        days = int((secs + 86399) // 86400) if secs > 0 else 0   # 0 = expired
    else:
        days = None
    return True, {
        "count": len(rows),
        "domains": sorted(d for d in domains if "." in d)[:4],
        "auth": have,
        "days": days,
        # Which key the countdown is taken from, and when exactly it dies.
        # Without this a frozen day count looks like a bug in the panel, while
        # it is usually a key whose expiry the site simply never renews.
        # З якого ключа рахується залишок і коли саме він помре. Без цього
        # завмерла кількість днів виглядає як баг панелі, хоча зазвичай це
        # ключ, якому сайт просто не подовжує термін.
        "expires": soonest,
        "expires_key": soonest_key,
        "services": services,
        "bad_lines": bad,
        "first_bad_line": first_bad,
    }


_COBALT_SERVICES = (
    ("instagram", (".instagram.com",)),
    ("youtube", (".youtube.com", ".google.com")),
    ("twitter", (".twitter.com", ".x.com")),
    ("reddit", (".reddit.com",)),
)


def cobalt_cookies_from(text):
    """Turn a Netscape cookies file into Cobalt's cookies.json structure."""
    jar = {}
    for line in text.splitlines():
        raw = line.strip()
        if not raw:
            continue
        # Exporters mark httpOnly cookies with this prefix; it is not a comment.
        # Експортери позначають httpOnly-cookies саме таким префіксом — це не коментар.
        if raw.startswith("#HttpOnly_"):
            raw = raw[len("#HttpOnly_"):]
        elif raw.startswith("#"):
            continue
        parts = raw.split("\t")
        if len(parts) < 7:
            continue
        domain, name, value = parts[0].lower(), parts[5], parts[6]
        if not name or not value:
            continue
        for service, suffixes in _COBALT_SERVICES:
            if any(domain == s.lstrip(".") or domain.endswith(s) for s in suffixes):
                jar.setdefault(service, {})[name] = value
                break
    return {svc: ["; ".join("%s=%s" % kv for kv in pairs.items())]
            for svc, pairs in jar.items() if pairs}


def cookie_fingerprint(text):
    """Stable across newline/comment/order changes; never expose this digest in API."""
    rows = []
    for line in text.splitlines():
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
        if line.strip() and not line.lstrip().startswith("#"):
            rows.append(line.rstrip())
    return hashlib.sha256("\n".join(sorted(rows)).encode("utf-8")).hexdigest()


def cookie_lifetime(info, uploaded_at):
    """Conservative refresh deadline, not a claim about server-side session validity."""
    info = dict(info)
    file_expires = info.get("expires")
    deadline = uploaded_at + 90 * 86400 if uploaded_at is not None else None
    expires = min(file_expires, deadline) if file_expires and deadline else deadline
    # Unknown age must not invent a new 90-day countdown after an upgrade —
    # but the expiry written in the file itself is a fact, not an invention.
    # A file mounted from the host has no upload date, and without this it
    # never got a single reminder before the session died.
    # Невідомий вік не має вигадувати новий 90-денний відлік — але строк,
    # записаний у самому файлі, це факт. Змонтований з хоста файл не має
    # дати завантаження, і без цього не отримував жодного нагадування.
    if deadline is None and file_expires:
        expires = file_expires
    info.update(file_expires=file_expires, expires=expires,
                days=max(0, math.ceil((expires - time.time()) / 86400)) if expires else None,
                expiry_basis=("unknown" if expires is None else
                              "refresh_policy" if expires == deadline and deadline else "file"))
    if expires == deadline and deadline:
        info["expires_key"] = None
    info["services"] = {name: cookie_lifetime(service, uploaded_at)
                        for name, service in info.get("services", {}).items()}
    return info


def classify_instagram_session(status, data):
    if status == 429:
        return "rate_limited"
    if isinstance(data, dict):
        if data.get("message") in {"challenge_required", "checkpoint_required"}:
            return "challenge_required"
        if data.get("message") == "login_required":
            return "invalid"
        payload = data.get("data")
        if status == 200 and isinstance(payload, dict) and "user" in payload:
            user = payload["user"]
            if isinstance(user, dict) and user.get("username"):
                return "valid"
            if user is None:
                return "invalid"
    # A generic 401/403 can be an endpoint change or anti-bot block, not revoked cookies.
    return "unknown"
