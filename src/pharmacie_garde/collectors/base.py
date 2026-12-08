from __future__ import annotations

import hashlib
import logging
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date, datetime, time as wall_time, timedelta
from zoneinfo import ZoneInfo
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup

from pharmacie_garde.models import CollectedRecord, TIMEZONE
from pharmacie_garde.normalize import extract_phone, normalize_name, strip_phone

LOG = logging.getLogger(__name__)
TZ = ZoneInfo(TIMEZONE)
MONTHS = {
    "janvier": 1, "fevrier": 2, "mars": 3, "avril": 4, "mai": 5, "juin": 6,
    "juillet": 7, "aout": 8, "septembre": 9, "octobre": 10, "novembre": 11, "decembre": 12,
}


@dataclass(frozen=True)
class SourceConfig:
    source_id: str
    domain: str
    city_slug: str
    collector: str
    url: str
    enabled: bool
    republish_allowed: bool
    permission_evidence_url: str | None


class BaseCollector(ABC):
    user_agent = "pharmacie-garde/1.0 (+https://github.com/redabelyazid21-rgb/pharmacie-garde; public schedule feed)"
    timeout = (5, 15)
    retries = 2

    def __init__(self, sources: list[SourceConfig], session: requests.Session | None = None):
        self.sources = sources
        self.session = session or requests.Session()
        self._robots_cache: dict[str, bool] = {}
        self.session.headers.update({
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.5",
        })

    def _robots_allowed(self, source: SourceConfig) -> bool:
        parsed = urlparse(source.url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if origin in self._robots_cache:
            return self._robots_cache[origin]
        try:
            response = self.session.get(f"{origin}/robots.txt", timeout=self.timeout)
            if response.status_code in (404, 410):
                allowed = True
            elif response.status_code >= 400:
                allowed = False
            else:
                parser = RobotFileParser()
                parser.set_url(f"{origin}/robots.txt")
                parser.parse(response.text.splitlines())
                allowed = parser.can_fetch(self.user_agent, source.url)
        except requests.RequestException:
            # Fail closed when robots policy cannot be checked.
            allowed = False
        self._robots_cache[origin] = allowed
        return allowed

    def fetch(self, source: SourceConfig) -> str:
        if not self._robots_allowed(source):
            raise RuntimeError(f"{source.source_id}: robots.txt denies or could not authorize fetch")
        last_error: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                response = self.session.get(source.url, timeout=self.timeout)
                response.raise_for_status()
                if len(response.content) > 5_000_000:
                    raise ValueError("source response exceeds 5 MB safety cap")
                return response.text
            except (requests.RequestException, ValueError) as exc:
                last_error = exc
                if attempt < self.retries:
                    time.sleep(0.35 * (2 ** attempt))
        raise RuntimeError(f"{source.source_id}: fetch failed: {last_error}") from last_error

    def collect(self, today: date) -> list[CollectedRecord]:
        records: list[CollectedRecord] = []
        for source in self.sources:
            if not source.enabled:
                continue
            try:
                records.extend(parse_schedule_html(self.fetch(source), source, today))
            except Exception as exc:
                # One unavailable or malformed site does not abort the whole cycle.
                LOG.warning("collector source failed (%s): %s", source.source_id, exc)
        return records


class ScheduledHTMLCollector(BaseCollector):
    @abstractmethod
    def _supports(self, source: SourceConfig) -> bool:
        raise NotImplementedError

    def collect(self, today: date) -> list[CollectedRecord]:
        selected = [source for source in self.sources if self._supports(source)]
        original = self.sources
        try:
            self.sources = selected
            return super().collect(today)
        finally:
            self.sources = original


def parse_schedule_date(text: str) -> date | None:
    value = (text or "").lower()
    iso = re.search(r"(?<!\d)(20\d{2})-(\d{2})-(\d{2})(?!\d)", value)
    if iso:
        return date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
    numeric = re.search(r"(?<!\d)(\d{1,2})[/.](\d{1,2})[/.](20\d{2})(?!\d)", value)
    if numeric:
        return date(int(numeric.group(3)), int(numeric.group(2)), int(numeric.group(1)))
    french = re.search(
        r"(\d{1,2})\s+(janvier|février|fevrier|mars|avril|mai|juin|juillet|août|aout|septembre|octobre|novembre|décembre|decembre)\s+(20\d{2})",
        value,
    )
    if french:
        month_text = french.group(2).replace("é", "e").replace("û", "u")
        return date(int(french.group(3)), MONTHS[month_text], int(french.group(1)))
    return None


def _duty_type(text: str) -> str | None:
    value = (text or "").lower().replace(" ", "")
    if "24h/24" in value or "24h" in value or "24heures" in value:
        return "24h"
    if "nuit" in value or "night" in value:
        return "night"
    if "weekend" in value or "week-end" in value:
        return "weekend"
    if "jour" in value or "day" in value:
        return "day"
    return None


def _time_range(page_text: str, duty_type: str, local_date: date) -> tuple[str, str]:
    explicit = re.search(
        r"(\d{2}/\d{2}/20\d{2})\s+(\d{1,2}:\d{2}).{0,40}?(?:au|to|à)\s*(\d{2}/\d{2}/20\d{2})\s+(\d{1,2}:\d{2})",
        page_text,
        re.I | re.S,
    )
    if explicit and duty_type == "24h":
        start_date = datetime.strptime(explicit.group(1), "%d/%m/%Y").date()
        end_date = datetime.strptime(explicit.group(3), "%d/%m/%Y").date()
        sh, sm = map(int, explicit.group(2).split(":"))
        eh, em = map(int, explicit.group(4).split(":"))
        start = datetime.combine(start_date, wall_time(sh, sm), TZ)
        end = datetime.combine(end_date, wall_time(eh, em), TZ)
        return start.isoformat(), end.isoformat()

    # The referenced Tanger listing methodology describes ordinary day duty
    # through 21:00 and night duty through 09:00. Keep this policy in one place.
    if duty_type == "24h":
        start = datetime.combine(local_date, wall_time(9, 0), TZ)
        end = datetime.combine(local_date + timedelta(days=1), wall_time(9, 0), TZ)
    elif duty_type == "day":
        start = datetime.combine(local_date, wall_time(9, 0), TZ)
        end = datetime.combine(local_date, wall_time(21, 0), TZ)
    elif duty_type == "night":
        start = datetime.combine(local_date, wall_time(21, 0), TZ)
        end = datetime.combine(local_date + timedelta(days=1), wall_time(9, 0), TZ)
    elif duty_type == "weekend":
        start = datetime.combine(local_date, wall_time(9, 0), TZ)
        end = datetime.combine(local_date + timedelta(days=1), wall_time(9, 0), TZ)
    else:
        raise ValueError("unsupported duty type")
    return start.isoformat(), end.isoformat()


def _candidate_cards(soup: BeautifulSoup):
    selectors = "article, li.pharmacy-item, .pharmacy-card, .pharmacie-card, .pharmacy-item, .pharmacie-item, .garde-card, .duty-card, [data-pharmacy]"
    cards = soup.select(selectors)
    if cards:
        return [card for card in cards if not card.select_one(selectors)]
    result = []
    for heading in soup.find_all(["h2", "h3", "h4"]):
        label = heading.get_text(" ", strip=True)
        if re.search(r"(pharmacie|pharmacy)", label, re.I):
            parent = heading.find_parent(["article", "li"]) or heading.parent
            if parent:
                result.append(parent)
    return list(dict.fromkeys(result))


def parse_schedule_html(html: str, source: SourceConfig, today: date) -> list[CollectedRecord]:
    soup = BeautifulSoup(html, "html.parser")
    page_text = soup.get_text(" ", strip=True)
    dated = parse_schedule_date(page_text[:8000])
    if dated != today:
        raise ValueError(f"stale or undated source: page date={dated!s}; expected Morocco date={today.isoformat()}")

    collected_at = datetime.now(TZ).isoformat()
    output: list[CollectedRecord] = []
    for card in _candidate_cards(soup):
        heading = card.find(["h2", "h3", "h4"])
        if heading is None:
            continue
        name = re.sub(r"\s+", " ", heading.get_text(" ", strip=True))
        if not name:
            continue
        text = card.get_text(" ", strip=True)
        duty = _duty_type(text)
        if duty not in ("day", "night", "24h", "weekend"):
            continue
        try:
            start, end = _time_range(page_text, duty, today)
            key = normalize_name(name)
        except (ValueError, TypeError):
            continue

        phone = extract_phone(text)
        address_node = card.select_one(".address, [itemprop='address'], address, .pharmacy-address")
        address = address_node.get_text(" ", strip=True) if address_node else ""
        if not address:
            lines = [strip_phone(item).strip() for item in card.stripped_strings]
            address = next(
                (line for line in lines if line and line != name and not re.search(r"(24\s*h|jour|nuit|night|day|itin[eé]raire|appeler)", line, re.I)),
                "",
            )

        record_id = hashlib.sha256(
            f"{source.source_id}|{today.isoformat()}|{key}|{duty}|{start}|{end}".encode()
        ).hexdigest()
        output.append(CollectedRecord(
            city_slug=source.city_slug,
            pharmacy_name=name,
            canonical_key=key,
            duty_type=duty,
            starts_at=start,
            ends_at=end,
            collected_at=collected_at,
            source_id=source.source_id,
            source_domain=source.domain,
            source_url=source.url,
            source_record_id=record_id,
            republish_allowed=source.republish_allowed,
            permission_evidence_url=source.permission_evidence_url,
            phone=phone,
            address=address or None,
        ))
    if not output:
        raise ValueError("dated page contained no parseable duty cards")
    return output
