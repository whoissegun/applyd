from __future__ import annotations

import unittest

from applyd.locations import country_allowed, location_countries

PROFILE = {"employment_preferences": {"allowed_countries": ["CA", "US"]}}


class LocationCountryTests(unittest.TestCase):
    def test_recognises_us_and_canada(self) -> None:
        self.assertEqual(location_countries(["San Francisco, CA | New York City, NY"]), {"US"})
        self.assertEqual(location_countries(["Toronto, ON, Canada"]), {"CA"})
        self.assertEqual(location_countries(["London, ON"]), {"CA"})
        self.assertEqual(location_countries(["Remote, AMER"]), {"US", "CA"})

    def test_foreign_places_are_other(self) -> None:
        for place in ("Seoul, Korea", "Bengaluru", "London, UK", "Vienna, Austria"):
            self.assertEqual(location_countries([place]), {"OTHER"}, place)

    def test_placeless_locations_are_unknown(self) -> None:
        for place in ("Remote", "N/A", "Remote - Multiple Locations", "Worldwide"):
            self.assertIsNone(location_countries([place]), place)

    def test_allowed_when_any_listed_location_is_allowed(self) -> None:
        self.assertTrue(country_allowed(["London, UK", "New York, NY"], PROFILE)[0])
        self.assertFalse(country_allowed(["Seoul, Korea"], PROFILE)[0])
        self.assertTrue(country_allowed(["Remote"], PROFILE)[0])

    def test_no_rule_allows_everything(self) -> None:
        self.assertTrue(country_allowed(["Seoul, Korea"], {})[0])


if __name__ == "__main__":
    unittest.main()


class TitleDegreeTrackTests(unittest.TestCase):
    def _job(self, title):
        from datetime import datetime, timezone
        from applyd.models import Job
        now = datetime.now(timezone.utc)
        return Job(id="x", source="t", external_id="x", company="C", title=title,
                   url="https://example.com", first_seen_at=now, last_seen_at=now)

    def test_postgraduate_track_titles_are_excluded(self) -> None:
        from applyd.eligibility import academic_policy_reasons
        profile = {"preferences": {"excluded_required_education": ["masters", "doctorate"]}}
        for title, level in (("Machine Learning Intern (PhD) - Summer 2027", "doctorate"),
                             ("Machine Learning Intern (Masters) - Summer 2027", "masters")):
            reasons = academic_policy_reasons(self._job(title), {}, profile)
            self.assertEqual([r["job_value"] for r in reasons], [level], title)
        for title in ("Software Engineer Intern (BS/MS)", "Scrum Master", "Software Engineer, Intern"):
            self.assertEqual(academic_policy_reasons(self._job(title), {}, profile), [], title)
