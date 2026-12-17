"""Y Combinator startup jobs (ycombinator.com/jobs).

YC publishes every open posting in a public sitemap
(``/jobs/sitemap``): one URL per job, with the title in the slug and a
last-modified date. Each job page embeds its data as JSON (``data-page``)
with the full description and structured fields such as minimum
experience and visa policy. Applications go through Work at a Startup,
which needs a YC account.
"""
from __future__ import annotations

import html
import json
import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Callable, Iterable

import httpx

from ...models import Job

BASE = "https://www.ycombinator.com"
SITEMAP_URL = f"{BASE}/jobs/sitemap"
# Browser-like agent: the site serves the page data only to normal clients.
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; applyd/0.1)"}

_ENTRY = re.compile(
    r"<loc>https://www\.ycombinator\.com/companies/([a-z0-9-]+)/jobs/([A-Za-z0-9]+)-([a-z0-9-]*)</loc>"
    r"\s*<lastmod>(\d{4}-\d{2}-\d{2})</lastmod>"
)
_DATA_PAGE = re.compile(r'data-page="([^"]*)"')
_MIN_YEARS = re.compile(r"(\d+)\s*\+?\s*years?", re.I)


@dataclass(frozen=True)
class Posting:
    company_slug: str
    job_id: str
    slug: str
    lastmod: date

    @property
    def url(self) -> str:
        return f"{BASE}/companies/{self.company_slug}/jobs/{self.job_id}-{self.slug}"

    @property
    def slug_title(self) -> str:
        return self.slug.replace("-", " ")


def parse_sitemap(xml: str) -> list[Posting]:
    seen: set[str] = set()
    postings: list[Posting] = []
    for company, job_id, slug, mod in _ENTRY.findall(xml):
        if job_id in seen:
            continue
        seen.add(job_id)
        postings.append(Posting(company, job_id, slug, date.fromisoformat(mod)))
    return postings


def list_postings(client: httpx.Client) -> list[Posting]:
    resp = client.get(SITEMAP_URL, headers=HEADERS, follow_redirects=True, timeout=60.0)
    resp.raise_for_status()
    return parse_sitemap(resp.text)


def page_props(page_html: str) -> dict[str, Any] | None:
    match = _DATA_PAGE.search(page_html)
    if not match:
        return None
    return (json.loads(html.unescape(match.group(1))) or {}).get("props")


def min_years(value: Any) -> int | None:
    """``"3+ years"`` -> 3; ``"Any (new grads ok)"`` -> 0; blank -> None."""
    text = str(value or "").strip()
    if not text:
        return None
    if re.search(r"\bany\b|new grad", text, re.I):
        return 0
    match = _MIN_YEARS.search(text)
    return int(match.group(1)) if match else None


def _place(text: str) -> str:
    """YC writes "City, Region, CC" with an ISO country code last.

    A bare code is a country; "City, ST" is a US city and state. Keep US
    places as written, spell out Canada, and reduce other
    countries to "City, country CC": their region codes ("MI" for Milan,
    "IN" for India) would otherwise read as US states.
    """
    parts = [part.strip() for part in text.split(",") if part.strip()]
    if not parts or not re.fullmatch(r"[A-Z]{2}", parts[-1]):
        return text.strip()
    # "San Francisco, CA" / "Seattle, WA": a US city and state, no country.
    # "DL, IN" / "CA, US": a region code, then the country.
    if len(parts) == 2 and not re.fullmatch(r"[A-Z]{2}", parts[0]):
        return ", ".join(parts)
    code = parts[-1]
    if code == "US":
        return ", ".join(parts)
    if code == "CA":
        return ", ".join([*parts[:-1], "Canada"])
    return f"{parts[0]}, country {code}" if len(parts) > 1 else f"country {code}"


def normalize_location(value: str) -> str:
    remote = re.fullmatch(r"\s*Remote\s*\((.*)\)\s*", value)
    if remote:
        return "Remote (" + "; ".join(_place(group) for group in remote.group(1).split(";")) + ")"
    return _place(value)


def _locations(value: Any) -> list[str]:
    return [normalize_location(part) for part in str(value or "").split(" / ") if part.strip()]


def waas_job_url(raw: dict[str, Any]) -> str | None:
    """The Work at a Startup job page for a YC posting.

    YC's "Apply to role" link is a sign-up deep link (signup_job_id=N) that
    applies in one step for a logged-in user, with no form or Send button for
    test mode to stop. The WaaS job page instead opens a message dialog whose
    Send button is an ordinary submit control.
    """
    match = re.search(r"signup_job_id(?:=|%3D)(\d+)", str(raw.get("applyUrl") or ""))
    return f"https://www.workatastartup.com/jobs/{match.group(1)}" if match else None


