from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from pharmacie_garde.models import CollectedRecord, TIMEZONE
from pharmacie_garde.normalize import normalize_name, normalize_phone

TZ = ZoneInfo(TIMEZONE)


def load_official_override(path: Path, today: date) -> list[CollectedRecord]:
    """Read a human-reviewed circular; empty/disabled templates yield no records."""
    value = json.loads(path.read_text(encoding="utf-8"))
    if value.get("enabled") is not True:
        return []
    required = (
        "source_code", "source_name", "publisher", "circular_reference",
        "evidence_url", "reuse_terms_evidence_url", "reviewed_by", "verified_at", "date",
    )
    missing = [key for key in required if not value.get(key)]
    if missing:
        raise ValueError(f"official override missing evidence fields: {missing}")
    if value.get("reuse_permission_confirmed") is not True:
        raise ValueError("official override reuse permission is not confirmed")
    if not value["evidence_url"].startswith("https://") or not value["reuse_terms_evidence_url"].startswith("https://"):
        raise ValueError("official circular and reuse evidence URLs must use HTTPS")
    if date.fromisoformat(value["date"]) != today:
        raise ValueError("official override date is stale or not today's Morocco date")
    verified = datetime.fromisoformat(value["verified_at"])
    if verified.tzinfo is None or verified.utcoffset() is None:
        raise ValueError("official override verified_at must be timezone-aware")
    if verified.astimezone(TZ).date() != today:
        raise ValueError("official override verification timestamp is not from today's Morocco date")

    output = []
    for index, item in enumerate(value.get("entries", [])):
        city = item.get("city_slug")
        if city not in ("tanger", "assilah"):
            raise ValueError(f"unsupported official override city at row {index}")
        name = str(item.get("pharmacy_name", "")).strip()
        key = normalize_name(name)
        start = datetime.fromisoformat(item["starts_at"])
        end = datetime.fromisoformat(item["ends_at"])
        if start.tzinfo is None or end.tzinfo is None or end <= start:
            raise ValueError(f"invalid override time window at row {index}")
        if start.astimezone(TZ).date() != today:
            raise ValueError("override start is not today in Africa/Casablanca")
        duty = item.get("duty_type")
        if duty not in ("day", "night", "24h", "weekend", "holiday"):
            raise ValueError(f"unsupported official duty type at row {index}")
        record_id = str(item.get("source_record_id") or f"{value['source_code']}:{index}")
        output.append(CollectedRecord(
            city_slug=city,
            pharmacy_name=name,
            canonical_key=key,
            duty_type=duty,
            starts_at=start.isoformat(),
            ends_at=end.isoformat(),
            collected_at=verified.isoformat(),
            source_id=str(value["source_code"]),
            source_domain="official.circular",
            source_url=value["evidence_url"],
            source_record_id=record_id,
            republish_allowed=True,
            permission_evidence_url=value["reuse_terms_evidence_url"],
            phone=normalize_phone(item.get("phone")),
            address=item.get("address"),
            official=True,
            official_evidence=f"{value['circular_reference']} ({value['evidence_url']})",
            reviewed_by=value["reviewed_by"],
            extraction_mode="official_override",
        ))
    if not output:
        raise ValueError("enabled official override contains no entries")
    return output
