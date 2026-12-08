from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from datetime import datetime
from zoneinfo import ZoneInfo

from pharmacie_garde.models import CityFeed, CollectedRecord, DutyEntry, FeedDocument, TIMEZONE
from pharmacie_garde.normalize import normalize_phone

TZ = ZoneInfo(TIMEZONE)
CITY_NAMES = {"tanger": "Tanger", "assilah": "Assilah"}


def _merge_contact(values: list[str | None]) -> tuple[str | None, bool]:
    normalized = {}
    for value in values:
        if value is None or not value.strip():
            continue
        normalized[" ".join(value.split()).casefold()] = value.strip()
    if len(normalized) == 1:
        return next(iter(normalized.values())), False
    if len(normalized) > 1:
        return None, True
    return None, False


def fuse_records(records: list[CollectedRecord]) -> list[DutyEntry]:
    """Deduplicate identical windows; prefer official circulars; suppress conflicting contacts."""
    official_keys = {
        (record.city_slug, record.canonical_key)
        for record in records
        if record.official and record.republish_allowed
        and record.official_evidence and record.reviewed_by
        and record.permission_evidence_url
        and record.permission_evidence_url.startswith("https://")
    }
    selected = [
        record for record in records
        if record.official and record.republish_allowed
        and record.official_evidence and record.reviewed_by
        and record.permission_evidence_url
        and record.permission_evidence_url.startswith("https://")
    ]
    web_records = [
        record for record in records
        if not record.official
        and (record.city_slug, record.canonical_key) not in official_keys
    ]

    groups: dict[tuple, list[CollectedRecord]] = defaultdict(list)
    for record in web_records:
        groups[(
            record.city_slug, record.canonical_key, record.duty_type,
            record.starts_at, record.ends_at,
        )].append(record)

    output: list[DutyEntry] = []
    # Official overrides are authoritative for the identity for the full city/date.
    for record in selected:
        phone = normalize_phone(record.phone)
        output.append(DutyEntry(
            city_slug=record.city_slug,
            pharmacy_name=record.pharmacy_name,
            canonical_key=record.canonical_key,
            duty_type=record.duty_type,
            starts_at=record.starts_at,
            ends_at=record.ends_at,
            verified_at=record.collected_at,
            source_tier="official_override",
            phone=phone,
            address=record.address,
            corroborated_by=(record.source_domain,),
            source_ids=(record.source_id,),
            source_urls=(record.source_url,),
            source_record_ids=(record.source_record_id,),
            official_evidence=record.official_evidence,
            reviewed_by=record.reviewed_by,
        ))

    for key, group in groups.items():
        # Every contributing source must carry affirmative reuse permission and HTTPS evidence.
        if any(
            not record.republish_allowed
            or not record.permission_evidence_url
            or not record.permission_evidence_url.startswith("https://")
            for record in group
        ):
            continue
        domains = tuple(sorted({record.source_domain.lower() for record in group}))
        if len(domains) < 2:
            continue

        phone_values = [normalize_phone(record.phone) for record in group]
        phone, phone_conflict = _merge_contact(phone_values)
        address, address_conflict = _merge_contact([record.address for record in group])
        first = sorted(group, key=lambda item: (item.pharmacy_name.casefold(), item.source_id))[0]
        verified_at = max(
            (datetime.fromisoformat(record.collected_at) for record in group),
            key=lambda item: item.astimezone(TZ),
        ).astimezone(TZ).isoformat()
        warnings = []
        if phone_conflict:
            warnings.append("phone_conflict_suppressed")
        if address_conflict:
            warnings.append("address_conflict_suppressed")
        output.append(DutyEntry(
            city_slug=key[0],
            pharmacy_name=first.pharmacy_name,
            canonical_key=key[1],
            duty_type=key[2],
            starts_at=key[3],
            ends_at=key[4],
            verified_at=verified_at,
            source_tier="cross_verified_web",
            phone=phone,
            address=address,
            corroborated_by=domains,
            source_ids=tuple(sorted({record.source_id for record in group})),
            source_urls=tuple(sorted({record.source_url for record in group})),
            source_record_ids=tuple(sorted({record.source_record_id for record in group})),
            contact_warnings=tuple(warnings),
        ))

    return sorted(output, key=lambda item: (
        item.city_slug, item.starts_at, item.pharmacy_name.casefold(), item.duty_type
    ))


def build_document(
    entries: list[DutyEntry],
    feed_date: str,
    generated_at: str,
    unavailable_reasons: dict[str, str] | None = None,
) -> FeedDocument:
    unavailable_reasons = unavailable_reasons or {}
    cities = {}
    for slug, display in CITY_NAMES.items():
        city_entries = tuple(item for item in entries if item.city_slug == slug)
        tier_set = {item.source_tier for item in city_entries}
        tier = next(iter(tier_set)) if len(tier_set) == 1 else None
        verified = max((item.verified_at for item in city_entries), default=None)
        cities[slug] = CityFeed(
            city_slug=slug,
            display_name=display,
            date=feed_date,
            status="available" if city_entries else "unavailable",
            entries=city_entries,
            source_tier=tier,
            verified_at=verified,
            unavailable_reason=None if city_entries else unavailable_reasons.get(
                slug, "No current permitted, corroborated schedule was available."
            ),
        )
    all_tiers = {item.source_tier for item in entries}
    tier = next(iter(all_tiers)) if len(all_tiers) == 1 else None
    return FeedDocument(
        date=feed_date,
        generated_at=generated_at,
        cities=cities,
        source_tier=tier,
        verified_at=max((item.verified_at for item in entries), default=None),
    )
