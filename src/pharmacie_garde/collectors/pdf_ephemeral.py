from __future__ import annotations

import hashlib
import logging
import re
import tempfile
from datetime import date, datetime, time as wall_time, timedelta
from pathlib import Path
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser
from zoneinfo import ZoneInfo

import requests
from pypdf import PdfReader

from pharmacie_garde.collectors.base import SourceConfig, parse_schedule_date
from pharmacie_garde.models import CollectedRecord, TIMEZONE
from pharmacie_garde.normalize import extract_phone, normalize_name, strip_phone

LOG = logging.getLogger(__name__)
TZ = ZoneInfo(TIMEZONE)
MAX_PDF_BYTES = 8_000_000
MAX_PDF_PAGES = 60


def _records_from_text(
    text: str,
    source: SourceConfig,
    today: date,
    source_url: str,
) -> list[CollectedRecord]:
    dated = parse_schedule_date(text[:12000])
    if dated != today:
        raise ValueError(f"stale or undated PDF: date={dated!s}; expected {today.isoformat()}")

    lines = [re.sub(r"\s+", " ", line).strip(" |\t") for line in text.splitlines()]
    output: list[CollectedRecord] = []
    current_type: str | None = None

    for index, line in enumerate(lines):
        lowered = line.casefold()
        compact = lowered.replace(" ", "")
        detected = None
        if "24h/24" in compact or "24h" in compact or "24 heures" in lowered:
            detected = "24h"
        elif "garde de jour" in lowered or re.search(r"\bjour\b", lowered) or re.search(r"\bday\b", lowered):
            detected = "day"
        elif "garde de nuit" in lowered or re.search(r"\bnuit\b", lowered) or re.search(r"\bnight\b", lowered):
            detected = "night"
        elif "week-end" in lowered or "weekend" in lowered:
            detected = "weekend"
        if detected:
            current_type = detected

        match = re.search(r"\b(?:pharmacie|phcie|pharmacy)\b\s*:?\s*(.+)", line, re.I)
        if not match:
            continue
        name = strip_phone(match.group(1))
        name = re.sub(r"(?i)\b(?:24\s*h(?:/24)?|jour|nuit|day|night)\b.*$", "", name).strip(" :-–|")
        if len(name) < 3 or re.search(r"(?i)(?:de garde|liste|horaire|tanger|assilah|asilah)$", name):
            continue
        duty = detected or current_type
        if duty not in {"day", "night", "24h", "weekend"}:
            continue

        try:
            key = normalize_name(name)
        except (TypeError, ValueError):
            continue
        phone = extract_phone(" ".join(lines[index:index + 3]))

        if duty in {"24h", "weekend"}:
            start = datetime.combine(today, wall_time(9, 0), TZ)
            end = datetime.combine(today + timedelta(days=1), wall_time(9, 0), TZ)
        elif duty == "day":
            start = datetime.combine(today, wall_time(9, 0), TZ)
            end = datetime.combine(today, wall_time(21, 0), TZ)
        else:
            start = datetime.combine(today, wall_time(21, 0), TZ)
            end = datetime.combine(today + timedelta(days=1), wall_time(9, 0), TZ)

        record_id = hashlib.sha256(
            f"{source.source_id}|{today.isoformat()}|{key}|{duty}|{start.isoformat()}|{end.isoformat()}".encode()
        ).hexdigest()
        output.append(CollectedRecord(
            city_slug=source.city_slug,
            pharmacy_name=f"Pharmacie {name}",
            canonical_key=key,
            duty_type=duty,
            starts_at=start.isoformat(),
            ends_at=end.isoformat(),
            collected_at=datetime.now(TZ).isoformat(),
            source_id=source.source_id,
            source_domain=source.domain,
            source_url=source_url,
            source_record_id=record_id,
            republish_allowed=source.republish_allowed,
            permission_evidence_url=source.permission_evidence_url,
            phone=phone,
            source_name=source.source_name or source.domain,
            lineage_group=source.lineage_group,
            extraction_mode=source.extraction_mode,
        ))

    if not output:
        raise ValueError("current-dated PDF contained no parseable atomic pharmacy records")
    return output


