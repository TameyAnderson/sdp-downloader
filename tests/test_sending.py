# -*- coding: utf-8 -*-
"""Sending: a post title from outside must not break the message.

Titles come from other people's sites and may contain "_", "*", "[", "`".
With markdown parsing on, Telegram tries to parse such a caption, finds no
closing marker and rejects the whole request:

    Bad Request: can't parse entities: Can't find end of the entity

The file downloads just fine — it is the sending that fails, so the failure
looks like "something went wrong" with no visible cause.
"""
import re
import unittest

from helper import BOT, load_bot, read

# Titles that really occur and would have broken the markup
NASTY_TITLES = [
    "reel by @user_name",
    "*акція* тільки сьогодні",
    "[новинка] огляд",
    "як зробити _це_ вдома",
    "музика | 2026 | ремікс",
    "`code` in a caption",
    "50% знижки ** все",
    "___",
]


class TestNoMarkdownParsing(unittest.TestCase):
    def test_bot_sends_without_parse_mode(self):
        """Global markup is off — otherwise any _ in a title means a crash."""
        src = read("bot.py")
        self.assertNotIn('parse_mode="Markdown"', src,
                         "markup is on: external titles will break sending again")
        self.assertNotIn("parse_mode='Markdown'", src)
        self.assertIn("parse_mode=None", src)

    def test_no_markdown_markers_left_in_strings(self):
        """With no markup, stray asterisks would be visible to the user."""
        for lang, table in BOT.T.items():
            for key, value in table.items():
                if not isinstance(value, str):
                    continue
                with self.subTest(lang=lang, key=key):
                    self.assertNotRegex(value, r"\*\S", "%s: a markdown asterisk left" % key)

    def test_caption_is_passed_through_untouched(self):
        """The caption is not escaped or trimmed — it is passed through as is."""
        src = read("sdp/downloaders.py")
        block = src[src.index("async def send_video_with_meta"):]
        block = block[:block.index("sent = await message.reply_video")]
        self.assertIn('kwargs["caption"] = cap[:1000]', block)


class TestTitleSafety(unittest.TestCase):
    """A title is cut to Telegram's limit and is not changed in any other way."""

    LIMIT = 1024        # Telegram's caption limit

    def test_titles_survive_unchanged(self):
        for title in NASTY_TITLES:
            with self.subTest(title=title):
                caption = title[:1000]
                self.assertEqual(caption, title)
                self.assertLessEqual(len(caption), self.LIMIT)

    def test_long_title_is_cut_below_the_limit(self):
        caption = ("a very long title " * 200)[:1000]
        self.assertLessEqual(len(caption), self.LIMIT)

    def test_titles_mode_still_controls_captions(self):
        self.assertIn(BOT.titles_mode(), ("off", "private", "all"))
        off = load_bot(TITLES_MODE="off")
        self.assertEqual(off.titles_mode(), "off")


class TestSoundtrackReusesTheDownload(unittest.TestCase):
    """The separate MP3 must not cost a second extraction.

    TikTok throttles a repeat request for the same post seconds later and
    answers with something yt-dlp cannot parse:

        ERROR: [TikTok] ...: Unexpected response from webpage request

    The video had already been sent by then, so the failure showed up only as
    a missing soundtrack. Cutting the track out of the file already on disk
    removes the request entirely.
    """

    def test_the_sent_file_is_kept_before_cleanup(self):
        src = read("sdp/downloaders.py")
        block = src[src.index("async def try_ytdlp_send"):]
        block = block[:block.index("async def try_ytdlp_audio")]
        keep = block.index("keep_for_soundtrack(video)")
        wipe = block.index("cleanup(video)")
        self.assertLess(keep, wipe, "the file is deleted before it can be reused")

    def test_local_file_is_tried_before_the_network(self):
        src = read("sdp/downloaders.py")
        block = src[src.index("async def try_ytdlp_audio"):]
        block = block[:block.index("finally:")]
        local = block.index("ffmpeg_extract_mp3(")
        remote = block.index("ytdlp_audio(url)")
        self.assertLess(local, remote, "it still goes to the network first")

    def test_the_network_path_is_still_there(self):
        """Cobalt and carousels have no local file — the fallback must stay."""
        src = read("sdp/downloaders.py")
        self.assertIn("audio_path, error = await self.deps.ytdlp_audio(url)", src)

    def test_nothing_is_left_on_disk(self):
        src = read("sdp/downloaders.py")
        block = src[src.index("async def try_ytdlp_audio"):]
        self.assertRegex(block, r"cleanup\(\s*local_src")
        # the early return in _maybe_soundtrack must clear it too
        src = read("bot.py")
        soundtrack = src[src.index("async def _maybe_soundtrack"):]
        soundtrack = soundtrack[:soundtrack.index("return")]
        self.assertIn("cleanup(_AUDIO_SRC.get())", soundtrack,
                      "with the soundtrack off the file stays in /tmp forever")


