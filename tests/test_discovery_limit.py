from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from applyd.commands.discover import (
    _attach_retrieval_route,
    _freshest_within_limit,
    _supported_jobs,
)
from applyd.commands.match import _default_rankable_job
from applyd.models import Job


def _job(index: int, posted_at: datetime | None) -> Job:
    now = datetime.now(timezone.utc)
    return Job(
        id=str(index), source="test", external_id=str(index), company="Example",
        title=f"Engineer {index}", url=f"https://example.com/{index}",
        posted_at=posted_at, first_seen_at=now, last_seen_at=now,
    )


class DiscoveryLimitTests(unittest.TestCase):
    def test_new_only_limit_skips_existing_freshest_records(self) -> None:
        now = datetime.now(timezone.utc)
        jobs = [_job(1, now), _job(2, now - timedelta(days=1)),
                _job(3, now - timedelta(days=2))]
        kept = _freshest_within_limit(jobs, written=0, limit=1, existing_ids={"1"})
        self.assertEqual(["2"], [job.id for job in kept])

    def test_branded_greenhouse_url_gets_canonical_retrieval_route(self) -> None:
        item = _job(1, datetime.now(timezone.utc))
        item.external_id = "12345"
        item.url = "https://example.com/careers?gh_jid=12345"
        _attach_retrieval_route(item, "greenhouse", "example")
        self.assertEqual(
            item.raw["_applyd_retrieval_url"],
            "https://boards.greenhouse.io/example/jobs/12345",
        )

    def test_supported_filter_rejects_workday_and_keeps_greenhouse(self) -> None:
        now = datetime.now(timezone.utc)
        greenhouse = _job(1, now)
        greenhouse.url = "https://boards.greenhouse.io/example/jobs/123"
        workday = _job(2, now)
        workday.url = "https://example.wd5.myworkdayjobs.com/jobs/job/abc"
        kept, skipped = _supported_jobs([workday, greenhouse])
        self.assertEqual([job.id for job in kept], ["1"])
        self.assertEqual(skipped, 1)

    def test_smartrecruiters_is_not_ingested_or_ranked_by_default(self) -> None:
        now = datetime.now(timezone.utc)
        smart = _job(1, now)
        smart.url = "https://jobs.smartrecruiters.com/example/123-engineer"
        kept, skipped = _supported_jobs([smart])
        self.assertEqual(kept, [])
        self.assertEqual(skipped, 1)
        self.assertFalse(_default_rankable_job(smart))

        opted_in, skipped = _supported_jobs(
            [smart], include_default_excluded=True
        )
        self.assertEqual([job.id for job in opted_in], ["1"])
        self.assertEqual(skipped, 0)

    def test_keeps_freshest_jobs_within_remaining_global_limit(self) -> None:
        now = datetime.now(timezone.utc)
        jobs = [
            _job(1, now - timedelta(days=3)),
            _job(2, now),
            _job(3, now - timedelta(days=1)),
            _job(4, None),
        ]
        kept = _freshest_within_limit(jobs, written=1, limit=3)
        self.assertEqual([job.id for job in kept], ["2", "3"])

    def test_zero_limit_is_unlimited_but_still_freshness_sorted(self) -> None:
        now = datetime.now(timezone.utc)
        jobs = [_job(1, None), _job(2, now)]
        self.assertEqual(
            [job.id for job in _freshest_within_limit(jobs, written=0, limit=0)],
            ["2", "1"],
        )




class DiscoveryFitTests(unittest.TestCase):
    PROFILE = {
        "preferences": {"exclude_title_patterns": [r"^(?:senior|staff)\b"]},
        "employment_preferences": {"excluded_companies": ["Excludedco"]},
    }

    def test_excluded_titles_and_companies_do_not_consume_cap(self) -> None:
        now = datetime.now(timezone.utc)
        senior = _job(1, now)
        senior.title = "Senior Software Engineer"
        blocked = _job(2, now)
        blocked.company = "Excludedco"
        fine = _job(3, now - timedelta(days=3))
        kept = _freshest_within_limit(
            [senior, blocked, fine], written=0, limit=1, profile=self.PROFILE,
        )
        self.assertEqual(["3"], [job.id for job in kept])

    def test_early_career_titles_rank_before_fresher_generic_titles(self) -> None:
        now = datetime.now(timezone.utc)
        generic = _job(1, now)
        generic.title = "Software Engineer, Payments"
        grad = _job(2, now - timedelta(days=5))
        grad.title = "Software Engineer, New Grad (2027)"
        level_one = _job(3, now - timedelta(days=6))
        level_one.title = "Software Engineer I"
        ai = _job(4, now - timedelta(days=1))
        ai.title = "AI Engineer"
        kept = _freshest_within_limit([generic, grad, level_one, ai], written=0, limit=2)
        self.assertEqual(["2", "3"], [job.id for job in kept])




class DiscoveryTechnicalRankTests(unittest.TestCase):
    def test_early_career_engineering_beats_early_career_non_technical(self) -> None:
        now = datetime.now(timezone.utc)
        counsel = _job(1, now)
        counsel.title = "Associate Commercial Counsel"
        swe = _job(2, now - timedelta(days=4))
        swe.title = "Associate Software Engineer"
        kept = _freshest_within_limit([counsel, swe], written=0, limit=1)
        self.assertEqual(["2"], [job.id for job in kept])


if __name__ == "__main__":
    unittest.main()