class EphemeralPDFCollector:
    """Read only schedule facts; every local/temp input is unlinked in finally."""

    user_agent = "pharmacie-garde/1.1 (+https://github.com/redabelyazid21-rgb/pharmacie-garde)"

    def __init__(
        self,
        sources: list[SourceConfig],
        inbox: Path,
        session: requests.Session | None = None,
    ):
        self.sources = sources
        self.inbox = inbox
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": self.user_agent})

    @staticmethod
    def _read(
        path: Path,
        source: SourceConfig,
        today: date,
        source_url: str | None = None,
    ) -> list[CollectedRecord]:
        try:
            if not path.is_file() or path.stat().st_size > MAX_PDF_BYTES:
                raise ValueError("PDF is missing or exceeds the 8 MB safety cap")
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            with path.open("rb") as handle:
                if handle.read(5) != b"%PDF-":
                    raise ValueError("input does not have a PDF signature")
            reader = PdfReader(str(path), strict=False)
            if not reader.pages or len(reader.pages) > MAX_PDF_PAGES:
                raise ValueError("PDF page count is outside the configured safety limit")
            text = "\n".join(page.extract_text() or "" for page in reader.pages)
            provenance = source_url or f"ephemeral://sha256/{digest}"
            return _records_from_text(text, source, today, provenance)
        finally:
            path.unlink(missing_ok=True)

    def _robots_allowed(self, url: str) -> bool:
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.hostname:
            return False
        origin = f"{parsed.scheme}://{parsed.netloc}"
        try:
            response = self.session.get(f"{origin}/robots.txt", timeout=(5, 10))
            try:
                if response.status_code in (404, 410):
                    return True
                response.raise_for_status()
                parser = RobotFileParser()
                parser.set_url(f"{origin}/robots.txt")
                parser.parse(response.text.splitlines())
                return parser.can_fetch(self.user_agent, url)
            finally:
                response.close()
        except requests.RequestException:
            return False

    def collect(self, today: date) -> list[CollectedRecord]:
        self.inbox.mkdir(parents=True, exist_ok=True)
        output: list[CollectedRecord] = []

        # Local PDF facts use one shared local lineage until independently corroborated.
        local_files = sorted(
            path for path in self.inbox.rglob("*")
            if path.is_file() and path.suffix.lower() == ".pdf"
        )
        for path in local_files:
            try:
                if path.stat().st_size > MAX_PDF_BYTES:
                    raise ValueError("local PDF exceeds the 8 MB safety cap")
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                stem = path.stem.casefold()
                city_slug = "assilah" if ("assilah" in stem or "asilah" in stem) else "tanger"
                local_source = SourceConfig(
                    source_id=f"local-pdf-{digest[:16]}",
                    domain="local.raw_inbox",
                    city_slug=city_slug,
                    collector="pdf",
                    url=f"ephemeral://sha256/{digest}",
                    enabled=True,
                    republish_allowed=False,
                    permission_evidence_url=None,
                    extraction_mode="factual_synthesis",
                    lineage_group="local.raw_inbox",
                    source_name="Ephemeral local PDF",
                )
                output.extend(self._read(path, local_source, today))
            except Exception as exc:
                LOG.warning("ephemeral local PDF rejected and purged (%s): %s", path.name, exc)
            finally:
                path.unlink(missing_ok=True)

        for source in self.sources:
            if not source.enabled or source.collector != "pdf" or source.extraction_mode not in {"factual_synthesis", "full_republish"}:
                continue
            for url in source.pdf_urls:
                path: Path | None = None
                response = None
                try:
                    if not self._robots_allowed(url):
                        raise RuntimeError("robots.txt denies or cannot authorize PDF access")
                    response = self.session.get(
                        url, timeout=(5, 20), stream=True, allow_redirects=False
                    )
                    response.raise_for_status()
                    content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                    if content_type != "application/pdf":
                        raise ValueError(f"expected application/pdf, got {content_type or 'missing Content-Type'}")
                    declared_size = response.headers.get("Content-Length")
                    if declared_size and int(declared_size) > MAX_PDF_BYTES:
                        raise ValueError("PDF exceeds the 8 MB safety cap")

                    with tempfile.NamedTemporaryFile(
                        prefix="pharmacie-garde-", suffix=".pdf", delete=False
                    ) as temporary:
                        path = Path(temporary.name)
                        size = 0
                        for chunk in response.iter_content(64 * 1024):
                            if not chunk:
                                continue
                            size += len(chunk)
                            if size > MAX_PDF_BYTES:
                                raise ValueError("PDF exceeds the 8 MB safety cap")
                            temporary.write(chunk)

                    pdf_source = SourceConfig(
                        source_id=source.source_id,
                        domain=source.domain,
                        city_slug=source.city_slug,
                        collector="pdf",
                        url=url,
                        enabled=True,
                        republish_allowed=source.republish_allowed,
                        permission_evidence_url=source.permission_evidence_url,
                        extraction_mode=source.extraction_mode,
                        pdf_urls=(url,),
                        lineage_group=source.lineage_group,
                        source_name=source.source_name or source.domain,
                    )
                    output.extend(self._read(path, pdf_source, today, url))
                except Exception as exc:
                    LOG.warning("ephemeral remote PDF rejected (%s): %s", source.source_id, exc)
                finally:
                    if response is not None:
                        response.close()
                    if path is not None:
                        path.unlink(missing_ok=True)

        leftovers = [
            path for path in self.inbox.rglob("*")
            if path.is_file() and path.suffix.lower() == ".pdf"
        ]
        if leftovers:
            for path in leftovers:
                path.unlink(missing_ok=True)
            raise RuntimeError(
                f"PDF purge invariant failed: removed {len(leftovers)} leftover file(s)"
            )
        return output
