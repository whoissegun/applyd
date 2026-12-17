from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from datetime import date, timedelta
from typing import Iterable, Optional

import httpx

from ..config import load_env
from ..local_store import get_local_store
from ..discovery import ATS_MODULES, ResolverCache, aggregators, resolve
from ..discovery.cache import BroadSearchCache
from ..discovery.routing import (
    DEFAULT_EXCLUDED_ATS,
    detect_ats,
    extract_company_slug,
    parse_ats_url,
)
from ..discovery.search import SearchProvider, make_provider
from ..eligibility import company_exclusion_match, title_exclusion_match
from ..locations import country_allowed, location_countries
from ..models import Job


# Titles that name an early career stage rank ahead of the rest under the cap.
EARLY_CAREER_TITLE = re.compile(
    r"new grad|graduate|university|early career|entry[- ]level|junior|"
    r"associate|apprentice|\bintern(?:ship)?\b|\bI\b(?=\s*(?:$|[,(\-–]))|20(?:26|27)",
    re.IGNORECASE,
)
TECHNICAL_TITLE = re.compile(
    r"engineer|developer|software|\bswe\b|machine learning|\bml\b|\bai\b|"
    r"research|scientist|devops|infrastructure|full[- ]?stack|backend|frontend",
    re.IGNORECASE,
)


def _fit_rank(job: Job) -> tuple[bool, bool, bool, float]:
    """Early-career technical titles first, then technical, then early-career."""
    title = job.title or ""
    early = bool(EARLY_CAREER_TITLE.search(title))
    technical = bool(TECHNICAL_TITLE.search(title))
    fresh = job.posted_at.timestamp() if job.posted_at else 0
    return (early and technical, technical, early, fresh)


def _fits_profile(job: Job, profile: dict | None) -> bool:
    """Drop postings the user's title/company/country rules would reject anyway.

    Checked before the run cap so excluded roles never crowd out fitting ones.
    """
    if not profile:
        return True
    if title_exclusion_match(job.title or "", profile):
        return False
    if not country_allowed(job.locations, profile)[0]:
        return False
    return company_exclusion_match(job.company or "", profile) is None


def _yc_fits(job: Job, profile: dict | None) -> bool:
    """YC's structured fields rule out postings before any Kimi cost.

    Drops roles asking for more years than the user has, and US-only
    postings that will not sponsor when the user needs US sponsorship.
    """
    if not _fits_profile(job, profile):
        return False
    if not profile:
        return True
    required = aggregators.yc_jobs.min_years(job.raw.get("minExperience"))
    have = profile.get("years_professional_experience")
    if required is not None and isinstance(have, (int, float)) and required > have:
        return False
    visa = str(job.raw.get("visa") or "").casefold()
    if "citizen/visa only" in visa:
        countries = location_countries(job.locations)
        us = ((profile.get("work_authorization") or {}).get("US")) or {}
        needs_sponsor = bool(us) and (not us.get("authorized") or us.get("requires_sponsorship"))
        if needs_sponsor and countries == {"US"}:
            return False
    return True


def _seed_cache_from_jobs(cache: ResolverCache, jobs: Iterable[Job]) -> int:
    """Extract (company, ats, slug) from ATS-hosted aggregator URLs and seed cache.
    Never overwrites an existing entry (brave resolutions win over aggregator guesses)."""
    seeded = 0
    seen: set[str] = set()
    for job in jobs:
        if not job.company or not job.url:
            continue
        key = job.company.strip().lower()
        if key in seen:
            continue
        seen.add(key)
        ats = detect_ats(job.url)
        if not ats:
            continue
        slug = extract_company_slug(job.url)
        if not slug:
            continue
        if cache.get(job.company):
            continue
        cache.set(job.company, ats, slug, source="aggregator")
        seeded += 1
    return seeded


def _freshest_within_limit(
    jobs: Iterable[Job], *, written: int, limit: int,
    existing_ids: set[str] | None = None,
    profile: dict | None = None,
) -> list[Job]:
    """Return the best remaining slice under a run-wide hard cap.

    Profile-excluded titles/companies are dropped; early-career technical
    titles rank first (see _fit_rank), then freshest.
    """
    values = [
        job for job in jobs
        if (existing_ids is None or job.id not in existing_ids)
        and _fits_profile(job, profile)
    ]
    values.sort(key=_fit_rank, reverse=True)
    if limit <= 0:
        return values
    remaining = max(0, limit - written)
    return values[:remaining]


def _supported_jobs(
    jobs: Iterable[Job], *, include_default_excluded: bool = False
) -> tuple[list[Job], int]:
    """Keep jobs on ATS platforms in the default automated path."""
    supported: list[Job] = []
    skipped = 0
    for job in jobs:
        parsed = parse_ats_url(job.url)
        if (
            parsed
            and parsed[0] in ATS_MODULES
            and (include_default_excluded or parsed[0] not in DEFAULT_EXCLUDED_ATS)
        ):
            supported.append(job)
        else:
            skipped += 1
    return supported, skipped


