from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Optional
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup, Tag

from .common import clean_spaces, get_html

# Tellus har tagit bort dagvyn (/programmet/kategori/film/DATUM/ ger 404).
# Kvar finns listvyn med alla kommande evenemang.
BASE_URL = "https://tellusbio.nu"
LIST_URL = f"{BASE_URL}/programmet/lista/"
MAX_PAGES = 4

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "maj": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "okt": 10, "nov": 11, "dec": 12,
}
_WD = r"(?:mån|tis|ons|tor|fre|lör|sön)[a-zåäö]*"
_MON = r"(jan|feb|mar|apr|maj|jun|jul|aug|sep|okt|nov|dec)[a-z]*"
_DAY = rf"{_WD}\.?\s+(\d{{1,2}})\s+{_MON}\.?(?:,?\s*(\d{{4}}))?"

# "lör 26 december kl.17:00", "tor 7 januari, 2027 kl.19:30"
_WHEN_RE = re.compile(rf"{_DAY}\s*,?\s*kl\.?\s*(\d{{1,2}})[:.](\d{{2}})", re.I)
# "lör 26 december - ons 30 december" (flerdagarsevenemang utan klockslag)
_RANGE_RE = re.compile(rf"{_DAY}\s*[-–—]\s*{_DAY}", re.I)

# Programrader inne på ett flerdagarsevenemang:
#   Lördag 26/12
#   kl 17.00: Fatherland
_PROG_DAY_RE = re.compile(rf"^{_WD}\s+(\d{{1,2}})/(\d{{1,2}})\b", re.I)
_PROG_SHOW_RE = re.compile(r"^kl\.?\s*(\d{1,2})[.:](\d{2})\s*[:–-]?\s*(\S.*)$", re.I)

_EXTRA_RE = re.compile(r"^(?:extravisning|extra visning|extrainsatt visning)\s*:\s*", re.I)
_BLOCKS = ["p", "div", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6",
           "section", "article", "tr", "td"]

# Listan hämtas en gång per körning och filtreras sedan per dag.
_cache: list[dict] | None = None
_error: Exception | None = None


def _today() -> date:
    return datetime.now(ZoneInfo("Europe/Stockholm")).date()


def _mk_date(day: str, month: int, year: str | None = None) -> Optional[date]:
    today = _today()
    try:
        if year:
            return date(int(year), month, int(day))
        d = date(today.year, month, int(day))
        return d.replace(year=today.year + 1) if d < today - timedelta(days=30) else d
    except ValueError:
        return None


def _event_url(a: Tag) -> Optional[str]:
    url = urljoin(BASE_URL, a.get("href") or "").split("?")[0].split("#")[0]
    return url if re.match(r"^https?://(?:www\.)?tellusbio\.nu/program/[^/]+", url) else None


def _event_box(heading: Tag, url: str) -> Tag:
    """Största elementet runt rubriken som bara handlar om detta evenemang."""
    box = heading
    for parent in heading.parents:
        if parent.name in ("body", "html", "main", "[document]"):
            break
        if {u for a in parent.find_all("a", href=True) if (u := _event_url(a))} != {url}:
            break
        box = parent
        if parent.name in ("article", "li"):
            break
    return box


def _is_film(box: Tag) -> bool:
    """Kategori står som CSS-klass (cat_film). Saknas kategori → räkna som film."""
    cats: list[str] = []
    for el in [box, *box.find_all(True)]:
        cats += [c.lower() for c in el.get("class", [])
                 if re.match(r"(?:tribe[-_]events[-_])?cat[-_]", c, re.I)]
    return not cats or any("film" in c or "bio" in c for c in cats)


def _show(title: str, d: date, hh: str, mm: str, url: str, fmt: str | None = None) -> dict:
    if _EXTRA_RE.match(title):
        title, fmt = _EXTRA_RE.sub("", title), "Extravisning"
    return {
        "title": title,
        "cinema": "Tellus",
        "start_time": f"{int(hh):02d}:{mm}",
        "date": d.isoformat(),
        "booking_url": url,
        "format_info": fmt,
        "district": "Midsommarkransen",
        "venue": None,
        "source": "tellusbio.nu/programmet",
        "category": "film",
    }


