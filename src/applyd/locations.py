"""Map free-text job locations to countries for the allowed-countries rule.

Only CA and US are recognised positively; everything else is "elsewhere".
A location that names no place at all (bare "Remote", "Multiple
Locations") stays unknown so the rule never drops it on missing data.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

_US_STATES = (
    "alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|"
    "georgia|hawaii|idaho|illinois|indiana|iowa|kansas|kentucky|louisiana|maine|maryland|"
    "massachusetts|michigan|minnesota|mississippi|missouri|montana|nebraska|nevada|"
    "new hampshire|new jersey|new mexico|new york|north carolina|north dakota|ohio|oklahoma|"
    "oregon|pennsylvania|rhode island|south carolina|south dakota|tennessee|texas|utah|"
    "vermont|virginia|washington|west virginia|wisconsin|wyoming|district of columbia"
)
_US_CODES = (
    "AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|"
    "NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC"
)
# Hubs that postings often list without a state.
_US_CITIES = (
    "san francisco|sf|bay area|silicon valley|new york city|new york|nyc|manhattan|brooklyn|"
    "seattle|boston|cambridge ma|austin|chicago|los angeles|denver|atlanta|miami|"
    "washington dc|washington d c|san jose|palo alto|mountain view|sunnyvale|menlo park|"
    "redwood city|san mateo|foster city|oakland|berkeley|santa clara|san diego|irvine|"
    "pittsburgh|philadelphia|houston|dallas|portland|salt lake city|boulder|raleigh|durham|"
    "minneapolis|detroit|ann arbor|phoenix|nashville|baltimore|arlington|reston|"
    "herndon|mclean|annapolis junction|columbia md|bellevue|redmond|kirkland|pleasanton|"
    "fremont|irving|needham|plano|san francsico|west coast|east coast|any state|chi|atl"
)
_US = re.compile(
    rf"\b(?:united states(?: of america)?|usa|u s a|u s|us|america|{_US_STATES}|{_US_CITIES})\b"
)
# State codes only count in their usual "City, ST" form and in capitals.
_US_CODE = re.compile(rf"(?:,|\|)\s*(?:{_US_CODES})\b(?!\s*[a-z])")
_CA = re.compile(
    r"\b(?:canada|canadian|ontario|quebec|british columbia|alberta|manitoba|nova scotia|"
    r"new brunswick|saskatchewan|newfoundland|prince edward island|ottawa|toronto|"
    r"vancouver|montreal|calgary|edmonton|waterloo|kitchener|mississauga|markham|"
    r"winnipeg|halifax|quebec city|burnaby|gatineau)\b"
)
_CA_CODE = re.compile(r"(?:,|\|)\s*(?:ON|QC|BC|AB|MB|NS|NB|SK|NL|PE)\b(?!\s*[a-z])")
# No place named at all: keep these rather than guess.
_PLACELESS = re.compile(
    r"^(?:remote|anywhere|worldwide|global|multiple locations|various locations|"
    r"hybrid|onsite|on site|in office|distributed|flexible|tbd|n a|na|nationwide|"
    r"fully remote|remote world|remote worldwide|remote global|world)?$"
)
_FILLER = re.compile(
    r"\b(?:remote|hybrid|onsite|on site|in office|multiple|various|locations?|first|"
    r"friendly|only|based|or|and|in|of|the|anywhere|worldwide|global|office|hq)\b"
)


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text.casefold()).split())


def location_countries(locations: Iterable[str]) -> set[str] | None:
    """Return countries named by the locations.

    {"CA"}/{"US"}/both for recognised places, {"OTHER"} for a named place that
    is neither, combined when several are listed. None when no place is named.
    """
    found: set[str] = set()
    named = False
    for raw in locations or []:
        if _PLACELESS.match(_norm(str(raw))):
            continue
        for part in re.split(r"[;|/]|\s{2,}|\bor\b", str(raw)):
            text = _norm(part)
            if _PLACELESS.match(text) or not _FILLER.sub(" ", text).strip():
                continue
            named = True
            hit = False
            if _US.search(text) or _US_CODE.search(f",{part}") and not _CA.search(text):
                found.add("US")
                hit = True
            if re.search(r"\b(?:amer|namer|north america|americas)\b", text):
                found.update({"US", "CA"})
                hit = True
            if _CA.search(text) or _CA_CODE.search(f",{part}"):
                found.add("CA")
                hit = True
            if not hit:
                found.add("OTHER")
    return found if named else None


def country_allowed(locations: Iterable[str], profile: dict[str, Any]) -> tuple[bool, set[str] | None]:
    """Whether a posting is in one of the user's allowed countries.

    Allowed when no rule is set, when no place is named, or when any listed
    location is in an allowed country (a multi-country posting can be taken
    from the allowed one).
    """
    prefs = profile.get("employment_preferences") or {}
    allowed = {str(c).upper() for c in prefs.get("allowed_countries") or []}
    if not allowed:
        return True, None
    countries = location_countries(locations)
    if countries is None:
        return True, None
    return bool(countries & allowed), countries
