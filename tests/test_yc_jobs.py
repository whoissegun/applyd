from __future__ import annotations

import html
import json
import unittest
from datetime import date, datetime, timezone

from applyd.commands.discover import _yc_fits
from applyd.discovery.aggregators.yc_jobs import (
    Posting,
    job_from_props,
    min_years,
    page_props,
    parse_sitemap,
)

SITEMAP = (
    "<url><loc>https://www.ycombinator.com/jobs/role/finance/austin</loc><lastmod>2026-12-02</lastmod></url>"
    "<url><loc>https://www.ycombinator.com/companies/acme/jobs/AbC12x9-software-engineer-new-grad</loc>"
    "<lastmod>2026-11-20</lastmod></url>"
    "<url><loc>https://www.ycombinator.com/companies/acme/jobs/AbC12x9-software-engineer-new-grad</loc>"
    "<lastmod>2026-11-20</lastmod></url>"
)

PROPS = {
    "company": {"slug": "acme", "name": "Acme", "website": "https://acme.example", "batch_name": "W25"},
    "job": {
        "id": "1", "title": "Software Engineer  (New Grad) ", "location": "San Francisco, CA, US / Remote (US)",
        "type": "Full-time", "minExperience": "Any (new grads ok)", "visa": "Will sponsor",
        "minSchoolYear": None, "salaryRange": "$120K - $150K", "description": "## Role\n\nBuild things.",
    },
}

PROFILE = {
    "years_professional_experience": 1.4,
    "work_authorization": {"US": {"authorized": False, "requires_sponsorship": True}},
    "employment_preferences": {"allowed_countries": ["CA", "US"]},
}


def _job(**overrides):
    props = json.loads(json.dumps(PROPS))
    props["job"].update(overrides)
    posting = Posting("acme", "AbC12x9", "software-engineer-new-grad", date(2026, 11, 20))
    return job_from_props(posting, props, datetime(2026, 12, 1, tzinfo=timezone.utc))


class YcJobsTests(unittest.TestCase):
    def test_parses_job_urls_once_and_skips_other_pages(self) -> None:
        postings = parse_sitemap(SITEMAP)
        self.assertEqual(len(postings), 1)
        self.assertEqual(postings[0].slug_title, "software engineer new grad")
        self.assertEqual(postings[0].lastmod, date(2026, 11, 20))

    def test_reads_embedded_page_data(self) -> None:
        page = f'<div data-page="{html.escape(json.dumps({"props": PROPS}))}"></div>'
        self.assertEqual(page_props(page)["company"]["name"], "Acme")

    def test_min_years(self) -> None:
        self.assertEqual(min_years("Any (new grads ok)"), 0)
        self.assertEqual(min_years("3+ years"), 3)
        self.assertIsNone(min_years(""))

    def test_builds_job_with_structured_header(self) -> None:
        job = _job()
        self.assertEqual(job.id, "yc:AbC12x9")
        self.assertEqual(job.title, "Software Engineer (New Grad)")
        self.assertEqual(job.locations, ["San Francisco, CA, US", "Remote (US)"])
        self.assertTrue(job.remote)
        self.assertIn("Visa: Will sponsor", job.description)
        self.assertIn("Minimum experience: Any (new grads ok)", job.description)
        self.assertTrue(job.description.endswith("Build things."))

    def test_country_codes_do_not_read_as_us_states(self) -> None:
        from applyd.discovery.aggregators.yc_jobs import normalize_location
        from applyd.locations import location_countries

        cases = {
            "Delhi, DL, IN": {"OTHER"},
            "Milan, MI, IT": {"OTHER"},
            "Calgary, AB, CA": {"CA"},
            "Austin, TX, US": {"US"},
            "Remote (CA, US; FR; GB)": {"US", "OTHER"},
            "Remote (CA)": {"CA"},
            "Remote (IN)": {"OTHER"},
            "San Francisco, CA": {"US"},
            "Seattle, WA": {"US"},
            "DL, IN": {"OTHER"},
            "Remote (CA, US; MX; CO)": {"US", "OTHER"},
        }
        for raw, expected in cases.items():
            self.assertEqual(location_countries([normalize_location(raw)]), expected, raw)
        self.assertEqual(normalize_location("Delhi, DL, IN"), "Delhi, country IN")
        self.assertEqual(normalize_location("Remote"), "Remote")

    def test_fit_rules(self) -> None:
        self.assertTrue(_yc_fits(_job(), PROFILE))
        self.assertFalse(_yc_fits(_job(minExperience="3+ years"), PROFILE))
        self.assertTrue(_yc_fits(_job(minExperience="1+ years"), PROFILE))
        us_only = _job(visa="US citizen/visa only", location="New York, NY, US")
        self.assertFalse(_yc_fits(us_only, PROFILE))
        with_canada = _job(visa="US citizen/visa only", location="New York, NY, US / Toronto, ON, CA")
        self.assertTrue(_yc_fits(with_canada, PROFILE))
        self.assertFalse(_yc_fits(_job(location="London, ENG, GB"), PROFILE))
        self.assertFalse(_yc_fits(_job(location="Delhi, DL, IN"), PROFILE))


    def test_backs_off_then_stops_when_still_rate_limited(self) -> None:
        import httpx
        from applyd.discovery.aggregators.yc_jobs import fetch_jobs

        page = f'<div data-page="{html.escape(json.dumps({"props": PROPS}))}"></div>'
        calls = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request.url.path)
            if "first" in request.url.path and len(calls) == 1:
                return httpx.Response(429)
            if "second" in request.url.path:
                return httpx.Response(429)
            return httpx.Response(200, text=page)

        postings = [Posting("acme", f"Id{i}", name, date(2026, 11, 20))
                    for i, name in enumerate(["first", "second", "third"])]
        waits: list[float] = []
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            jobs, errors = fetch_jobs(client, postings, backoff=(5.0,), sleep=waits.append)
        self.assertEqual([job.id for job in jobs], ["yc:Id0"])
        self.assertIn("stopped early", errors[0])
        self.assertNotIn("/companies/acme/jobs/Id2-third", calls)
        self.assertEqual(waits.count(5.0), 2)


if __name__ == "__main__":
    unittest.main()


class YcVisaEligibilityTests(unittest.TestCase):
    def _evaluate(self, location: str, visa: str):
        from applyd.eligibility import evaluate_job
        profile = {
            "work_authorization": {"US": {"authorized": False, "requires_sponsorship": True},
                                   "CA": {"authorized": True, "requires_sponsorship": False}},
        }
        return evaluate_job(_job(location=location, visa=visa), {}, profile)

    def test_us_only_visa_blocks_when_no_canadian_office(self) -> None:
        result = self._evaluate("San Francisco, CA, US / Singapore, SG", "US citizen/visa only")
        self.assertIn("sponsorship_unavailable", [r["code"] for r in result.reasons])

    def test_canadian_office_keeps_posting_open(self) -> None:
        result = self._evaluate("San Francisco, CA, US / Toronto, ON, CA", "US citizen/visa only")
        self.assertNotIn("sponsorship_unavailable", [r["code"] for r in result.reasons])