def _parse_list(html: str) -> tuple[list[dict], list[tuple[str, date, date]], int, Optional[str]]:
    """→ (visningar, flerdagarsevenemang, antal evenemang, länk till nästa sida)"""
    soup = BeautifulSoup(html, "html.parser")
    shows, multi, count = [], [], 0

    for h in soup.find_all(["h2", "h3", "h4"]):
        a = h.find("a", href=True)
        url = _event_url(a) if a else None
        if not url:
            continue
        box = _event_box(h, url)
        count += _is_film(box)

        # Använd datumfältet om det finns, så att t.ex. "biljettsläpp tis 22
        # december kl 12.00" i beskrivningen inte tolkas som en visning.
        times = " ".join(t.get_text(" ", strip=True) for t in box.find_all("time"))
        text = clean_spaces(times)
        if not (_WHEN_RE.search(text) or _RANGE_RE.search(text)):
            text = clean_spaces(box.get_text(" ", strip=True))

        rng = _RANGE_RE.search(text)
        if rng:
            d1 = _mk_date(rng.group(1), _MONTHS[rng.group(2).lower()], rng.group(3))
            d2 = _mk_date(rng.group(4), _MONTHS[rng.group(5).lower()], rng.group(6))
            if d1 and d2:
                multi.append((url, d1, d2))
            continue
        when = _WHEN_RE.search(text)
        if when and _is_film(box):
            d = _mk_date(when.group(1), _MONTHS[when.group(2).lower()], when.group(3))
            if d:
                shows.append(_show(clean_spaces(a.get_text(" ", strip=True)),
                                   d, when.group(4), when.group(5), url))

    nxt = soup.find("a", rel="next", href=True)
    return shows, multi, count, urljoin(BASE_URL, nxt["href"]) if nxt else None


def _parse_programme(html: str, url: str, start: date, end: date) -> list[dict]:
    """Läs programraderna i t.ex. "Mellandagsbio: 26-30/12"."""
    soup = BeautifulSoup(html, "html.parser")
    for junk in soup(["script", "style", "noscript"]):
        junk.decompose()
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for el in soup.find_all(_BLOCKS):
        el.insert_before("\n")
        el.append("\n")

    out, current = [], None
    for line in map(clean_spaces, soup.get_text("").split("\n")):
        day = _PROG_DAY_RE.match(line)
        if day:
            d = _mk_date(day.group(1), int(day.group(2)))
            current = d if d and start <= d <= end else None
            continue
        m = _PROG_SHOW_RE.match(line)
        if m and current:
            out.append(_show(m.group(3).strip(), current, m.group(1), m.group(2), url))
    return out


def _load_all(timeout: int) -> list[dict]:
    shows, multi, total = [], [], 0
    url: Optional[str] = LIST_URL
    visited: set[str] = set()
    while url and url not in visited and len(visited) < MAX_PAGES:
        visited.add(url)
        s, m, n, url = _parse_list(get_html(url, timeout=timeout))
        shows += s
        multi += m
        total += n

    known = {(r["date"], r["start_time"]) for r in shows}
    for ev_url, start, end in multi:
        try:
            programme = _parse_programme(get_html(ev_url, timeout=timeout), ev_url, start, end)
        except Exception as e:
            print(f"[VARNING] Tellus: kunde inte läsa {ev_url} ({e})")
            continue
        for r in programme:
            key = (r["date"], r["start_time"])
            if key not in known:  # egna evenemang har företräde
                known.add(key)
                shows.append({**r, "_programme": True})

    if total and not shows and not multi:
        raise RuntimeError(f"hittade {total} evenemang på tellusbio.nu men kunde inte läsa "
                           "några tider – sajten har troligen byggts om")
    return shows


def _extract_booking_url(event_url: str, timeout: int) -> Optional[str]:
    """På event-sidorna finns en "Köp biljett"-länk till nortic.se när biljetterna släppts."""
    try:
        soup = BeautifulSoup(get_html(event_url, timeout=timeout), "html.parser")
    except Exception:
        return None
    for a in soup.find_all("a", href=True):
        if "nortic.se/ticket" in a["href"] or "köp biljett" in a.get_text(" ", strip=True).lower():
            return urljoin(BASE_URL, a["href"])
    return None


def fetch_tellus(target_date: str, timeout: int = 20):
    global _cache, _error
    if _error is not None:
        raise _error  # sajten är nere: försök inte igen för varje dag
    if _cache is None:
        try:
            _cache = _load_all(timeout)
        except Exception as e:
            _error = e
            raise

    out, seen = [], set()
    for r in _cache:
        key = (r["start_time"], r["title"].lower())
        if r["date"] != target_date or key in seen:
            continue
        seen.add(key)
        row = dict(r)
        # Biljettlänk om den är släppt, annars evenemangssidan. Programrader delar
        # sida med andra filmer, så där vet vi inte vilken biljettlänk som är rätt.
        if not row.pop("_programme", False):
            row["booking_url"] = _extract_booking_url(r["booking_url"], timeout) or r["booking_url"]
        out.append(row)
    return sorted(out, key=lambda r: r["start_time"])
