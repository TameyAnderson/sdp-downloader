# -*- coding: utf-8 -*-
"""Quality selection and cookie handling (notes/AUDIT-quality-cookies, section 6).

Якість і cookies: регресії з аудиту — вертикальне відео, драбина, Cobalt,
cookies по сервісах, preflight.
"""
import time
import unittest
from http.cookiejar import MozillaCookieJar
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from helper import load_bot
from sdp.cookie_format import cookie_lifetime, normalize_cookies_txt, parse_cookies_txt
from sdp.downloaders import cobalt_quality_value, video_sort
from sdp.failures import classify_failure, failure_info

FUTURE = int(time.time()) + 60 * 86400
PAST = int(time.time()) - 86400


def row(domain, name, value="v", expires=FUTURE):
    return "\t".join([domain, "TRUE", "/", "TRUE", str(expires), name, value])


IG = row(".instagram.com", "sessionid", "abc")
IG_OLD = row(".instagram.com", "sessionid", "abc", PAST)
YT = row(".youtube.com", "SID", "yt")
FB = "\n".join([row(".facebook.com", "c_user", "1"), row(".facebook.com", "xs", "2")])

REEL = "https://www.instagram.com/reel/Cabcdefghij/"
FBVID = "https://www.facebook.com/cnn/videos/10155529876156509/"
WATCH = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


class TestFormatSelection(unittest.TestCase):
    def setUp(self):
        self.bot = load_bot()

    def test_no_height_filter_anywhere(self):
        for h in (360, 480, 720, 1080, 1440, 2160):
            with self.subTest(h=h):
                self.assertNotIn("height<=", self.bot._merge_fmt(h))
                self.assertNotIn("height<=", self.bot._combined_fmt(h))
        self.assertEqual(self.bot._merge_fmt(720), "bv*+ba/b")

    def test_sort_is_by_short_side_and_prefers_h264_only_on_ties(self):
        self.assertEqual(video_sort(1080), "res:1080,vcodec:h264,acodec:aac")
        self.assertEqual(video_sort(720, prefer_h264=False), "res:720")

    def test_download_args_carry_the_sort(self):
        args = self.bot._build_ytdlp_args(WATCH, "/tmp/x.%(ext)s", "bv*+ba/b", 1080)
        self.assertIn("-S", args)
        self.assertTrue(args[args.index("-S") + 1].startswith("res:1080"))
        self.assertEqual(args[-1], WATCH)

    def test_preflight_json_replaces_the_url_as_one_argument(self):
        args = self.bot._build_ytdlp_args(WATCH, "/tmp/x.%(ext)s", "298+140", 720,
                                          Path("/tmp/info.json"))
        self.assertTrue(args[-1].startswith("--load-info-json="))
        self.assertNotIn(WATCH, args)

    def test_h264_preference_can_be_switched_off(self):
        self.bot._settings["prefer_h264"] = "0"
        args = self.bot._build_ytdlp_args(WATCH, "/tmp/x", "bv*+ba/b", 720)
        self.assertEqual(args[args.index("-S") + 1], "res:720")


class TestLadder(unittest.TestCase):
    def test_every_rung_below_the_cap(self):
        self.assertEqual(load_bot(MAX_HEIGHT=1080).quality_ladder(), [1080, 720, 480, 360])
        self.assertEqual(load_bot(MAX_HEIGHT=2160).quality_ladder(),
                         [2160, 1440, 1080, 720, 480, 360])
        self.assertEqual(load_bot().quality_ladder(), [720, 480, 360])

    def test_manual_4320_keeps_2160(self):
        bot = load_bot(LONG_MAX_HEIGHT=4320)
        self.assertEqual(bot.manual_ladder(4320)[:3], [4320, 2160, 1440])

    def test_manual_choice_is_capped_by_the_admin(self):
        bot = load_bot(MAX_HEIGHT=720, LONG_MAX_HEIGHT=1080)
        self.assertEqual(bot.manual_ladder(2160)[0], 1080)
        # A manual 1080 still works with the default short-video cap.
        self.assertEqual(load_bot().manual_ladder(1080)[0], 1080)


class TestLinks(unittest.TestCase):
    def setUp(self):
        self.bot = load_bot()

    def test_youtu_be_is_a_full_video(self):
        self.assertTrue(self.bot._needs_extended("https://youtu.be/dQw4w9WgXcQ"))
        self.assertFalse(self.bot._needs_extended("https://www.youtube.com/shorts/abc123XYZ_-"))
        self.assertFalse(self.bot._needs_extended("https://music.youtube.com/watch?v=abc"))

    def test_video_links_never_end_as_a_cover_picture(self):
        for url in (FBVID, "https://fb.watch/abcDEF/", "https://youtu.be/dQw4w9WgXcQ"):
            with self.subTest(url=url):
                self.assertTrue(self.bot._expects_video(url))
        self.assertFalse(self.bot._expects_video("https://www.instagram.com/p/Dcju7p5j0UZ/"))


