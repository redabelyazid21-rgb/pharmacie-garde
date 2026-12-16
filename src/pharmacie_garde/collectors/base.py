




from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import unicodedata
from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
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
    republish_allowed: bool = False
    permission_evidence_url: str | None = None
    extraction_mode: str = "factual_synthesis"
    pdf_urls: tuple[str, ...] = ()
    lineage_group: str | None = None
    source_name: str | None = None
    verification_role: str | None = None
    allow_undated_if_changed: bool = False


class BaseCollector(ABC):
    user_agent = "pharmacie-garde/1.0 (+https://github.com/redabelyazid21-rgb/pharmacie-garde; public schedule feed)"
    timeout = (5, 15)
    retries = 2

    def __init__(self, sources: list[SourceConfig], session: requests.Session | None = None,
                 previous_feed_date: date | None = None,
                 previous_pharmacy_names: set[str] | None = None):
        self.sources = sources
        self.previous_feed_date = previous_feed_date
        self.previous_pharmacy_names = set(previous_pharmacy_names or ())
        self.session = session or requests.Session()
        self._robots_cache: dict[str, bool] = {}
        self.session.headers.update({
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.5",
        })

    def _prepare_source_headers(self, source: SourceConfig) -> None:
        parsed = urlparse(source.url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        self.session.headers.update({
            # Identify the project transparently; do not impersonate a browser.
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.5",
            "Accept-Language": "fr-MA,fr;q=0.9,ar-MA;q=0.8,ar;q=0.7,en;q=0.6",
            "Referer": f"{origin}/",
        })
        # Do not carry cookies from one publisher to the next. HTTP 401/403 and
        # robots denials remain hard failures; this is resilience, not evasion.
        cookies = getattr(self.session, "cookies", None)
        if cookies is not None:
            cookies.clear()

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
        self._prepare_source_headers(source)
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
                records.extend(parse_schedule_html(
                    self.fetch(source), source, today,
                    previous_feed_date=self.previous_feed_date,
                    previous_pharmacy_names=self.previous_pharmacy_names,
                ))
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
    value = unicodedata.normalize("NFKD", (text or "").lower())
    value = "".join(char for char in value if not unicodedata.combining(char))
    # Arabic-Indic and Eastern Arabic-Indic digits appear in local duty notices.
    digits = str.maketrans(
        "٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹",
        "01234567890123456789",
    )
    value = value.translate(digits).replace("،", " ").replace("ـ", " ")
    iso = re.search(r"(?<!\d)(20\d{2})-(\d{2})-(\d{2})(?!\d)", value)
    if iso:
        try:
            return date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
        except ValueError:
            return None
    numeric = re.search(r"(?<!\d)(\d{1,2})[/.](\d{1,2})[/.](20\d{2})(?!\d)", value)
    if numeric:
        try:
            return date(int(numeric.group(3)), int(numeric.group(2)), int(numeric.group(1)))
        except ValueError:
            return None
    months = {
        "janvier": 1, "janv": 1, "january": 1, "jan": 1,
        "fevrier": 2, "fevr": 2, "fev": 2, "february": 2, "feb": 2,
        "mars": 3, "march": 3, "mar": 3,
        "avril": 4, "avr": 4, "april": 4, "apr": 4,
        "mai": 5, "may": 5,
        "juin": 6, "june": 6, "jun": 6,
        "juillet": 7, "juil": 7, "july": 7, "jul": 7,
        "aout": 8, "august": 8, "aug": 8,
        "septembre": 9, "sept": 9, "september": 9, "sep": 9,
        "octobre": 10, "oct": 10, "october": 10,
        "novembre": 11, "nov": 11, "november": 11,
        "decembre": 12, "dec": 12, "december": 12,
        "يناير": 1, "فبراير": 2, "مارس": 3, "ابريل": 4, "ماي": 5,
        "يونيو": 6, "يوليو": 7, "غشت": 8, "شتنبر": 9, "سبتمبر": 9,
        "اكتوبر": 10, "نونبر": 11, "دجنبر": 12, "ديسمبر": 12,
    }
    named = re.search(r"(?<!\d)(\d{1,2})\s+([a-z\u0600-\u06ff]{2,14})\.?\s+(20\d{2})(?!\d)", value)
    if named:
        month = months.get(named.group(2))
        if month:
            try:
                return date(int(named.group(3)), month, int(named.group(1)))
            except ValueError:
                return None
    return None


def source_schedule_date(soup: BeautifulSoup, source: SourceConfig, page_text: str) -> date | None:
    """Resolve the schedule date from source-owned schedule fields, never update stamps."""
    if source.source_id == "pharmacies-docteurs-tanger":
        period = soup.select_one("p.pharmacy-city-period")
        if period is None:
            raise ValueError("invalid duty period: missing .pharmacy-city-period")
        times = period.find_all("time", recursive=True)
        if len(times) == 2:
            # Older layout: an explicit start/end interval.
            period_dates: list[date] = []
            for node in times:
                raw = str(node.get("datetime") or "").strip()
                if not re.fullmatch(r"20\d{2}-\d{2}-\d{2}", raw):
                    raise ValueError("invalid duty period: date <time> must contain an ISO calendar date")
                try:
                    period_dates.append(date.fromisoformat(raw))
                except ValueError as exc:
                    raise ValueError("invalid duty period: date <time> has an invalid date") from exc
            start_date, end_date = period_dates
            if end_date != start_date + timedelta(days=1):
                raise ValueError(
                    "invalid duty period: expected a one-day local interval "
                    f"(start={start_date.isoformat()}, end={end_date.isoformat()})"
                )
            return start_date

        if len(times) != 1:
            raise ValueError("invalid duty period: expected one schedule date or a two-date interval")
        raw_date = str(times[0].get("datetime") or "").strip()
        if not re.fullmatch(r"20\d{2}-\d{2}-\d{2}", raw_date):
            raise ValueError("invalid duty period: schedule date must be an ISO calendar date")
        try:
            schedule_date = date.fromisoformat(raw_date)
        except ValueError as exc:
            raise ValueError("invalid duty period: schedule date is invalid") from exc

        # New layout: the schedule date is separate from a timezone-aware
        # trust/update stamp. Require both the date and a current-status signal.
        trust_stamp = soup.select_one("span.pharmacy-city-trust-stamp")
        trust_times = trust_stamp.find_all("time", recursive=True) if trust_stamp else []
        if len(trust_times) != 1:
            raise ValueError("invalid duty period: missing unique trust/update timestamp")
        raw_updated = str(trust_times[0].get("datetime") or "").strip()
        try:
            updated_at = datetime.fromisoformat(raw_updated.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("invalid duty period: update timestamp is invalid") from exc
        if updated_at.tzinfo is None or updated_at.utcoffset() is None:
            raise ValueError("invalid duty period: update timestamp must include an explicit timezone")
        if updated_at.astimezone(TZ).date() != schedule_date:
            raise ValueError("invalid duty period: update timestamp date differs from schedule date")

        status = soup.select_one(".pharmacy-city-status")
        status_text = status.get_text(" ", strip=True) if status else ""
        if not re.search(r"(?i)garde\s+en\s+cours", status_text):
            raise ValueError("invalid duty period: current guard status signal is missing")
        cards = soup.select("div.pharmacies-grid.quartier-pharmacies.quartier-duty-pharmacies li.pharmacy-card")
        if len(cards) < 3:
            raise ValueError("invalid duty period: fewer than three semantic pharmacy duty cards")
        valid_cards = 0
        for card in cards:
            heading = card.select_one("h4.pharmacy-name")
            hours = card.select_one(".pharmacy-horaires")
            if (
                heading is not None
                and heading.get_text(" ", strip=True)
                and hours is not None
                and ({"is-open", "is-closed"} & set(hours.get("class", [])))
                and _duty_type(card.get_text(" ", strip=True)) in {"day", "night", "24h", "weekend"}
            ):
                valid_cards += 1
        if valid_cards < 3:
            raise ValueError("invalid duty period: fewer than three cards carry explicit duty classifications")
        return schedule_date
    return parse_schedule_date(page_text[:12000])


def _duty_type(text: str) -> str | None:
    value = (text or "").casefold()
    value = re.sub(r"mise\s+[aà]\s*jour|mise\s+jour|aujourd'hui", " ", value)
    if re.search(r"\b24\s*h(?:\s*/\s*24)?\b|\b24\s*heures?\b", value):
        return "24h"
    if re.search(r"\b(?:nuit|night)\b", value):
        return "night"
    if re.search(r"\b(?:week\s*-?\s*end)\b", value):
        return "weekend"
    if re.search(r"\b(?:jour|day)\b", value):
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
    selectors = "article, li.pharmacy-item, li.ag_pharmacy_card, .pharmacy-card, .pharmacie-card, .pharmacy-item, .pharmacie-item, .garde-card, .duty-card, [data-pharmacy]"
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


def parse_schedule_html(html: str, source: SourceConfig, today: date,
                       previous_feed_date: date | None = None,
                       previous_pharmacy_names: set[str] | None = None) -> list[CollectedRecord]:
    soup = BeautifulSoup(html, "html.parser")
    page_text = soup.get_text(" ", strip=True)
    dated = source_schedule_date(soup, source, page_text)
    undated = dated is None
    if dated is not None and dated != today:
        raise ValueError(
            f"stale or undated source: page date={dated!s}; expected Morocco date={today.isoformat()}"
        )

    # Pharmacie En Permanence currently renders a server-side empty-state page
    # when no duty roster has been published. Treat this as an explicit source
    # state, not a successful zero-row parse: it must be visible in collector
    # diagnostics and must never be confused with a current, verified roster.
    if source.source_id == "pharmacie-en-permanence-tanger":
        empty_state_patterns = (
            r"aucune garde affich[eé]e actuellement",
            r"aucune pharmacie de garde disponible",
            r"aucune pharmacie de garde n['’]est signal[eé]e",
        )
        if any(re.search(pattern, page_text, re.IGNORECASE) for pattern in empty_state_patterns):
            raise ValueError(
                "source explicitly reports no current duty roster (server-rendered empty state); "
                "no current pharmacy entries are available to extract"
            )

    baseline_names = {normalize_name(name) for name in (previous_pharmacy_names or set()) if name}
    if undated:
        if not source.allow_undated_if_changed:
            raise ValueError("stale or undated source: page date=None; source is not opted in to anti-stale checks")
        if previous_feed_date != today - timedelta(days=1) or not baseline_names:
            raise ValueError("undated source rejected: a verified previous-day Tanger baseline is unavailable")

    # Pharmacie En Permanence exposes a current, source-owned coverage summary.
    # The 2026-12-10 page advertises six "24h/24" entries but explicitly reports
    # zero "Jour" and zero "Nuit" entries; its per-card 20:00-09:00 window also
    # conflicts with a true 24-hour interval. Do not reinterpret those cards as
    # day duty or publish them as 24h corroboration from an ambiguous time range.
    if source.source_id == "pharmacie-en-permanence-tanger":
        coverage_text = re.sub(r"\s+", " ", page_text)
        coverage = re.search(
            r"toutes\s*(\d+)\s*24\s*h\s*/\s*24\s*(\d+)\s*jour\s*(\d+)\s*nuit\s*(\d+)",
            coverage_text,
            re.IGNORECASE,
        )
        if coverage:
            displayed_total, twenty_four_count, day_count, night_count = map(int, coverage.groups())
            if twenty_four_count == 0 and day_count == 0 and night_count == 0:
                raise ValueError(
                    "current source coverage explicitly reports zero classified day guards and no other classified duty type "
                    f"(displayed_total={displayed_total}, 24h/24=0, Jour=0, Nuit=0)"
                )

    collected_at = datetime.now(TZ).isoformat()
    output: list[CollectedRecord] = []
    seen: set[tuple[str, str, str, str]] = set()

    def add_record(name: str, text: str, address: str | None = None, phone_text: str | None = None) -> None:
        clean_name = re.sub(r"\s+", " ", name or "").strip(" :-–|•")
        if not clean_name or re.search(
            r"(?i)(?:pharmacie?s? de garde|pharmacie ouverte maintenant|dans les autres villes|liste mise a jour)",
            clean_name,
        ):
            return
        if (
            source.source_id == "pharmacies-docteurs-tanger"
            and re.search(r"(?i)\(\s*\d+\s+pharmacie?s?\s*\)\s*$", clean_name)
        ):
            # This source also renders neighborhood roll-ups such as
            # "Al Aouama (1 pharmacie)". They are not pharmacy identities and
            # can inherit the phone of the pharmacy listed elsewhere on the page.
            return
        if re.search(r"(?i)(?:informations? de garde divergent|donnees? divergentes|horaire divergent)", text):
            return
        duty = _duty_type(text)
        if duty not in ("day", "night", "24h", "weekend"):
            return
        if source.source_id == "annuaire-gratuit-tanger-day" and duty == "24h":
            # The source's current Garde Jour page explicitly reports zero
            # 24h/24 entries. Never let a page-level KPI leak into one card.
            if re.search(r"\b0\s*(?:ouvertes?\s*)?24\s*h\s*/?\s*24\b", page_text, re.I):
                return
        try:
            if source.source_id == "pharmacies-docteurs-tanger" and duty == "day":
                explicit_window = re.search(
                    r"(\d{1,2})\s*h\s*(\d{2})?\s*[–—-]\s*(\d{1,2})\s*h\s*(\d{2})?",
                    text,
                    re.I,
                )
                if explicit_window is None:
                    raise ValueError("Pharmacies Docteurs day card is missing its explicit local time window")
                sh, sm, eh, em = (
                    int(explicit_window.group(1)),
                    int(explicit_window.group(2) or 0),
                    int(explicit_window.group(3)),
                    int(explicit_window.group(4) or 0),
                )
                if not (0 <= sh <= 23 and 0 <= eh <= 23 and 0 <= sm <= 59 and 0 <= em <= 59):
                    raise ValueError("Pharmacies Docteurs day card has an invalid local time window")
                start_dt = datetime.combine(today, wall_time(sh, sm), TZ)
                end_dt = datetime.combine(today, wall_time(eh, em), TZ)
                if end_dt <= start_dt:
                    raise ValueError("Pharmacies Docteurs day card has a reversed or overnight window")
                start, end = start_dt.isoformat(), end_dt.isoformat()
            elif source.source_id == "annuaire-gratuit-tanger-day" and duty == "day":
                closing = re.search(
                    r"jusqu(?:['’]\s*)?[aà]\s*(\d{1,2})(?:\s*h\s*(\d{2})?)?",
                    text,
                    re.I,
                )
                if closing:
                    close_hour = int(closing.group(1))
                    close_minute = int(closing.group(2) or 0)
                    if 0 <= close_hour <= 23 and 0 <= close_minute <= 59:
                        start = datetime.combine(today, wall_time(9, 0), TZ).isoformat()
                        end = datetime.combine(today, wall_time(close_hour, close_minute), TZ).isoformat()
                    else:
                        start, end = _time_range(page_text, duty, today)
                else:
                    start, end = _time_range(page_text, duty, today)
            else:
                start, end = _time_range(page_text, duty, today)
            key = normalize_name(clean_name)
        except (ValueError, TypeError):
            return
        identity = (key, duty, start, end)
        if identity in seen:
            return
        seen.add(identity)
        phone = extract_phone(phone_text if phone_text else text)
        record_id = hashlib.sha256(
            f"{source.source_id}|{today.isoformat()}|{key}|{duty}|{start}|{end}".encode()
        ).hexdigest()
        output.append(CollectedRecord(
            city_slug=source.city_slug,
            pharmacy_name=clean_name if re.search(r"(?i)pharmacie|pharmacy", clean_name) else f"Pharmacie {clean_name}",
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
            address=(address or "").strip() or None,
            source_name=source.source_name or source.domain,
            lineage_group=source.lineage_group,
            extraction_mode=source.extraction_mode,
            verification_role=source.verification_role,
        ))

    # SIHA publishes its night roster as JSON-LD ItemList entries, not HTML cards.
    # Accept only an explicit split overnight interval for the current Morocco date:
    # 20:00-23:59 followed by 00:00-08:00 across the same validFrom/validThrough span.
    # Full-day 00:00-23:59 entries are deliberately ignored because their duty
    # classification is ambiguous on a /nuit page.
    if source.source_id == "sihamaroc-tanger-night" and source.city_slug == "tanger":
        siha_structured_count = 0
        expected_from = today.isoformat()
        expected_through = (today + timedelta(days=1)).isoformat()
        for script in soup.find_all("script", type="application/ld+json"):
            raw = script.string or script.get_text()
            if not raw:
                continue
            try:
                payload = json.loads(raw)
            except (TypeError, ValueError):
                continue
            objects = payload if isinstance(payload, list) else [payload]
            for top in objects:
                if not isinstance(top, dict):
                    continue
                candidates = [top]
                if isinstance(top.get("@graph"), list):
                    candidates.extend(item for item in top["@graph"] if isinstance(item, dict))
                for candidate in candidates:
                    if candidate.get("@type") != "ItemList":
                        continue
                    entries = candidate.get("itemListElement")
                    if not isinstance(entries, list):
                        continue
                    for entry in entries:
                        if not isinstance(entry, dict):
                            continue
                        pharmacy = entry.get("item") if isinstance(entry.get("item"), dict) else entry
                        if not isinstance(pharmacy, dict) or pharmacy.get("@type") != "Pharmacy":
                            continue
                        name = re.sub(r"\s+", " ", str(pharmacy.get("name") or "")).strip()
                        if not name or not re.search(r"(?i)\b(pharmacie|pharmacy)\b", name):
                            continue
                        specifications = pharmacy.get("specialOpeningHoursSpecification") or []
                        if isinstance(specifications, dict):
                            specifications = [specifications]
                        if not isinstance(specifications, list):
                            continue
                        intervals = set()
                        for specification in specifications:
                            if not isinstance(specification, dict):
                                continue
                            if (
                                specification.get("validFrom") != expected_from
                                or specification.get("validThrough") != expected_through
                            ):
                                continue
                            opens = str(specification.get("opens") or "")
                            closes = str(specification.get("closes") or "")
                            if re.fullmatch(r"\d{2}:\d{2}", opens) and re.fullmatch(r"\d{2}:\d{2}", closes):
                                intervals.add((opens, closes))
                        if ("20:00", "23:59") not in intervals or ("00:00", "08:00") not in intervals:
                            continue
                        key = normalize_name(name)
                        identity = (key, "night", today.isoformat(), "20:00-08:00")
                        if identity in seen:
                            continue
                        seen.add(identity)
                        start = datetime.combine(today, wall_time(20, 0), TZ)
                        end = datetime.combine(today + timedelta(days=1), wall_time(8, 0), TZ)
                        record_id = hashlib.sha256(
                            f"{source.source_id}|{today.isoformat()}|{key}|night|{start.isoformat()}|{end.isoformat()}".encode()
                        ).hexdigest()
                        output.append(CollectedRecord(
                            city_slug=source.city_slug,
                            pharmacy_name=name,
                            canonical_key=key,
                            duty_type="night",
                            starts_at=start.isoformat(),
                            ends_at=end.isoformat(),
                            collected_at=collected_at,
                            source_id=source.source_id,
                            source_domain=source.domain,
                            source_url=source.url,
                            source_record_id=record_id,
                            republish_allowed=False,
                            permission_evidence_url=None,
                            phone=extract_phone(str(pharmacy.get("telephone") or "")),
                            address=None,
                            source_name=source.source_name or source.domain,
                            lineage_group=source.lineage_group,
                            extraction_mode=source.extraction_mode,
                            verification_role=None,
                        ))
                        siha_structured_count += 1
        if siha_structured_count:
            return output

    # Structured first-party data is preferred when a source exposes an explicit,
    # dated pharmacy list (for example an application/json pharmacies payload).
    # Only the required atomic public facts are retained; the source document is not.
    structured_count = 0
    for script in soup.find_all("script", type="application/json"):
        raw = script.string or script.get_text()
        if not raw:
            continue
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict) or not isinstance(payload.get("pharmacies"), list):
            continue
        page_city = payload.get("city")
        page_city_slug = page_city.get("slug") if isinstance(page_city, dict) else None
        if page_city_slug and page_city_slug != source.city_slug:
            continue
        payload_date = parse_schedule_date(str(payload.get("latestDate", "")))
        if payload_date != today:
            continue
        for item in payload["pharmacies"]:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            duty = str(item.get("shiftType") or "").strip().casefold()
            if not name or duty not in {"day", "night", "24h", "weekend"}:
                continue
            try:
                key = normalize_name(name)
                start, end = _time_range(page_text, duty, today)
            except (TypeError, ValueError):
                continue
            phone = extract_phone(str(item.get("phone") or ""))
            address = str(item.get("address") or "").strip() or None
            identity = (key, duty, start, end)
            if identity in seen:
                continue
            seen.add(identity)
            record_id = hashlib.sha256(
                f"{source.source_id}|{today.isoformat()}|{key}|{duty}|{start}|{end}".encode()
            ).hexdigest()
            output.append(CollectedRecord(
                city_slug=source.city_slug,
                pharmacy_name=name if re.search(r"(?i)pharmacie|pharmacy", name) else f"Pharmacie {name}",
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
                address=address,
                source_name=source.source_name or source.domain,
                lineage_group=source.lineage_group,
                extraction_mode=source.extraction_mode,
                verification_role=source.verification_role,
            ))
            structured_count += 1
    if structured_count:
        return output

    # Semantic cards: relay, aggregator and business-directory layouts.
    for card in _candidate_cards(soup):
        heading = card.select_one("h2, h3, h4, strong, .pharmacy-name, .pharmacie-name")
        if heading is None:
            continue
        name = heading.get_text(" ", strip=True)
        text = card.get_text(" ", strip=True)
        address_node = card.select_one(".address, [itemprop='address'], address, .pharmacy-address")
        address = address_node.get_text(" ", strip=True) if address_node else None
        add_record(name, text, address)

    # Some city rosters use simple tables instead of semantic cards.
    for row in soup.select("table tr"):
        cells = row.find_all(["td", "th"], recursive=False)
        if len(cells) < 4:
            continue
        values = [cell.get_text(" ", strip=True) for cell in cells]
        name, address, phone_text, duty_text = values[:4]
        if re.search(r"(?i)pharmacie|pharmacy", name) and _duty_type(duty_text):
            add_record(name, duty_text, address, phone_text)

    # Compact heading containers are a fallback for markup without card classes.
    for heading in soup.find_all(["h2", "h3", "h4"]):
        name = heading.get_text(" ", strip=True)
        if not re.search(r"(?i)\b(pharmacie|pharmacy)\b", name):
            continue
        for parent in heading.parents:
            if getattr(parent, "name", None) in ("body", "html"):
                break
            text = parent.get_text(" ", strip=True)
            if len(text) > 900:
                break
            if _duty_type(text) and extract_phone(text):
                address_node = parent.select_one(".address, [itemprop='address'], address, .pharmacy-address")
                address = address_node.get_text(" ", strip=True) if address_node else None
                add_record(name, text, address)
                break

    if not output:
        raise ValueError("page contained no parseable duty cards or schedule rows")
    if undated:
        current_names = {normalize_name(item.pharmacy_name) for item in output}
        if not current_names or current_names == baseline_names:
            raise ValueError("undated source rejected: extracted pharmacy list is unchanged from yesterday")
        baseline_hash = hashlib.sha256("\n".join(sorted(baseline_names)).encode("utf-8")).hexdigest()
        current_hash = hashlib.sha256("\n".join(sorted(current_names)).encode("utf-8")).hexdigest()
        freshness_basis = f"anti_stale_diff:{previous_feed_date.isoformat()}:{baseline_hash}:{current_hash}"
        output = [replace(item, freshness_basis=freshness_basis) for item in output]
    return output
