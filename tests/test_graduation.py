from __future__ import annotations

import unittest
from types import SimpleNamespace

from applyd.graduation import graduation_mismatch

PROFILE = {"expected_grad_date": "2027-04"}


def blocks(text: str, title: str = "") -> bool:
    return graduation_mismatch(SimpleNamespace(title=title, description=text), PROFILE) is not None


class GraduationWindowTests(unittest.TestCase):
    def test_blocks_cohorts_that_exclude_the_graduation(self) -> None:
        for text in (
            "Must be planning on graduating in 2028. This should be your final internship.",
            "A 2025 or 2026 graduate with or pursuing a B.S.",
            "Must be graduating August 2026 or prior.",
            "Graduating December 2027 or later.",
            "Graduation date no later than December 2026.",
            "Must be graduating in 2026 or before.",
        ):
            self.assertTrue(blocks(text), text)

    def test_keeps_windows_that_include_the_graduation(self) -> None:
        for text in (
            "Must be graduating August 2027 or prior.",
            "Open to students graduating by June 2027.",
            "Must graduate before Summer 2028.",
            "Graduating between December 2026 and June 2027.",
            "Graduating in December 2026 or May/June 2027.",
            "graduating by December 2026 or Summer 2027",
            "an expected graduation date in 2027 OR a recent graduate with a graduation date from Spring 2025 to Fall 2026.",
        ):
            self.assertFalse(blocks(text), text)
        self.assertFalse(blocks("", title="Software Engineer I (Graduation Date: Fall 2026 - Spring 2027)"))

    def test_ignores_non_graduation_years_and_soft_wording(self) -> None:
        for text in (
            "Enterprise Tech 30 Class of 2026.",
            "Our Graduate Trader Training cohort begins on 6th September 2027.",
            "We need new graduate engineers available to start between winter of 2026 and summer 2026.",
            "Ideally graduating in 2026.",
            "BS in EE or equivalent hands-on experience OR a student expected to graduate in 2026.",
            "Graduated within the last 12 months.",
            "FULL-TIME ROLE STARTING IN JUNE OR SEPTEMBER 2027 DEPENDING ON GRADUATION DATES.",
            "Candidates who graduated in May 2026 will also be considered.",
        ):
            self.assertFalse(blocks(text), text)

    def test_no_profile_graduation_never_blocks(self) -> None:
        job = SimpleNamespace(title="", description="Graduating in 2028.")
        self.assertIsNone(graduation_mismatch(job, {}))




class LeverListsTests(unittest.TestCase):
    def test_reads_requirements_from_raw_lever_lists(self) -> None:
        job = SimpleNamespace(title="SWE Intern", description="About the company.", raw={
            "lists": [{"text": "What We Value", "content": "<li>Must be planning on graduating in 2028.</li>"}]})
        self.assertIsNotNone(graduation_mismatch(job, PROFILE))


if __name__ == "__main__":
    unittest.main()
