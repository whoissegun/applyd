from __future__ import annotations

import unittest

from applyd.discovery.ats.lever import lever_description


class LeverDescriptionTests(unittest.TestCase):
    def test_keeps_requirement_lists_and_closing_section(self) -> None:
        entry = {
            "descriptionPlain": "We build databases.",
            "lists": [
                {"text": "What you'll need", "content": "<li>3+ years of Go</li><li>Active TS/SCI &amp; polygraph</li>"},
                {"text": "Empty", "content": ""},
            ],
            "additionalPlain": "Salary: $100k-$120k.",
        }
        text = lever_description(entry)
        self.assertIn("We build databases.", text)
        self.assertIn("What you'll need\n- 3+ years of Go\n- Active TS/SCI & polygraph", text)
        self.assertNotIn("Empty", text)
        self.assertTrue(text.endswith("Salary: $100k-$120k."))

    def test_falls_back_to_html_fields(self) -> None:
        entry = {"description": "<p>Intro&nbsp;here</p>", "additional": "<div>Benefits</div>"}
        self.assertEqual(lever_description(entry), "Intro\xa0here\n\nBenefits")


if __name__ == "__main__":
    unittest.main()
