"""Graduation-window requirements stated in a posting.

"Must be planning on graduating in 2028", "graduating between December
2026 and June 2027", "(Graduation Date: Fall 2026 - Spring 2027)",
"Must be graduating August 2027 or prior". Only a graduation word tied
to an explicit year counts; preferences, experience alternatives and
relative windows ("within the last 12 months") are ignored. A posting
can name several cohorts; the candidate fits when any window covers
their month, give or take a two-month tolerance (an April graduate fits
"May/June 2027").
"""
from __future__ import annotations

import html
import re
from typing import Any

from .apply.option_semantics import parse_months

Month = tuple[int, int]

_GRAD = re.compile(r"\b(?:graduat(?:e|es|ed|ing|ion)|grad date|degree completion date)\b", re.I)
_YEAR = re.compile(r"\b20[2-3]\d\b")
_SOFT = re.compile(r"\b(?:prefer\w*|ideally|bonus|a plus|nice to have|desir\w*|encourag\w*)\b", re.I)
_MONTH_WORDS = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
    r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|spring|summer|fall|autumn|winter)"
)
_POINT = rf"(?:(?:{_MONTH_WORDS}/)?{_MONTH_WORDS}\.?,?\s+)?20[2-3]\d"
_RANGE = re.compile(rf"(?:between\s+)?({_POINT})\s*(?:-|–|—|to|through|until|and)\s*({_POINT})", re.I)
_BEFORE = re.compile(rf"\b(?:by|before|no later than|prior to)\s+({_POINT})|({_POINT})\s+or (?:prior|before|earlier)\b", re.I)
_AFTER = re.compile(rf"\b(?:after|no earlier than)\s+({_POINT})|({_POINT})\s+or (?:later|after)\b", re.I)
_SINGLE = re.compile(_POINT, re.I)
_TOLERANCE = 2


def _bounds(point: str) -> tuple[Month, Month] | None:
    text = re.sub(r"[.,]", " ", point)
    text = re.sub(rf"\b{_MONTH_WORDS}/", "", text, flags=re.I)  # "May/June 2027" -> "June 2027"
    first = re.match(rf"\s*({_MONTH_WORDS})/", point, re.I)
    covered = parse_months(" ".join(text.split()))
    if covered:
        lo, hi = min(covered), max(covered)
        if first:
            early = parse_months(f"{first.group(1)} {hi[0]}")
            if early:
                lo = min(lo, min(early))
        return lo, hi
    year = _YEAR.search(point)
    return ((int(year.group(0)), 1), (int(year.group(0)), 12)) if year else None


def _shift(month: Month, delta: int) -> Month:
    index = month[0] * 12 + (month[1] - 1) + delta
    return index // 12, index % 12 + 1


