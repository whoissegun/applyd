"""YC sign-up deep links apply in one step; they must never be plain clicks."""
from __future__ import annotations

import unittest

from applyd.apply.tools import _is_submit_control, click
from applyd.discovery.aggregators.yc_jobs import waas_job_url

PAGE = """
<a data-applyd-ref="r1" href="https://account.example.test/authenticate?continue=https%3A%2F%2Fwww.workatastartup.com%2Fapplication%3Fsignup_job_id%3D123">Apply to role &rsaquo;</a>
<a data-applyd-ref="r2" href="/companies/example">Example Co</a>
<a data-applyd-ref="r3" class="company-action">Apply</a>
<button data-applyd-ref="r4">Send</button>
"""


class WaasJobUrlTests(unittest.TestCase):
    def test_encoded_and_plain_signup_ids(self) -> None:
        encoded = {"applyUrl": "https://account.example.test/authenticate?continue=x%3Fsignup_job_id%3D4567&y=1"}
        plain = {"applyUrl": "https://www.workatastartup.com/application?signup_job_id=89"}
        self.assertEqual(waas_job_url(encoded), "https://www.workatastartup.com/jobs/4567")
        self.assertEqual(waas_job_url(plain), "https://www.workatastartup.com/jobs/89")
        self.assertIsNone(waas_job_url({}))


class OneStepApplyLinkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from playwright.sync_api import sync_playwright
            cls._pw = sync_playwright().start()
            cls._browser = cls._pw.chromium.launch(channel="chrome", headless=True)
        except Exception as exc:  # pragma: no cover - environment without Chrome
            raise unittest.SkipTest(f"Chrome unavailable: {exc}")
        cls.page = cls._browser.new_page()
        cls.page.set_content(PAGE)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._browser.close()
        cls._pw.stop()

    def test_signup_deep_link_is_a_submission(self) -> None:
        self.assertTrue(_is_submit_control(self.page, "r1"))
        self.assertIn("submit tool", click(self.page, "r1"))

    def test_ordinary_links_and_dialog_opener_are_clickable(self) -> None:
        self.assertFalse(_is_submit_control(self.page, "r2"))
        self.assertFalse(_is_submit_control(self.page, "r3"))

    def test_send_button_stays_a_submission(self) -> None:
        self.assertTrue(_is_submit_control(self.page, "r4"))


if __name__ == "__main__":
    unittest.main()


class ScriptLinkSnapshotTests(unittest.TestCase):
    def test_hrefless_pointer_link_is_listed(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
            pw = sync_playwright().start()
            browser = pw.chromium.launch(channel="chrome", headless=True)
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"Chrome unavailable: {exc}")
        try:
            from applyd.apply.tools import snapshot
            page = browser.new_page()
            page.set_content(
                '<a style="cursor:pointer" onclick="1">Apply</a>'
                '<a>Plain text anchor</a>'
            )
            out = snapshot(page)
            self.assertIn("'Apply'", out)
            self.assertNotIn("Plain text anchor", out)
        finally:
            browser.close()
            pw.stop()


WAAS_DIALOG = """
<div role="dialog">
  <div><label for="apply-message">Your message</label>
    <textarea id="apply-message" aria-describedby="apply-message-hint"></textarea>
    <p id="apply-message-hint">Please write at least 50 characters.</p></div>
  <div><p>Are you located in Exampleville? This is an in-person/hybrid role *</p>
    <div><label><input type="radio" name="custom_q_1">Yes</label>
         <label><input type="radio" name="custom_q_1">No</label></div></div>
  <button type="button">Close</button><button type="button" disabled>Send</button>
</div>
"""


class WaasDialogSnapshotTests(unittest.TestCase):
    def test_message_required_and_radio_question_recovered(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
            pw = sync_playwright().start()
            browser = pw.chromium.launch(channel="chrome", headless=True)
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"Chrome unavailable: {exc}")
        try:
            from applyd.apply.tools import snapshot
            page = browser.new_page()
            page.set_content(WAAS_DIALOG)
            out = snapshot(page)
            self.assertIn("[textarea/textarea *] 'Your message'", out)
            self.assertIn("Are you located in Exampleville?", out)
            self.assertIn("— No", out)
        finally:
            browser.close()
            pw.stop()


TEMPLATE = {
    "greeting": "hey {first_name}!",
    "fallback_greeting": "hey!",
    "body": "i'm a test candidate. {company_line} would love to chat.",
    "company_line": "when i saw what you're building at {company} ({one_liner}), i knew i wanted to be part of it.",
    "fallback_company_line": "i think what you're building at {company} is really cool.",
}


class FounderMessageTests(unittest.TestCase):
    def test_renders_only_founder_company_and_one_liner(self) -> None:
        from applyd.discovery.aggregators.yc_jobs import founder_message
        raw = {"companyName": "Acme", "companyOneLiner": "Rockets for everyone…",
               "hiringManager": {"first_name": "Pat"}}
        self.assertEqual(
            founder_message(TEMPLATE, raw),
            "hey Pat!\n\ni'm a test candidate. when i saw what you're building at Acme "
            "(rockets for everyone), i knew i wanted to be part of it. would love to chat.")

    def test_fallbacks_and_missing_template(self) -> None:
        from applyd.discovery.aggregators.yc_jobs import founder_message
        self.assertEqual(
            founder_message(TEMPLATE, {"companyName": "Acme"}),
            "hey!\n\ni'm a test candidate. i think what you're building at Acme is really cool. would love to chat.")
        self.assertIsNone(founder_message(None, {"companyName": "Acme"}))

    def test_fill_uses_fixed_message_on_waas_only(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
            pw = sync_playwright().start()
            browser = pw.chromium.launch(channel="chrome", headless=True)
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"Chrome unavailable: {exc}")
        try:
            from applyd.apply.tools import _grounded_fill_value
            page = browser.new_page()
            page.set_content(WAAS_DIALOG)
            page.eval_on_selector("textarea", "e => e.setAttribute('data-applyd-ref', 'm1')")
            profile = {"_fixed_waas_message": "hey Pat! fixed text"}
            value, _ = _grounded_fill_value(page, "m1", "model wrote this", profile)
            self.assertEqual(value, "model wrote this")  # not on workatastartup.com
            page.route("https://www.workatastartup.com/jobs/1",
                       lambda route: route.fulfill(body=WAAS_DIALOG, content_type="text/html"))
            page.goto("https://www.workatastartup.com/jobs/1")
            page.eval_on_selector("textarea", "e => e.setAttribute('data-applyd-ref', 'm1')")
            value, _ = _grounded_fill_value(page, "m1", "model wrote this", profile)
            self.assertEqual(value, "hey Pat! fixed text")
        finally:
            browser.close()
            pw.stop()
