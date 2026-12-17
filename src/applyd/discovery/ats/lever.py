from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from ...models import Job
from .._base import http_client


def _plain(markup: str) -> str:
    text = re.sub(r"<li[^>]*>", "\n- ", markup)
    text = re.sub(r"<br\s*/?>|</(?:p|div|li|ul)>", "\n", text)
    text = html.unescape(re.sub(r"<[^>]+>", "", text))
    return "\n".join(line.strip() for line in text.splitlines() if line.strip())


def lever_description(entry: dict[str, Any]) -> str:
    """Intro, the requirement lists and the closing section as one text.

    Lever's ``descriptionPlain`` is only the intro; responsibilities and
    qualifications live in ``lists`` and the rest in ``additional``.
    """
    parts = [str(entry.get("descriptionPlain") or "").strip()
             or _plain(str(entry.get("description") or ""))]
    for section in entry.get("lists") or []:
        if isinstance(section, dict):
            body = _plain(str(section.get("content") or ""))
            heading = str(section.get("text") or "").strip()
            if body:
                parts.append(f"{heading}\n{body}" if heading else body)
    parts.append(str(entry.get("additionalPlain") or "").strip()
                 or _plain(str(entry.get("additional") or "")))
    return "\n\n".join(part for part in parts if part)


def fetch(company: str, client: Optional[httpx.Client] = None) -> list[Job]:
    url = f"https://api.lever.co/v0/postings/{company}?mode=json"
    with http_client(client) as c:
        resp = c.get(url, follow_redirects=True)
        if resp.status_code == 404:
            return []
        resp.raise_for_status()
        data = resp.json()

    jobs: list[Job] = []
    now = datetime.now(timezone.utc)
    for entry in data:
        ext_id = str(entry.get("id") or "")
        if not ext_id:
            continue

        cats = entry.get("categories") or {}
        location_str = cats.get("location") if isinstance(cats, dict) else None
        locations = [str(location_str)] if location_str else []

        workplace = str(entry.get("workplaceType") or "")
        remote = "remote" in workplace.lower() or any(
            "remote" in loc.lower() for loc in locations
        )

        # Lever uses ms-epoch, not ISO
        posted_at: Optional[datetime] = None
        created = entry.get("createdAt")
        if created:
            try:
                posted_at = datetime.fromtimestamp(int(created) / 1000, tz=timezone.utc)
            except (ValueError, TypeError):
                posted_at = None

        jobs.append(
            Job(
                id=f"lever:{company}:{ext_id}",
                source="lever",
                external_id=ext_id,
                company=company,
                title=str(entry.get("text") or ""),
                url=str(entry.get("hostedUrl") or entry.get("applyUrl") or ""),
                locations=locations,
                remote=remote,
                posted_at=posted_at,
                description=lever_description(entry) or None,
                raw=entry,
                first_seen_at=now,
                last_seen_at=now,
            )
        )
    return jobs