class TestCobaltQuality(unittest.IsolatedAsyncioTestCase):
    def test_snaps_to_values_cobalt_accepts(self):
        self.assertEqual(cobalt_quality_value(768), "720")
        self.assertEqual(cobalt_quality_value(1080), "1080")
        self.assertEqual(cobalt_quality_value(4320), "max")
        self.assertEqual(cobalt_quality_value(100), "144")

    async def test_payload_uses_the_job_quality_not_max_height(self):
        bot = load_bot()
        sent = {}

        class Response:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def json(self, content_type=None):
                return {"status": "error"}

        def post(url, json=None, **kw):
            sent.update(json)
            return Response()

        bot._TARGET_H.set(1080)
        with patch.object(bot._downloaders, "http", return_value=SimpleNamespace(post=post)):
            await bot.cobalt_request(REEL)
        self.assertEqual(sent["videoQuality"], "1080")


class TestCookies(unittest.TestCase):
    def make(self, text, **env):
        bot = load_bot(**env)
        if text is not None:
            Path(bot.COOKIES_FILE).write_text(text, encoding="utf-8")
        return bot

    def auth(self, bot, url):
        return "--cookies" in bot._with_auth([], url)

    def test_matrix(self):
        cases = {
            # name: (text, ready(instagram), --cookies for a reel)
            "none": (None, False, False),
            "empty": ("", False, False),
            "broken": ("this is not a cookies file\n", False, False),
            "youtube_only": (YT + "\n", False, True),
            "expired_ig": (IG_OLD + "\n", False, False),
            "valid_ig": (IG + "\n", True, True),
        }
        for name, (text, ready, passed) in cases.items():
            with self.subTest(case=name):
                bot = self.make(text)
                self.assertEqual(bot.cookies_ready("instagram"), ready)
                self.assertEqual(self.auth(bot, REEL), passed)

    def test_instagram_is_cobalt_first_in_auto(self):
        for text in (None, YT + "\n", IG + "\n"):
            with self.subTest(text=text):
                bot = self.make(text)
                self.assertEqual(bot.engine_order("instagram", bot.SERVICES["instagram"])[0],
                                 "cobalt")

    def test_facebook_uses_ytdlp_first_only_with_a_live_login(self):
        bot = self.make(FB + "\n")
        self.assertEqual(bot.engine_order("facebook", bot.SERVICES["facebook"])[0], "ytdlp")
        bot = self.make(IG + "\n")
        self.assertEqual(bot.engine_order("facebook", bot.SERVICES["facebook"])[0], "cobalt")

    def test_panel_override_still_wins(self):
        bot = self.make(None)
        bot._settings["engine_pref"] = "ytdlp"
        self.assertEqual(bot.engine_order("instagram", bot.SERVICES["instagram"])[0], "ytdlp")

    def test_a_dead_service_does_not_block_the_others(self):
        bot = self.make(IG_OLD + "\n" + YT + "\n")
        self.assertFalse(self.auth(bot, REEL))
        self.assertTrue(self.auth(bot, WATCH))

    def test_file_changes_are_picked_up(self):
        bot = self.make("")
        self.assertFalse(bot.cookies_ready())
        path = Path(bot.COOKIES_FILE)
        path.write_text(IG + "\n", encoding="utf-8")
        st = path.stat()
        import os
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 10_000_000))
        self.assertTrue(bot.cookies_ready("instagram"))


class TestParser(unittest.TestCase):
    def test_bom_case_and_extra_fields_are_fine(self):
        text = "﻿# Netscape HTTP Cookie File\n" + \
            "\t".join([".instagram.com", "true", "/", "true", str(FUTURE), "sessionid", "x", "extra"])
        ok, info = parse_cookies_txt(text)
        self.assertTrue(ok)
        self.assertEqual(info["bad_lines"], 0)

    def test_one_bad_line_does_not_reject_the_file(self):
        ok, info = parse_cookies_txt(IG + "\nbroken line\n" + YT + "\n")
        self.assertTrue(ok)
        self.assertEqual(info["bad_lines"], 1)
        self.assertEqual(info["first_bad_line"], 2)

    def test_empty_and_malformed_are_told_apart(self):
        self.assertEqual(parse_cookies_txt("# only a comment\n")[1]["reason"], "empty")
        self.assertEqual(parse_cookies_txt("garbage\n")[1]["reason"], "malformed")

    def test_normalised_file_loads_in_python(self):
        text = normalize_cookies_txt("﻿" + IG + "\nbroken\n#HttpOnly_" + YT + "\n")
        path = Path(load_bot()._test_tmp) / "n.txt"
        path.write_text(text, encoding="utf-8")
        jar = MozillaCookieJar(str(path))
        jar.load(ignore_discard=True, ignore_expires=True)
        self.assertEqual(sorted(c.name for c in jar), ["SID", "sessionid"])

    def test_mounted_file_gets_its_own_expiry(self):
        ok, info = parse_cookies_txt(IG + "\n")
        life = cookie_lifetime(info, None)
        self.assertEqual(life["expiry_basis"], "file")
        self.assertIsNotNone(life["days"])