def _attach_retrieval_route(job: Job, ats: str, slug: str) -> None:
    """Preserve a branded apply URL while recording a parseable ATS API URL."""
    if parse_ats_url(job.url):
        return
    if ats == "greenhouse":
        job.raw["_applyd_retrieval_url"] = (
            f"https://boards.greenhouse.io/{slug}/jobs/{job.external_id}"
        )


def cmd_discover(args: argparse.Namespace) -> int:
    load_env()
    repo = get_local_store()
    existing_ids = {job.id for job in repo.iter_all(active_only=False)} \
        if getattr(args, "new_only", False) else None

    profile_record = repo.get_profile()
    profile = profile_record[0] if profile_record else {}

    cache = ResolverCache(Path(args.cache))
    cache.load()

    errors: list[str] = []
    total_new = 0
    total_updated = 0

    targets_path = Path(args.targets)
    companies: list[str] = []
    broad_dorks: Optional[list[str]] = None  # None = use defaults, [] = disabled
    if targets_path.exists():
        try:
            targets = json.loads(targets_path.read_text())
            companies = [c for c in targets.get("companies", []) if c]
            if "broad_dorks" in targets:
                broad_dorks = [d for d in targets["broad_dorks"] if d]
        except Exception as e:
            print(f"  ✗ failed to parse {targets_path}: {e}", file=sys.stderr)

    yc_only = bool(getattr(args, "yc_only", False))
    run_yc = yc_only or not getattr(args, "no_yc", False)
    if yc_only:
        companies = []
    run_broad = not yc_only and not args.no_broad and broad_dorks != []
    need_provider = bool(companies) or run_broad

    with httpx.Client(timeout=60.0, headers={"User-Agent": "applyd/0.1"}) as client:
        provider: Optional[SearchProvider] = None
        if need_provider:
            provider_name = args.search_provider or os.environ.get(
                "SEARCH_PROVIDER", "brave"
            )
            try:
                provider = make_provider(provider_name, client)
            except Exception as e:
                print(
                    f"  ✗ can't build search provider '{provider_name}': {e}",
                    file=sys.stderr,
                )
                provider = None
        else:
            provider_name = "none"

        if not yc_only:
            print("→ aggregator: SimplifyJobs...", file=sys.stderr)
            try:
                fetched_jobs = aggregators.simplifyjobs.fetch(client)
                candidate_jobs = fetched_jobs
                unsupported = 0
                if not args.include_unsupported_ats:
                    candidate_jobs, unsupported = _supported_jobs(fetched_jobs)
                jobs = _freshest_within_limit(
                    candidate_jobs, written=total_new + total_updated, limit=args.limit,
                    existing_ids=existing_ids, profile=profile,
                )
                new, updated = repo.upsert(jobs)
                if existing_ids is not None:
                    existing_ids.update(job.id for job in jobs)
                total_new += new
                total_updated += updated
                seeded = _seed_cache_from_jobs(cache, jobs)
                print(
                    f"  {len(fetched_jobs)} fetched, {len(jobs)} kept, "
                    f"{unsupported} unsupported skipped, "
                    f"+{new} new, {updated} updated, "
                    f"{seeded} cache seeds",
                    file=sys.stderr,
                )
            except Exception as e:
                msg = f"simplifyjobs: {e}"
                errors.append(msg)
                print(f"  ✗ {msg}", file=sys.stderr)

        if run_yc and (not args.limit or total_new + total_updated < args.limit):
            print("→ aggregator: Y Combinator jobs...", file=sys.stderr)
            try:
                since = date.today() - timedelta(days=getattr(args, "yc_days", 45))
                yc_jobs, stats, yc_errors = aggregators.yc_jobs.discover(
                    client,
                    since=since,
                    keep_posting=lambda p: (
                        (existing_ids is None or f"yc:{p.job_id}" not in existing_ids)
                        and bool(TECHNICAL_TITLE.search(p.slug_title))
                        and not title_exclusion_match(p.slug_title, profile)
                    ),
                    keep_job=lambda job: _yc_fits(job, profile),
                )
                jobs = _freshest_within_limit(
                    yc_jobs, written=total_new + total_updated, limit=args.limit,
                    existing_ids=existing_ids, profile=profile,
                )
                new, updated = repo.upsert(jobs)
                if existing_ids is not None:
                    existing_ids.update(job.id for job in jobs)
                total_new += new
                total_updated += updated
                print(
                    f"  {stats['listed']} listed, {stats['recent']} recent, "
                    f"{stats['fetched']} fetched, {stats['kept']} fit, {len(jobs)} kept, "
                    f"+{new} new, {updated} updated, {len(yc_errors)} page errors",
                    file=sys.stderr,
                )
            except Exception as e:
                msg = f"yc_jobs: {e}"
                errors.append(msg)
                print(f"  ✗ {msg}", file=sys.stderr)

        if run_broad and (not args.limit or total_new + total_updated < args.limit):
            ttl_hours = float(os.environ.get("BROAD_SEARCH_TTL_HOURS", "6"))
            broad_cache = BroadSearchCache(Path(args.broad_cache), ttl_hours=ttl_hours)
            broad_cache.load()
            print(f"\n→ aggregator: broad_search (provider={provider_name}, "
                  f"ttl={ttl_hours}h)...", file=sys.stderr)
            try:
                fetched_jobs, stats = aggregators.broad_search.discover(
                    provider=provider,
                    keyword_queries=broad_dorks,
                    client=client,
                    cache=broad_cache,
                    include_default_excluded=args.include_unsupported_ats,
                )
                jobs = _freshest_within_limit(
                    fetched_jobs,
                    written=total_new + total_updated,
                    limit=args.limit,
                    existing_ids=existing_ids,
                    profile=profile,
                )
                new, updated = repo.upsert(jobs)
                if existing_ids is not None:
                    existing_ids.update(job.id for job in jobs)
                total_new += new
                total_updated += updated
                per_ats = ", ".join(
                    f"{k}={v}" for k, v in sorted(stats["per_ats"].items())
                ) or "—"
                print(
                    f"  {stats['queries_total']} dorks: "
                    f"{stats['cache_hits']} cache hit, "
                    f"{stats['queries_run']} fresh queries"
                    + (f", {stats['skipped_no_provider']} skipped (no provider)"
                       if stats["skipped_no_provider"] else "")
                    + f" → {stats['discovered_companies']} companies → "
                    f"{len(jobs)} postings ({per_ats}), "
                    f"+{new} new, {updated} updated",
                    file=sys.stderr,
                )
                if stats["search_errors"] or stats["fetch_errors"]:
                    print(
                        f"    ({stats['search_errors']} search errors, "
                        f"{stats['fetch_errors']} fetch errors)",
                        file=sys.stderr,
                    )
                broad_cache.save()
            except Exception as e:
                msg = f"broad_search: {e}"
                errors.append(msg)
                print(f"  ✗ {msg}", file=sys.stderr)

        if companies:
            print(
                f"\n→ {len(companies)} user-specified companies "
                f"(resolver: {provider_name})",
                file=sys.stderr,
            )
            for company in companies:
                if args.limit and total_new + total_updated >= args.limit:
                    break
                resolved = cache.get(company)
                if not resolved:
                    if provider is None:
                        print(f"  ? '{company}': no cache + no provider, skipping",
                              file=sys.stderr)
                        continue
                    print(f"→ resolving '{company}'...", file=sys.stderr)
                    try:
                        resolved = resolve(company, provider)
                    except Exception as e:
                        msg = f"resolver '{company}': {e}"
                        errors.append(msg)
                        print(f"  ✗ {msg}", file=sys.stderr)
                        resolved = None
                    if resolved:
                        cache.set(
                            company, resolved[0], resolved[1],
                            source=provider_name,
                        )
                        print(f"  → {resolved[0]}:{resolved[1]}", file=sys.stderr)
                    else:
                        print(f"  ✗ no confident match for '{company}'",
                              file=sys.stderr)
                        continue

                ats, slug = resolved
                if ats in DEFAULT_EXCLUDED_ATS and not args.include_unsupported_ats:
                    print(
                        f"  ? {ats}:{slug} is excluded from the default automated "
                        "path; use --include-unsupported-ats for manual research",
                        file=sys.stderr,
                    )
                    continue
                module = ATS_MODULES.get(ats)
                if module is None:
                    print(f"  ? unknown ATS '{ats}' for '{company}'", file=sys.stderr)
                    continue
                print(f"→ {ats}:{slug} ({company})...", file=sys.stderr)
                try:
                    fetched_jobs = module.fetch(slug, client)
                    for job in fetched_jobs:
                        _attach_retrieval_route(job, ats, slug)
                    jobs = _freshest_within_limit(
                        fetched_jobs,
                        written=total_new + total_updated,
                        limit=args.limit,
                        existing_ids=existing_ids,
                        profile=profile,
                    )
                    new, updated = repo.upsert(jobs)
                    if existing_ids is not None:
                        existing_ids.update(job.id for job in jobs)
                    total_new += new
                    total_updated += updated
                    print(
                        f"  {len(jobs)} postings, +{new} new, {updated} updated",
                        file=sys.stderr,
                    )
                except Exception as e:
                    msg = f"{ats}:{slug}: {e}"
                    errors.append(msg)
                    print(f"  ✗ {msg}", file=sys.stderr)

    cache.save()
    print(
        f"\n✓ discover complete: +{total_new} new, {total_updated} updated",
        file=sys.stderr,
    )
    if errors:
        print(f"  {len(errors)} error(s) above", file=sys.stderr)
    return 0
