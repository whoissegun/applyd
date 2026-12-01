from __future__ import annotations

import argparse
import sys
from pathlib import Path
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx

from ..config import load_env
from ..eligibility import company_exclusion_match, title_exclusion_match
from ..enrichment import MIN_USEFUL_CHARS, fetch_text, local_browser_retriever
from ..enrichment.extract import JobExtractor
from ..discovery.routing import parse_ats_url
from ..discovery import ATS_MODULES
from ..local_store import get_local_store
from ..models import Job


RECENT_SOURCE_DAYS = 7


def _is_credit_budget_error(exc: BaseException) -> bool:
    if getattr(exc, "status_code", None) == 402:
        return True
    text = str(exc).casefold()
    return "in_flight_budget_exhausted" in text or "requires more credits" in text


def _is_provider_auth_error(exc: BaseException) -> bool:
    return getattr(exc, "status_code", None) in {401, 403}


def _retrieval_url(job: Job) -> str:
    return str(job.raw.get("_applyd_retrieval_url") or job.url)


def cmd_enrich(args: argparse.Namespace) -> int:
    """Retrieve descriptions for free, then extract structured facts with Kimi."""
    load_env()
    repo = get_local_store()
    extract_only = bool(getattr(args, "classify_backfill", False))
    use_browser = not bool(getattr(args, "no_browser", False))
    use_extractor = not bool(getattr(args, "no_extract", False))

    candidates: list[Job] = []
    source_iter = (
        repo.iter_unclassified()
        if extract_only
        else repo.iter_pending_enrichment(
            include_failed=args.retry_failed,
            source=args.source,
        )
    )
    profile_record = repo.get_profile()
    profile = profile_record[0] if profile_record else {}
    first_seen_on = getattr(args, "first_seen_on", None)
    ids_path = getattr(args, "job_ids", None)
    only_ids = ({line.strip() for line in Path(ids_path).read_text().splitlines() if line.strip()}
                if ids_path else None)
    title_skipped = 0
    company_skipped = 0

    def wanted(job: Job) -> bool:
        nonlocal title_skipped, company_skipped
        if first_seen_on and job.first_seen_at.date().isoformat() != first_seen_on:
            return False
        if args.source and job.source != args.source:
            return False
        if only_ids is not None and job.id not in only_ids:
            return False
        # Evaluation rejects these from the title alone; do not pay to fetch
        # or extract them. They stay pending if the user drops the pattern.
        if title_exclusion_match(job.title, profile):
            title_skipped += 1
            return False
        if company_exclusion_match(job.company, profile):
            company_skipped += 1
            return False
        return True

    for job in source_iter:
        if not wanted(job):
            continue
        if not job.url and not extract_only:
            continue
        if extract_only and (
            not job.description or len(job.description) < MIN_USEFUL_CHARS
        ):
            continue
        candidates.append(job)
        if args.limit and len(candidates) >= args.limit:
            break

    # Discovery stores ATS descriptions directly, so those jobs never look
    # "pending retrieval". Extract them in the same run, but only recently
    # listed ones so a plain `enrich` never backfills a stale catalog.
    source_described: list[Job] = []
    if not extract_only and use_extractor:
        recent_cutoff = datetime.now(timezone.utc) - timedelta(days=RECENT_SOURCE_DAYS)
        queued = {job.id for job in candidates}
        for job in repo.iter_unclassified():
            if args.limit and len(candidates) + len(source_described) >= args.limit:
                break
            if job.id in queued or not wanted(job):
                continue
            if not job.description or len(job.description) < MIN_USEFUL_CHARS:
                continue
            last_seen = job.last_seen_at
            if last_seen.tzinfo is None:
                last_seen = last_seen.replace(tzinfo=timezone.utc)
            if not first_seen_on and last_seen < recent_cutoff:
                continue
            source_described.append(job)

    mode = "extract" if extract_only else "retrieve+extract"
    print(f"→ {len(candidates)} jobs to {mode}", file=sys.stderr)
    if source_described:
        print(
            f"→ {len(source_described)} jobs with source descriptions to extract",
            file=sys.stderr,
        )
    if title_skipped:
        print(
            f"→ {title_skipped} jobs skipped by exclude_title_patterns (no fetch, no Kimi)",
            file=sys.stderr,
        )
    if company_skipped:
        print(
            f"→ {company_skipped} jobs skipped by excluded_companies (no fetch, no Kimi)",
            file=sys.stderr,
        )
    if args.dry_run:
        by_source: dict[str, int] = {}
        for job in candidates:
            by_source[job.source] = by_source.get(job.source, 0) + 1
        for source, count in sorted(by_source.items(), key=lambda item: -item[1]):
            print(f"  {source:16s} {count}", file=sys.stderr)
        return 0

    described: list[Job] = []
    retrieval_stats = {
        "ats": 0, "http": 0, "browser": 0, "unsupported": 0, "failed": 0
    }

    if extract_only:
        described = candidates
    else:
        workers = max(1, args.workers)
        board_cache: dict = {}
        limits = httpx.Limits(
            max_connections=workers * 3,
            max_keepalive_connections=workers * 2,
        )
        failed: list[tuple[Job, str | None]] = []
        with httpx.Client(
            timeout=60.0,
            headers={"User-Agent": "applyd/0.1"},
            limits=limits,
        ) as client:

            def retrieve(job: Job) -> tuple[Job, str, str, Optional[str]]:
                try:
                    text, tier, error = fetch_text(
                        _retrieval_url(job),
                        client=client,
                        board_cache=board_cache,
                    )
                    return job, text, tier, error
                except Exception as exc:  # noqa: BLE001
                    return job, "", "failed", f"{type(exc).__name__}: {exc}"

            with ThreadPoolExecutor(max_workers=workers) as pool:
                # ATS list endpoints return an entire company board. Pre-fetch
                # each unique board exactly once so per-job workers never race
                # to download the same board repeatedly.
                board_routes: dict[tuple[str, str], object] = {}
                for job in candidates:
                    parsed = parse_ats_url(_retrieval_url(job))
                    if parsed and parsed[0] in ATS_MODULES:
                        ats, company, _job_id = parsed
                        board_routes[(ats, company)] = ATS_MODULES[ats]
                board_futures = {}
                for key, module in board_routes.items():
                    company = key[1]
                    future = pool.submit(module.fetch, company, client=client)
                    board_futures[future] = key
                for future in as_completed(board_futures):
                    key = board_futures[future]
                    try:
                        board_cache[key] = future.result()
                    except Exception:
                        board_cache[key] = []

                futures = [pool.submit(retrieve, job) for job in candidates]
                for future in as_completed(futures):
                    job, text, tier, error = future.result()
                    if text and len(text) >= MIN_USEFUL_CHARS:
                        job.description = text
                        repo.mark_enriched(job.id, text, tier, error)
                        described.append(job)
                        retrieval_stats[tier] = retrieval_stats.get(tier, 0) + 1
                    else:
                        failed.append((job, error))

        browser_candidates: list[tuple[Job, str | None]] = []
        unsupported_failures: list[tuple[Job, str | None]] = []
        for job, error in failed:
            parsed = parse_ats_url(_retrieval_url(job))
            if (parsed and parsed[0] in ATS_MODULES) or job.source in ATS_MODULES:
                browser_candidates.append((job, error))
            else:
                unsupported_failures.append((job, error))
                repo.mark_enriched(
                    job.id, job.description, "unsupported_ats",
                    "ATS is outside applyd's supported application platforms",
                )
                retrieval_stats["unsupported"] += 1

        if browser_candidates and use_browser:
            print(
                f"  → {len(browser_candidates)} supported-ATS misses; "
                "trying persistent local Chrome",
                file=sys.stderr,
            )
            try:
                with local_browser_retriever() as browser:
                    for job, prior_error in browser_candidates:
                        text = browser.fetch(job.url)
                        if text:
                            job.description = text
                            repo.mark_enriched(job.id, text, "browser", None)
                            described.append(job)
                            retrieval_stats["browser"] += 1
                        else:
                            repo.mark_enriched(
                                job.id,
                                job.description,
                                "failed",
                                prior_error or "local browser returned no useful text",
                            )
                            retrieval_stats["failed"] += 1
            except Exception as exc:  # noqa: BLE001
                message = f"local browser unavailable: {type(exc).__name__}: {exc}"
                print(f"  ⚠ {message}", file=sys.stderr)
                for job, prior_error in browser_candidates:
                    repo.mark_enriched(
                        job.id,
                        job.description,
                        "failed",
                        prior_error or message,
                    )
                    retrieval_stats["failed"] += 1
        else:
            for job, error in browser_candidates:
                repo.mark_enriched(job.id, job.description, "failed", error)
                retrieval_stats["failed"] += 1

    described.extend(source_described)
    extraction_stats = {"ok": 0, "failed": 0, "requests": 0, "fallback": 0}
    extraction_cost = 0.0
    credit_exhausted = False
    provider_auth_failed = False
    if use_extractor and described:
        try:
            extractor = JobExtractor()
        except RuntimeError as exc:
            print(f"  ⚠ semantic extraction disabled: {exc}", file=sys.stderr)
            extractor = None
        if extractor is not None:
            workers = max(1, args.workers)
            batch_size = max(1, getattr(args, "batch_size", 5))

            def extract_batch(batch: list[Job]):
                if len(batch) == 1:
                    job = batch[0]
                    assert job.description is not None
                    result = extractor.extract(
                        job.title, job.company, job.description
                    )
                    return {job.id: result}, (), result.cost_usd
                result = extractor.extract_many(
                    [
                        (job.id, job.title, job.company, job.description or "")
                        for job in batch
                    ]
                )
                return result.results, result.missing_ids, result.cost_usd

            jobs_by_id = {job.id: job for job in described}
            work = deque(
                described[index:index + batch_size]
                for index in range(0, len(described), batch_size)
            )
            with ThreadPoolExecutor(max_workers=workers) as pool:
                pending = {}
                while work and len(pending) < workers:
                    batch = work.popleft()
                    pending[pool.submit(extract_batch, batch)] = batch
                while pending:
                    completed, _ = wait(pending, return_when=FIRST_COMPLETED)
                    for future in completed:
                        batch = pending.pop(future)
                        extraction_stats["requests"] += 1
                        try:
                            results, missing_ids, request_cost = future.result()
                            extraction_cost += request_cost
                            for job_id, result in results.items():
                                repo.set_classification(
                                    job_id,
                                    result.facts,
                                    model=result.model,
                                    cost_usd=result.cost_usd,
                                )
                                extraction_stats["ok"] += 1
                            for job_id in reversed(missing_ids):
                                work.appendleft([jobs_by_id[job_id]])
                                extraction_stats["fallback"] += 1
                        except Exception as exc:  # noqa: BLE001
                            if _is_provider_auth_error(exc):
                                provider_auth_failed = True
                                extraction_stats["failed"] += len(batch)
                                print(
                                    "  ⚠ OpenRouter authentication rejected; "
                                    "stopping new extraction requests; update OPENROUTER_API_KEY",
                                    file=sys.stderr,
                                )
                            elif _is_credit_budget_error(exc):
                                credit_exhausted = True
                                extraction_stats["failed"] += len(batch)
                                print(
                                    "  ⚠ OpenRouter credit budget exhausted; "
                                    "stopping new extraction requests",
                                    file=sys.stderr,
                                )
                            elif len(batch) > 1:
                                # Preserve good isolation: a malformed/failed batch
                                # becomes individual retries instead of losing jobs.
                                for job in reversed(batch):
                                    work.appendleft([job])
                                    extraction_stats["fallback"] += 1
                            else:
                                extraction_stats["failed"] += 1
                                print(
                                    f"  ⚠ Kimi extraction failed: "
                                    f"{type(exc).__name__}: {str(exc)[:240]}",
                                    file=sys.stderr,
                                )
                    while work and len(pending) < workers and not (credit_exhausted or provider_auth_failed):
                        batch = work.popleft()
                        pending[pool.submit(extract_batch, batch)] = batch

    retrieval_summary = " ".join(
        f"{key}={value}" for key, value in retrieval_stats.items()
    )
    print(
        f"✓ enrichment complete: {retrieval_summary} "
        f"extracted={extraction_stats['ok']} extract-failed={extraction_stats['failed']} "
        f"requests={extraction_stats['requests']} fallback={extraction_stats['fallback']} "
        f"Kimi=${extraction_cost:.4f}",
        file=sys.stderr,
    )
    return 3 if credit_exhausted or provider_auth_failed else 0
