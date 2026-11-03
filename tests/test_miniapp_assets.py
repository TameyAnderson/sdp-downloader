"""The component bundle is public; no other app files may be served."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from aiohttp.test_utils import TestClient, TestServer

from helper import load_bot, read


class TestMiniAppAssets(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "index.html").write_text("<h1>Mini App</h1>", encoding="utf-8")
        (self.root / "static").mkdir()
        (self.root / "static" / "material.js").write_text("/* test asset */", encoding="utf-8")
        self.bot = load_bot(WEBAPP_ENABLED=1, INDEX_HTML_PATH=self.root / "index.html")
        # Capture the real aiohttp application without binding its production port.
        with patch.object(self.bot.web, "AppRunner") as runner, patch.object(self.bot.web, "TCPSite") as site:
            runner.return_value.setup = AsyncMock()
            site.return_value.start = AsyncMock()
            await self.bot.start_web_server(None)
            app = runner.call_args.args[0]
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.tmp.cleanup()

    async def test_bundle_is_public_and_revalidated(self):
        response = await self.client.get("/assets/material.js")
        self.assertEqual(response.status, 200)
        self.assertEqual(await response.text(), "/* test asset */")
        self.assertEqual(response.headers["Content-Type"], "application/javascript")
        self.assertEqual(response.headers["Cache-Control"], "no-cache")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")

    async def test_bundle_is_gzipped_and_revalidated_with_etag(self):
        response = await self.client.get("/assets/material.js",
                                         headers={"Accept-Encoding": "gzip"})
        self.assertEqual(response.headers.get("Content-Encoding"), "gzip")
        etag = response.headers["ETag"]
        again = await self.client.get("/assets/material.js", headers={"If-None-Match": etag})
        self.assertEqual(again.status, 304)

    async def test_page_has_a_csp_that_allows_its_own_launcher(self):
        import base64
        import hashlib
        script = "console.log(1)"
        (self.root / "index.html").write_text("<script>%s</script>" % script, encoding="utf-8")
        response = await self.client.get("/")
        csp = response.headers["Content-Security-Policy"]
        digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
        self.assertIn("'sha256-%s'" % digest, csp)
        self.assertNotIn("'unsafe-inline'", csp.split("script-src", 1)[1].split(";", 1)[0])
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")

    async def test_ready_reports_dependencies(self):
        with patch.object(self.bot, "probe_http", AsyncMock(return_value=False)):
            response = await self.client.get("/ready")
        body = await response.json()
        self.assertIn("ffmpeg", body["checks"])
        self.assertEqual(response.status, 503)

    async def test_no_directory_or_secret_access(self):
        for target in ("/assets/", "/assets/bot.py", "/assets/.env", "/assets/static/material.js"):
            with self.subTest(target=target):
                response = await self.client.get(target)
                self.assertEqual(response.status, 404)

    async def test_missing_build_is_404(self):
        (self.root / "static" / "material.js").unlink()
        response = await self.client.get("/assets/material.js")
        self.assertEqual(response.status, 404)

    async def test_api_still_requires_telegram_auth(self):
        response = await self.client.post("/api/download", json={"url": "https://youtu.be/test"})
        self.assertEqual(response.status, 403)


class TestMiniAppBuild(unittest.TestCase):
    def test_docker_builds_and_copies_components(self):
        dockerfile = read("Dockerfile")
        self.assertIn("FROM node:22-slim AS miniapp", dockerfile)
        self.assertIn("RUN npm ci", dockerfile)
        self.assertIn("RUN npm run build", dockerfile)
        self.assertIn("COPY --from=miniapp /build/static ./static", dockerfile)
        self.assertRegex(read("index.html"), r'localPreview\s*\?\s*"\./static/material.js"\s*:\s*"/assets/material.js"')


if __name__ == "__main__":
    unittest.main()
