from __future__ import annotations

import re
import sys
import time
from datetime import date, datetime, timedelta
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup, NavigableString, Tag

from .common import clean_spaces, get_html

# Bio Rios kalendersida visar numera bara EN dag i taget (resten laddas när man
# klickar i datumväljaren). Varje films egen sida listar däremot alla visningar.
# Vi läser därför filmlistan och sedan varje filmsida.
#
# Koden förlitar sig på bokningslänkar (/boka/123) och datumtext, inte på
# CSS-klasser, eftersom klasserna byts när sajten byggs om.
BASE = "https://www.biorio.se"
URL = f"{BASE}/sv/filmer"

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "maj": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "okt": 10, "nov": 11, "dec": 12,
}

# "Imorgon 22 DEC", "Onsdag 23 DEC", "Lördag 2 JAN"
_DATE_RE = re.compile(
    r"(?:idag|i\s*dag|imorgon|i\s*morgon|måndag|tisdag|onsdag|torsdag|fredag|lördag|söndag)"
    r"\s*,?\s*(\d{1,2})\s*\.?\s*(jan|feb|mar|apr|maj|jun|jul|aug|sep|okt|nov|dec)",
    re.IGNORECASE,
)
_TIME_RE = re.compile(r"(?<!\d)(\d{1,2})[:.](\d{2})(?!\d)")
_BOKA_RE = re.compile(r"/boka/(\d+)")
_FILM_RE = re.compile(r"^(?:/sv)?/filmer/([^/]+)/?$")

SPECIAL_TAGS = (
    "Barnvagnsbio", "Frukostbio", "Bakisbio", "Hundbio", "Members Only",
    "Förhandsvisning", "Smygpremiär", "Family Time", "Rendez-Vous", "Snowtime",
    "English subtitles", "Med besök", "Slutsåld",
)

# Alla visningar hämtas en gång per körning och filtreras sedan per dag.
_cache: list[dict] | None = None
_error: Exception | None = None


def _today() -> date:
    return datetime.now(ZoneInfo("Europe/Stockholm")).date()


def _to_iso(m: re.Match) -> str | None:
    today = _today()
    try:
        d = date(today.year, _MONTHS[m.group(2).lower()], int(m.group(1)))
        if d < today - timedelta(days=30):
            d = d.replace(year=today.year + 1)
    except ValueError:
        return None
    return d.isoformat()


def _film_urls(html: str) -> list[str]:
    urls: list[str] = []
    for a in BeautifulSoup(html, "html.parser").find_all("a", href=True):
        m = _FILM_RE.match(urlparse(urljoin(BASE, a["href"])).path)
        if m:
            url = f"{BASE}/sv/filmer/{m.group(1)}"
            if url not in urls:
                urls.append(url)
    return urls


def _parse_film_page(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    for junk in soup(["script", "style", "noscript"]):
        junk.decompose()

    h1 = soup.find("h1")
    title = clean_spaces(h1.get_text(" ", strip=True)) if h1 else ""
    if not title:
        return []

    out: list[dict] = []
    seen: set[str] = set()
    before = ""  # all text före den aktuella länken

    for node in (soup.body or soup).descendants:
        if isinstance(node, NavigableString):
            before += " " + str(node)
            continue
        if not isinstance(node, Tag) or node.name != "a":
            continue
        boka = _BOKA_RE.search(node.get("href") or "")
        if not boka or boka.group(1) in seen:
            continue

        text = clean_spaces(node.get_text(" ", strip=True))
        # Datumet står i länken eller i närmast föregående datumrubrik
        dates = list(_DATE_RE.finditer(clean_spaces(before) + " " + text))
        hhmm = _TIME_RE.search(text)
        iso = _to_iso(dates[-1]) if dates else None
        if not iso or not hhmm:
            continue

        seen.add(boka.group(1))
        tags = [t for t in SPECIAL_TAGS if t.lower() in text.lower()]
        out.append({
            "title": title,
            "cinema": "Bio Rio",
            "start_time": f"{int(hhmm.group(1)):02d}:{hhmm.group(2)}",
            "date": iso,
            "booking_url": urljoin(BASE, node["href"]),
            "format_info": ", ".join(tags) or None,
            "district": "Södermalm",
            "venue": None,  # bara en salong
            "source": URL,
            "category": "film",
        })
    return out


def _load_all(timeout: int) -> list[dict]:
    films = _film_urls(get_html(URL, timeout=timeout))
    if not films:
        raise RuntimeError("hittade inga filmer på biorio.se – sajten har troligen byggts om")

    rows: list[dict] = []
    failed = 0
    last_error: Exception | None = None
    for url in films:
        try:
            rows.extend(_parse_film_page(get_html(url, timeout=timeout, retries=2)))
        except Exception as e:
            failed += 1
            last_error = e
        time.sleep(0.2)  # var snäll mot deras server

    if failed:
        print(f"[VARNING] Bio Rio: {failed} av {len(films)} filmsidor gick inte att läsa "
              f"({last_error})", file=sys.stderr)
    if not rows:
        raise RuntimeError(
            f"hittade {len(films)} filmer på biorio.se men inga visningar "
            f"({failed} sidor gick inte att läsa)")
    return rows


def fetch_biorio(target_date: str, timeout: int = 20):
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
        if r["date"] == target_date and r["booking_url"] not in seen:
            seen.add(r["booking_url"])
            out.append(dict(r))
    return sorted(out, key=lambda r: r["start_time"])
