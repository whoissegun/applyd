from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from ..apply.runner import DEFAULT_MODEL, run_apply
from ..config import load_env
from ..eligibility import academic_policy_reasons
from ..discovery.routing import detect_ats, preferred_apply_url
from ..liveness import check_jobs_liveness
from ..local_store import get_local_store


def refresh_stored_profile(store: Any, profile_path: str | None) -> bool:
    """Store ``profile_path`` as the current profile when it exists.

    profile.json is the source of truth: an answer saved there must reach the
    next apply without a separate `applyd evaluate`. False means the file is
    present but unreadable, so the caller should stop rather than apply with
    a stale profile.
    """
    if not profile_path:
        return True
    path = Path(profile_path)
    if not path.exists():
        return True
    try:
        profile = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"✗ {path} is not valid JSON: {exc}", file=sys.stderr)
        return False
    if not isinstance(profile, dict):
        print(f"✗ {path} must contain a JSON object", file=sys.stderr)
        return False
    store.set_profile(profile)
    return True


def cmd_apply(args: argparse.Namespace) -> int:
    load_env()
    store = get_local_store()
    job = store.get(args.job_id)
    if not refresh_stored_profile(store, getattr(args, "profile", None)):
        return 3
    profile_record = store.get_profile()
    if job is None:
        print(f"✗ job {args.job_id!r} not found", file=sys.stderr)
        return 3
    if profile_record is None:
        print("✗ no profile in SQLite; run `applyd evaluate --profile profile.json`", file=sys.stderr)
        return 3

    academic_blockers = academic_policy_reasons(job, store.get_facts(job.id) or {}, profile_record[0])
    if academic_blockers:
        store.set_evaluation(job.id, "ineligible", academic_blockers, profile_record[1])
        print(f"✗ academic profile filter: {academic_blockers[0]['job_value']} required; application not started", file=sys.stderr)
        return 1

    liveness = store.get_liveness(job.id)
    fresh_after = datetime.now(timezone.utc) - timedelta(
        minutes=max(0, args.liveness_ttl_minutes)
    )
    checked_at = None
    if liveness:
        try:
            checked_at = datetime.fromisoformat(liveness["checked_at"])
        except (TypeError, ValueError):
            checked_at = None
    if checked_at is None or checked_at < fresh_after:
        result = check_jobs_liveness([job], workers=1)[0]
        store.record_liveness(job.id, result.status, result.method, result.detail)
        liveness = {
            "status": result.status,
            "method": result.method,
            "detail": result.detail,
        }
    if liveness and liveness.get("status") == "closed":
        print(
            f"✗ posting is closed: {liveness.get('detail', '')}",
            file=sys.stderr,
        )
        return 1

    try:
        application, attempt_id = store.start_apply_attempt(job.id, args.model)
    except ValueError as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 3

    pdf_path = Path(application["pdf_path"])
    latex_path = Path(application["latex_path"])
    if not pdf_path.exists() or not latex_path.exists():
        store.finish_apply_attempt(
            attempt_id,
            status="failed",
            reason="tailored resume artifact is missing",
        )
        print("✗ tailored resume PDF or LaTeX file is missing", file=sys.stderr)
        return 3

    profile, _ = profile_record
    source_resume_path = Path("resume.json")
    if source_resume_path.exists():
        source_resume = json.loads(source_resume_path.read_text(encoding="utf-8"))
        profile = dict(profile, resume_employers=[
            str(entry["company"]) for entry in source_resume.get("experience", [])
            if isinstance(entry, dict) and entry.get("company")
        ], resume_facts={key: source_resume[key]
                         for key in ('education', 'experience', 'projects', 'skills')
                         if key in source_resume})
    # Confirmed applyd submissions answer "Have you applied before?" only when
    # the user attests applyd's history is complete (no manual applications).
    profile = dict(profile, previously_applied_companies=store.applied_companies(job.id))
    persisted = False

    def persist_event(event: dict[str, Any]) -> None:
        if event.get("event_type") == "profile_gap":
            payload = event.get("payload", {})
            store.record_profile_question_gap(
                label=str(payload.get("label", "")),
                category=str(payload.get("category", "other_fact")),
                job_id=job.id,
                company=job.company,
            )
        store.record_apply_trace_event(
            attempt_id,
            sequence=int(event["sequence"]),
            turn=event.get("turn"),
            event_type=str(event["event_type"]),
            name=event.get("name"),
            payload=event.get("payload", {}),
        )

    def persist(result: dict[str, Any]) -> None:
        nonlocal persisted
        status = result.get("status", "failed")
        if args.test_mode and status == "applied":
            status = "tested"
        store.finish_apply_attempt(
            attempt_id,
            status=status,
            reason=result.get("note", ""),
            cost_usd=float(result.get("actual_cost_usd", 0.0)),
            turn_count=int(result.get("turn_count", 0)),
            tool_calls=result.get("tool_call_counts", {}),
        )
        persisted = True

    apply_url = preferred_apply_url(job.id, job.url, company=job.company)
    if job.source == "yc":
        from ..discovery.aggregators.yc_jobs import founder_message, waas_job_url
        apply_url = waas_job_url(job.raw)
        message = founder_message(profile.get("waas_message"), job.raw)
        if message:
            profile = {**profile, "_fixed_waas_message": message}
        if not apply_url:
            print("✗ YC posting has no Work at a Startup job id; apply manually")
            return 3
    browser_provider = args.browser
    if browser_provider == "auto":
        browser_provider = "brightdata" if detect_ats(apply_url) == "lever" else "local"

    try:
        result = run_apply(
            job_id=job.id,
            company=job.company,
            title=job.title,
            job_url=apply_url,
            resume_pdf_path=str(pdf_path.resolve()),
            profile_md=json.dumps(profile, indent=2, ensure_ascii=False),
            job_locations=list(job.locations),
            resume_tex=latex_path.read_text(encoding="utf-8"),
            tailor_metadata_json=json.dumps(
                application.get("edit_plan", {}), ensure_ascii=False
            ),
            model=args.model,
            test_mode=args.test_mode,
            browser_provider=browser_provider,
            on_verdict=persist,
            on_event=persist_event,
            max_cost_usd=args.max_cost_usd,
        )
        if not persisted:
            persist(result)
    except BaseException as exc:
        if not persisted:
            store.finish_apply_attempt(
                attempt_id,
                status="infra_error",
                reason=f"command exception: {type(exc).__name__}: {str(exc)[:200]}",
            )
        raise

    stored_status = "tested" if args.test_mode and result["status"] == "applied" else result["status"]
    if stored_status == "applied" and not args.test_mode:
        # Confirmed real submission: find the hiring contact and save a Gmail
        # draft (never sent). Outreach must never affect the application.
        try:
            from ..outreach import draft_outreach_for_job
            from ..outreach.pipeline import report
            try:
                from ..discovery.search.brave import BraveSearch
                search = BraveSearch()
            except Exception:  # noqa: BLE001
                search = None
            report(draft_outreach_for_job(store, job, profile, search=search))
        except Exception as exc:  # noqa: BLE001
            print(f"  ✉ outreach skipped: {type(exc).__name__}: {exc}", file=sys.stderr)
    print(
        f"✓ apply finished: status={stored_status} cost=${result['actual_cost_usd']:.4f} "
        f"turns={result['turn_count']} note={result['note']}",
        file=sys.stderr,
    )
    if float(result.get("actual_cost_usd", 0.0)) > 0.10:
        print("⚠ apply cost exceeded $0.10", file=sys.stderr)
    return {
        "applied": 0, "tested": 0, "review": 1, "skipped": 1, "failed": 2
    }.get(stored_status, 3)