class TestFailures(unittest.TestCase):
    def test_youtube_bot_check_is_not_a_private_post(self):
        text = ("ERROR: [youtube] abc: Sign in to confirm you're not a bot. "
                "Use --cookies-from-browser or --cookies for the authentication.")
        self.assertEqual(classify_failure(text), "err_botcheck")
        self.assertEqual(failure_info(text).kind, "botcheck")

    def test_broken_cookie_file(self):
        self.assertEqual(classify_failure(
            "ERROR: '/data/cookies.txt' does not look like a Netscape format cookies file"),
            "err_cookies_broken")

    def test_cobalt_codes(self):
        self.assertEqual(classify_failure("error.api.content.post.private"), "err_private")
        self.assertEqual(classify_failure("error.api.content.video.region"), "err_geo")
        self.assertEqual(classify_failure("error.api.fetch.rate"), "err_rate")

    def test_messages_exist(self):
        bot = load_bot()
        for lang in ("uk", "en"):
            for key in ("err_botcheck", "err_cookies_broken", "silent_note", "ck_bad_at"):
                with self.subTest(lang=lang, key=key):
                    self.assertIn(key, bot.T[lang])


class TestCacheKey(unittest.TestCase):
    def test_raising_the_cap_changes_the_auto_key(self):
        bot = load_bot()
        before = bot._ckey(REEL, False)
        bot._settings["max_height"] = "1080"
        self.assertNotEqual(before, bot._ckey(REEL, False))