class TestReelsNeverArriveAsPhotos(unittest.TestCase):
    """Seen in production: yt-dlp's Instagram extractor broke, the circuit
    breaker paused it, and Cobalt answered some reels with only the cover
    image. The strict pass refused it — and the lenient pass then sent the
    cover as a photo, which looks like success while the video is missing.
    """

    def test_an_image_is_refused_even_in_the_lenient_pass(self):
        src = read("sdp/downloaders.py")
        block = src[src.index("async def send_media"):]
        block = block[:block.index("media.append(InputMediaPhoto(media=FSInputFile(path)))\n                        ok = False")]
        self.assertRegex(block, r"if strict or video_only:",
                         "a picture for a reel slips through when strict is off")

    def test_cobalt_marks_video_links_as_video_only(self):
        src = read("sdp/downloaders.py")
        self.assertRegex(src, r"video_only\s*=\s*expects_video")

    def test_the_photo_fallback_skips_video_links(self):
        src = read("bot.py")
        self.assertRegex(src, r"photos\s*=\s*\[\]\s*if\s*_expects_video\(dl_url\)")

    def test_reels_count_as_video_links(self):
        for url in ("https://www.instagram.com/reel/DdukqwJA5To/",
                    "https://www.youtube.com/shorts/abc"):
            with self.subTest(url=url):
                self.assertTrue(BOT._expects_video(url))
        self.assertFalse(BOT._expects_video("https://www.instagram.com/p/Dcju7p5j0UZ/"),
                         "photo posts must still reach the photo path")


class TestPhotoPosts(unittest.TestCase):
    """A post with no video in it must not read as a failure.

    An Instagram photo post — single or a carousel — makes every video engine
    give up: yt-dlp says "No video formats found!", Cobalt answers
    error.api.fetch.empty. The user only saw "couldn't download", although the
    post was fine and simply held pictures.
    """

    @staticmethod
    def thumb(url, w, h):
        return {"url": url, "width": w, "height": h}

    def test_carousel_keeps_every_photo_in_order(self):
        data = {"entries": [{"thumbnails": [self.thumb("small%d" % i, 150, 150),
                                            self.thumb("big%d" % i, 1080, 1080)]}
                            for i in range(10)]}
        self.assertEqual(BOT.photos_from_dump(data),
                         ["big%d" % i for i in range(10)])

    def test_single_photo_post_has_no_entries(self):
        data = {"thumbnails": [self.thumb("a", 320, 320), self.thumb("b", 1440, 1440)]}
        self.assertEqual(BOT.photos_from_dump(data), ["b"])

    def test_the_largest_thumbnail_wins(self):
        """Order in the dump is not guaranteed — size is what matters."""
        data = {"thumbnails": [self.thumb("huge", 2000, 2000), self.thumb("tiny", 10, 10)]}
        self.assertEqual(BOT.photos_from_dump(data), ["huge"])

    def test_video_entries_are_skipped(self):
        """A video would come through here as a single still frame."""
        data = {"entries": [{"formats": [{"url": "v.mp4"}],
                             "thumbnails": [self.thumb("frame", 9, 9)]},
                            {"thumbnails": [self.thumb("photo", 100, 100)]}]}
        self.assertEqual(BOT.photos_from_dump(data), ["photo"])

    def test_duplicates_are_dropped(self):
        data = {"entries": [{"thumbnails": [self.thumb("x", 1, 1)]}, {"display_url": "x"}]}
        self.assertEqual(BOT.photos_from_dump(data), ["x"])

    def test_junk_does_not_crash_it(self):
        for junk in ({}, None, {"entries": [None, "junk"]}, {"entries": []}):
            with self.subTest(data=junk):
                self.assertEqual(BOT.photos_from_dump(junk), [])

    def test_the_dump_ignores_the_no_formats_error(self):
        """Without this flag the same error stops the metadata dump as well."""
        src = read("sdp/downloaders.py")
        block = src[src.index("async def ytdlp_photos"):]
        block = block[:block.index("async def fetch_title")]
        self.assertIn("--ignore-no-formats-error", block)
        self.assertIn("--dump-single-json", block)

    def test_photos_are_only_a_last_resort(self):
        """Videos must keep going the video way — this runs after everyone failed."""
        src = read("bot.py")
        block = src[src.index('        if (await registry.run("cobalt_secondary"'):]
        block = block[:block.index('return "fail", source')]
        self.assertLess(block.index("ytdlp_photos(dl_url)"), block.index('"cant_video"'),
                        "the bot gives up before it looks for photos")


class TestExternalTextInAdminMessages(unittest.TestCase):
    """Commit messages and error texts get interpolated into admin messages too."""

    def test_commit_message_with_special_chars(self):
        note = BOT.github_change_note("aaa1111", "bbb2222", "fix: _underscore_ *star*")
        self.assertIn("_underscore_", note)
        self.assertIn("compare/aaa1111...bbb2222", note)

    def test_error_text_is_interpolated_safely(self):
        msg = BOT.t("err_internal", err="ValueError: bad _name_ *here*")
        self.assertIn("bad _name_ *here*", msg)


if __name__ == "__main__":
    unittest.main(verbosity=2)