def founder_message(template: dict[str, Any] | None, raw: dict[str, Any]) -> str | None:
    """Render the candidate's own Work at a Startup message for one posting.

    Only the founder's first name, the company name and YC's company one-liner
    vary; every other word comes from the profile template, so the model
    cannot invent claims about the candidate or the company.
    """
    if not template or not template.get("body"):
        return None
    company = str(raw.get("companyName") or "").strip()
    founder = str((raw.get("hiringManager") or {}).get("first_name") or "").strip()
    one_liner = re.sub(r"[\s.…]+$", "", str(raw.get("companyOneLiner") or "")).strip()
    if company and one_liner:
        company_line = template["company_line"].format(company=company, one_liner=one_liner.lower())
    elif company:
        company_line = template["fallback_company_line"].format(company=company)
    else:
        company_line = ""
    greeting = template["greeting"].format(first_name=founder) if founder else template["fallback_greeting"]
    body = template["body"].format(company_line=company_line).strip()
    return f"{greeting}\n\n{body}"


def job_from_props(posting: Posting, props: dict[str, Any], now: datetime) -> Job | None:
    job = props.get("job") or {}
    if not job.get("title"):
        return None
    company = props.get("company") or {}
    locations = _locations(job.get("location"))
    header = [
        f"Location: {job.get('location') or 'not stated'}",
        f"Employment type: {job.get('type') or 'not stated'}",
        f"Minimum experience: {job.get('minExperience') or 'not stated'}",
        f"Visa: {job.get('visa') or 'not stated'}",
    ]
    if job.get("minSchoolYear"):
        header.append(f"Minimum school year: {job['minSchoolYear']}")
    if job.get("salaryRange"):
        header.append(f"Salary: {job['salaryRange']}")
    description = "\n".join(header) + "\n\n" + str(job.get("description") or "").strip()
    raw = dict(job)
    raw["_yc_company"] = {k: company.get(k) for k in ("slug", "name", "website", "batch_name", "one_liner")}
    return Job(
        id=f"yc:{posting.job_id}",
        source="yc",
        external_id=posting.job_id,
        company=str(company.get("name") or job.get("companyName") or posting.company_slug),
        title=" ".join(str(job["title"]).split()),
        url=posting.url,
        locations=locations,
        remote=any("remote" in loc.lower() for loc in locations),
        posted_at=datetime.combine(posting.lastmod, datetime.min.time(), tzinfo=timezone.utc),
        description=description,
        raw=raw,
        first_seen_at=now,
        last_seen_at=now,
    )


def fetch_jobs(
    client: httpx.Client,
    postings: Iterable[Posting],
    *,
    delay: float = 2.5,
    backoff: tuple[float, ...] = (30.0, 90.0),
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[list[Job], list[str]]:
    """Fetch job pages one at a time; returns (jobs, errors).

    The site rate-limits bursts (HTTP 429). Each limited page waits and
    retries with ``backoff``; if a page is still limited after that, the
    run stops early and keeps what it has.
    """
    now = datetime.now(timezone.utc)
    errors: list[str] = []
    jobs: list[Job] = []
    for posting in postings:
        sleep(delay)
        resp = None
        try:
            for wait in (*backoff, None):
                resp = client.get(posting.url, headers=HEADERS, follow_redirects=True, timeout=30.0)
                if resp.status_code != 429 or wait is None:
                    break
                sleep(wait)
            if resp.status_code == 429:
                errors.append(f"rate limited at {posting.url}; stopped early")
                break
            if resp.status_code == 404:
                continue
            resp.raise_for_status()
            props = page_props(resp.text)
            job = job_from_props(posting, props, now) if props else None
            if job:
                jobs.append(job)
        except Exception as exc:  # one bad page must not stop the run
            errors.append(f"{posting.url}: {exc}")
    return jobs, errors


def discover(
    client: httpx.Client,
    *,
    since: date,
    keep_posting: Callable[[Posting], bool] = lambda _p: True,
    keep_job: Callable[[Job], bool] = lambda _j: True,
) -> tuple[list[Job], dict[str, int], list[str]]:
    postings = list_postings(client)
    recent = [p for p in postings if p.lastmod >= since]
    wanted = [p for p in recent if keep_posting(p)]
    fetched, errors = fetch_jobs(client, wanted)
    kept = [job for job in fetched if keep_job(job)]
    stats = {
        "listed": len(postings),
        "recent": len(recent),
        "fetched": len(fetched),
        "kept": len(kept),
    }
    return kept, stats, errors