def graduation_windows(title: str, description: str) -> list[tuple[Month, Month, str]]:
    """Return (first month, last month, evidence) for each stated window."""
    text = html.unescape(html.unescape(f"{title}\n{description or ''}"))
    text = " ".join(re.sub(r"<[^>]+>", " ", text).split())
    windows: list[tuple[Month, Month, str]] = []
    for match in _GRAD.finditer(text):
        # "Graduate Trader Training", "Graduate Program": a capitalised
        # programme name, not a graduation date.
        if re.match(r"Graduate\s+(?!(?:in|by|between|date|before|from)\b)[A-Z]", text[match.start():]):
            continue
        # "new graduate engineers", "graduate students": a describing word.
        # Keep "a 2026 graduate", "recent graduate", "to graduate in".
        if match.group(0).casefold() in {"graduate", "graduates"}:
            before = text[max(0, match.start() - 12): match.start()].casefold()
            after = text[match.end(): match.end() + 12].casefold()
            if not (re.search(r"(?:\bto|\bwill|\ba|\ban|\brecent|20[2-3]\d)\s*$", before)
                    or re.match(r"\s*(?:in|by|between|from|before|no later)\b", after)):
                continue
        # The sentence holding the graduation word, bounded to a short span.
        lead = text[max(0, match.start() - 60): match.start()]
        lead = re.split(r"[.!?;•]\s|\s-\s", lead)[-1]
        tail = re.split(r"(?i)(?<=[.!?;])\s|\s[•·]\s|\s-\s(?!(?:{0}\.?,?\s+)?20[2-3]\d)".format(_MONTH_WORDS),
                        text[match.start(): match.end() + 160])[0]
        clause = lead + tail
        if not _YEAR.search(clause) or _SOFT.search(clause):
            continue
        if re.search(r"\b(?:within|last|past) \d+ (?:months?|years?)\b", clause, re.I):
            continue
        sentence = re.split(r"[.!?;•]\s", text[max(0, match.start() - 200): match.start()])[-1] + tail
        if re.search(r"\bexperience\b.{0,60}\bor\b|\bor\b.{0,60}\bexperience\b", sentence, re.I):
            continue
        # "Starting in June or September 2027 depending on graduation dates"
        # dates the start, and "will also be considered" adds a cohort.
        if re.search(r"\b(?:start(?:ing|s)?|start date|begin(?:ning|s)?)\b", lead + tail[:12], re.I) \
                or re.search(r"\balso\b.{0,30}\bconsider", sentence, re.I):
            continue
        window: tuple[Month, Month] | None = None
        if m := _RANGE.search(clause):
            a, b = _bounds(m.group(1)), _bounds(m.group(2))
            if a and b:
                window = (a[0], b[1])
                # "graduating in 2027 *OR* a graduate from Spring 2025 to Fall
                # 2026": dates outside the range are alternative cohorts.
                rest = clause[:m.start()] + " " + clause[m.end():]
                if re.search(r"\bor\b", rest, re.I):
                    for p in _SINGLE.finditer(rest):
                        if (extra := _bounds(p.group(0))):
                            windows.append((extra[0], extra[1], clause.strip()[:240]))
        if window is None and (m := _BEFORE.search(clause)):
            end = _bounds(m.group(1) or m.group(2))
            # "by December 2026 or Summer 2027": the later alternative bounds it.
            for later in re.finditer(rf"\bor\s+({_POINT})", clause[m.end():], re.I):
                extra = _bounds(later.group(1))
                if end and extra and extra[1] > end[1]:
                    end = extra
            if end:
                # "before Summer 2028" ends before summer; "by/no later than
                # June 2027" and "August 2027 or prior" include that month.
                strict = re.match(r"(?:before|prior to)\b", m.group(0), re.I)
                window = ((2000, 1), _shift(end[0], -1) if strict else end[1])
        if window is None and (m := _AFTER.search(clause)):
            begin = _bounds(m.group(1) or m.group(2))
            if begin:
                window = (begin[0], (2099, 12))
        if window is None:
            points = [b for p in _SINGLE.finditer(clause) if (b := _bounds(p.group(0)))]
            for lo, hi in points:  # "2025 or 2026 graduate": each is a cohort
                windows.append((lo, hi, clause.strip()[:240]))
            continue
        windows.append((window[0], window[1], clause.strip()[:240]))
    return windows


def full_posting_text(job: Any) -> str:
    """Description plus ATS sections stored only in the raw record.

    Lever keeps requirements in ``lists`` and ``additional``; the stored
    description holds only the intro.
    """
    parts = [getattr(job, "description", "") or ""]
    raw = getattr(job, "raw", None) or {}
    if isinstance(raw, dict):
        for section in raw.get("lists") or []:
            if isinstance(section, dict):
                parts.append(f"{section.get('text') or ''}: {section.get('content') or ''}")
        parts.append(str(raw.get("additionalPlain") or raw.get("additional") or ""))
    return "\n".join(part for part in parts if part)


def graduation_mismatch(job: Any, profile: dict[str, Any]) -> dict[str, Any] | None:
    """Blocker when every stated window excludes the expected graduation."""
    expected = parse_months(str(profile.get("expected_grad_date") or ""))
    if not expected or len(expected) != 1:
        return None
    (month,) = expected
    windows = graduation_windows(getattr(job, "title", "") or "", full_posting_text(job))
    if not windows:
        return None
    if any(_shift(lo, -_TOLERANCE) <= month <= _shift(hi, _TOLERANCE) for lo, hi, _ in windows):
        return None
    return {
        "code": "graduation_window_mismatch",
        "job_evidence": windows[0][2],
        "user_fact": profile.get("expected_grad_date"),
    }