class TestPreflight(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = load_bot(YTDLP_PREFLIGHT=1)
        self.info = Path(self.bot._test_tmp) / "vbot_info_x" / "info.json"
        self.info.parent.mkdir()
        self.info.write_text("{}", encoding="utf-8")
        self.message = SimpleNamespace(reply=AsyncMock(), chat=SimpleNamespace(id=1))

    def pick(self, table):
        async def _pick(info, height, fmt):
            return table.get(height)
        return _pick

    async def test_known_too_big_rungs_are_never_downloaded(self):
        limit = self.bot.MAX_FILE_SIZE
        table = {
            720: {"format_id": "a", "size": limit * 2, "width": 720, "height": 1280,
                  "vcodec": "avc1", "acodec": "mp4a"},
            480: {"format_id": "b", "size": limit // 4, "width": 480, "height": 854,
                  "vcodec": "avc1", "acodec": "mp4a"},
        }
        with (patch.object(self.bot, "ytdlp_preflight", AsyncMock(return_value=self.info)),
              patch.object(self.bot, "ytdlp_pick", side_effect=self.pick(table)),
              patch.object(self.bot, "ytdlp_download",
                           AsyncMock(return_value=(None, "x"))) as download):
            await self.bot.try_ytdlp_send(None, self.message, REEL, [720, 480], False)
        self.assertEqual(download.await_count, 1)
        self.assertEqual(download.await_args.args[2], "b")
        self.assertFalse(self.info.parent.exists(), "the info JSON is left behind")

    async def test_same_format_is_not_fetched_twice(self):
        same = {"format_id": "a", "size": 1, "width": 360, "height": 640,
                "vcodec": "avc1", "acodec": "mp4a"}
        with (patch.object(self.bot, "ytdlp_preflight", AsyncMock(return_value=self.info)),
              patch.object(self.bot, "ytdlp_pick", AsyncMock(return_value=same)),
              patch.object(self.bot, "ytdlp_download",
                           AsyncMock(return_value=(None, "x"))) as download):
            await self.bot.try_ytdlp_send(None, self.message, REEL, [720, 480, 360], False)
        self.assertEqual(download.await_count, 1)

    async def test_silent_source_is_left_to_another_engine_without_download(self):
        silent = {"format_id": "v", "size": 1, "width": 720, "height": 1280,
                  "vcodec": "avc1", "acodec": "none"}
        self.bot._SOFT_REJECT.set(False)
        with (patch.object(self.bot, "ytdlp_preflight", AsyncMock(return_value=self.info)),
              patch.object(self.bot, "ytdlp_pick", AsyncMock(return_value=silent)),
              patch.object(self.bot, "ytdlp_download", AsyncMock()) as download):
            status, _ = await self.bot.try_ytdlp_send(None, self.message, REEL, [720, 480],
                                                     False, allow_silent=False)
        self.assertEqual(status, "fail")
        download.assert_not_awaited()
        self.assertTrue(self.bot._SOFT_REJECT.get())

    async def test_without_preflight_one_format_per_rung(self):
        self.bot._settings["ytdlp_preflight"] = "0"
        with patch.object(self.bot, "ytdlp_download",
                          AsyncMock(return_value=(None, "x"))) as download:
            await self.bot.try_ytdlp_send(None, self.message, REEL, [720, 480, 360], False)
        self.assertEqual(download.await_count, 3)


class TestDownloadRetry(unittest.IsolatedAsyncioTestCase):
    async def test_a_blip_is_retried(self):
        bot = load_bot()
        results = [None, True]

        async def once(url, path):
            return results.pop(0)

        with (patch.object(bot._downloaders, "_download_once", side_effect=once),
              patch.object(bot, "url_is_safe", AsyncMock(return_value=True)),
              patch("sdp.downloaders.asyncio.sleep", AsyncMock())):
            self.assertTrue(await bot.download_file("https://cdn/x.mp4", Path("/tmp/x")))


if __name__ == "__main__":
    unittest.main()


class TestInstagramSessionRefused(unittest.IsolatedAsyncioTestCase):
    """Live log 2026-11-03: Cobalt fetch.empty, then yt-dlp "Failed to parse
    JSON" on every rung, then a photo lookup failing the same way."""

    TEXT = ('ERROR: [Instagram] DemoTYbIPI1: Failed to parse JSON (caused by '
            'JSONDecodeError("Expecting value")); please report this issue on ...')

    def test_is_not_read_as_a_site_change(self):
        self.assertEqual(classify_failure(self.TEXT), "err_ig_blocked")
        self.assertEqual(failure_info(self.TEXT).kind, "auth_required")
        bot = load_bot()
        for lang in ("uk", "en"):
            self.assertIn("err_ig_blocked", bot.T[lang])

    async def test_unreadable_page_is_not_retried_per_rung(self):
        bot = load_bot(YTDLP_PREFLIGHT=1)

        async def fail(*args):
            bot.note_failure("ERROR: Unable to extract data")
            return None, "x"

        with (patch.object(bot, "ytdlp_preflight", AsyncMock(return_value=False)),
              patch.object(bot, "ytdlp_download", side_effect=fail) as download):
            status, _ = await bot.try_ytdlp_send(
                None, SimpleNamespace(reply=AsyncMock()), REEL, [720, 480, 360], False)
        self.assertEqual(status, "fail")
        self.assertEqual(download.await_count, 1)


class TestAnonymousRetry(unittest.IsolatedAsyncioTestCase):
    """A refused Instagram session must not block a public post."""

    async def asyncSetUp(self):
        self.bot = load_bot()
        Path(self.bot.COOKIES_FILE).write_text(IG + "\n", encoding="utf-8")

    async def test_photo_lookup_retries_without_cookies(self):
        seen = []

        async def capture(args, timeout):
            seen.append("--cookies" in args)
            if "--cookies" in args:
                raise RuntimeError("Failed to parse JSON")
            return b'{"thumbnails": [{"url": "https://cdn/x.jpg", "width": 1, "height": 1}]}', b""

        with patch.object(self.bot, "capture_process", side_effect=capture):
            photos = await self.bot.ytdlp_photos("https://www.instagram.com/p/DemoTYbIPI1/")
        self.assertEqual(photos, ["https://cdn/x.jpg"])
        self.assertEqual(seen, [True, False])

    async def test_video_retries_without_cookies_after_ig_refusal(self):
        used = []

        async def download(url, height, fmt=None, info=None):
            used.append("--cookies" in self.bot._with_auth([], url))
            if used[-1]:
                self.bot.note_failure(TestInstagramSessionRefused.TEXT)
            return None, "x"

        with patch.object(self.bot, "ytdlp_download", side_effect=download):
            await self.bot.try_ytdlp_send(None, SimpleNamespace(reply=AsyncMock()), REEL,
                                          [720], False)
        self.assertEqual(used, [True, False])
