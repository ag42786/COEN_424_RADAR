"""Browser acceptance checks. Install playwright in .test-deps; uses installed Edge.

    python -m pip install --target .test-deps playwright
    python scripts/test_web.py

All analysis responses are mocked; this script never invokes the live API.
"""

import functools
import http.server
import json
from pathlib import Path
import sys
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".test-deps"))
from playwright.sync_api import sync_playwright, expect

API = "https://p8mtldhz88.execute-api.us-east-1.amazonaws.com/prod/triage"
REPORT = """# Domain triage: `example.com`

| Field | Value |
| --- | --- |
| Risk tier | **LOW** |

## Evidence

- A useful observation.
- [Source](https://example.com)

<script>window.reportXss = true</script>
<img src="https://invalid.example/track" onerror="window.reportXss=true">
[Bad link](javascript:alert(1))
"""
DATA = {"domain": "example.com", "brand": "brand.com", "run_id": "test-run", "duration_ms": 12345, "report_markdown": REPORT}


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        handler = functools.partial(QuietHandler, directory=str(ROOT / "web"))
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(channel="msedge", headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.context = self.browser.new_context(viewport={"width": 1440, "height": 1080}, accept_downloads=True)
        self.page = self.context.new_page()
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        # Block external access even if a test forgets to mock the API.
        self.context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(self.url) else route.abort())
        self.page.goto(self.url)

    def tearDown(self):
        self.context.close()
        self.assertEqual(self.errors, [])

    def fill(self):
        self.page.locator("#domain").fill("https://example.com/path")
        self.page.locator("#brand").fill("brand.com")

    def respond(self, status=200, data=None):
        self.page.route(API, lambda route: route.fulfill(status=status, content_type="application/json", body=json.dumps(DATA if data is None else data)))

    def test_success_download_restore_and_sanitization(self):
        self.respond()
        self.fill()
        with self.page.expect_request(API) as request:
            self.page.locator("#analyze").click()
        self.assertEqual(request.value.post_data_json, {"domain": "example.com", "brand": "brand.com"})
        expect(self.page.locator("#report table")).to_be_visible()
        expect(self.page.locator("#report script, #report img, #report [onerror], #report a[href^='javascript:']")).to_have_count(0)
        self.assertIsNone(self.page.evaluate("window.reportXss"))
        with self.page.expect_download() as download:
            self.page.locator("#download").click()
        self.assertEqual(Path(download.value.path()).read_text(encoding="utf-8"), REPORT)
        self.page.reload()
        expect(self.page.locator("#report-meta")).to_contain_text("Restored from this tab")
        self.page.evaluate("window.print = () => { window.printCalled = true; }")
        self.page.locator("#print").click()
        self.assertTrue(self.page.evaluate("window.printCalled"))
        (ROOT / "artifacts").mkdir(exist_ok=True)
        self.page.screenshot(path=str(ROOT / "artifacts/report-desktop.png"), full_page=True)
        self.page.locator("#clear").click()
        self.page.reload()
        expect(self.page.locator("#empty-state")).to_be_visible()

    def test_loading_prevents_duplicate_submissions(self):
        pending = []
        self.page.route(API, lambda route: pending.append(route))
        self.fill()
        self.page.locator("#analyze").click()
        expect(self.page.locator("#analyze")).to_be_disabled()
        expect(self.page.locator("#status")).to_be_visible()
        self.page.locator("#analysis-form").dispatch_event("submit")
        self.assertEqual(len(pending), 1)
        pending[0].fulfill(status=200, content_type="application/json", body=json.dumps(DATA))
        expect(self.page.locator("#analyze")).to_be_enabled()

    def test_gateway_timeout(self):
        self.respond(504, {"message": "Endpoint request timed out"})
        self.fill()
        self.page.locator("#analyze").click()
        expect(self.page.locator("#error")).to_contain_text("No automatic retry")
        expect(self.page.locator("#analyze")).to_be_enabled()

    def test_browser_timeout_does_not_retry(self):
        pending = []
        self.page.clock.install()
        self.page.route(API, lambda route: pending.append(route))
        self.fill()
        self.page.locator("#analyze").click()
        expect(self.page.locator("#status")).to_be_visible()
        self.page.clock.fast_forward(210_001)
        expect(self.page.locator("#error")).to_contain_text("took too long")
        expect(self.page.locator("#analyze")).to_be_enabled()
        self.assertEqual(len(pending), 1)
        pending[0].abort()

    def test_storage_failure_keeps_report_and_warning(self):
        self.respond(500, {**DATA, "error": "Saving failed. Download this report."})
        self.fill()
        self.page.locator("#analyze").click()
        expect(self.page.locator("#report table")).to_be_visible()
        expect(self.page.locator("#error")).to_contain_text("Saving failed")
        self.page.reload()
        expect(self.page.locator("#error")).to_contain_text("Saving failed")

    def test_invalid_domain_and_network_failure(self):
        self.page.locator("#domain").fill("not a domain")
        self.page.locator("#brand").fill("brand.com")
        self.page.locator("#analyze").click()
        expect(self.page.locator("#error")).to_contain_text("Enter a valid")
        self.fill()
        self.page.locator("#analyze").click()
        expect(self.page.locator("#error")).to_contain_text("Could not read")

    def test_import_real_report_and_mobile_layout(self):
        real_report = next((ROOT / "reports").glob("*.md"))
        self.page.locator("#import-file").set_input_files(str(real_report))
        expect(self.page.locator("#report table")).to_be_visible()
        self.page.set_viewport_size({"width": 390, "height": 844})
        self.assertTrue(self.page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        (ROOT / "artifacts").mkdir(exist_ok=True)
        self.page.screenshot(path=str(ROOT / "artifacts/report-mobile.png"), full_page=True)
        self.page.emulate_media(media="print")
        expect(self.page.locator(".input-panel")).to_be_hidden()
        expect(self.page.locator("#report")).to_be_visible()

    def test_bad_response_and_missing_report(self):
        self.respond(200, {"message": "no report"})
        self.fill()
        self.page.locator("#analyze").click()
        expect(self.page.locator("#error")).to_contain_text("without a Markdown report")
        self.page.unroute(API)
        self.page.route(API, lambda route: route.fulfill(status=502, content_type="text/html", body="<html>Bad gateway</html>"))
        self.page.locator("#analyze").click()
        expect(self.page.locator("#error")).to_contain_text("HTTP 502")


if __name__ == "__main__":
    unittest.main(verbosity=2)
