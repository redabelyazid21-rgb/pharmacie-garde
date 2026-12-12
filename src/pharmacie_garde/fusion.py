from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import re
from zoneinfo import ZoneInfo

from pharmacie_garde.models import CityFeed, CollectedRecord, DutyEntry, FeedDocument, TIMEZONE
from pharmacie_garde.normalize import normalize_name, normalize_phone

CITY_NAMES = {"tanger": "Tanger", "assilah": "Assilah"}
TZ = ZoneInfo(TIMEZONE)


def _merge_contact(values: list[str | None]) -> tuple[str | None, bool]:
    normalized: dict[str, str] = {}
    for value in values:
        if value is None or not value.strip():
            continue
        normalized[" ".join(value.split()).casefold()] = value.strip()
    if len(normalized) == 1:
        return next(iter(normalized.values())), False
    if len(normalized) > 1:
        return None, True
    return None, False


def _aware_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("collected_at must be timezone-aware")
    return parsed


def _has_reuse_permission(record: CollectedRecord) -> bool:
    return bool(
        record.republish_allowed
        and record.permission_evidence_url
        and record.permission_evidence_url.startswith("https://")
    )


def _same_pharmacy(left: CollectedRecord, right: CollectedRecord) -> bool:
    if left.canonical_key and left.canonical_key == right.canonical_key:
        return True
    left_phone = normalize_phone(left.phone)
    right_phone = normalize_phone(right.phone)
    return bool(left_phone and right_phone and left_phone == right_phone)


def _verification_name_key(record: CollectedRecord) -> str:
    # Some directory rows append an Arabic display alias after the Latin pharmacy name.
    # Compare the normalized Latin identity on both sources, while requiring the phone too.
    latin_name = re.sub(r"[\u0600-\u06FF]+", " ", record.pharmacy_name)
    return normalize_name(latin_name)


def _verification_identity_matches(left: CollectedRecord, right: CollectedRecord) -> bool:
    try:
        left_name = _verification_name_key(left)
        right_name = _verification_name_key(right)
    except (TypeError, ValueError):
        return False
    left_phone = normalize_phone(left.phone)
    right_phone = normalize_phone(right.phone)
    return bool(left_name and left_name == right_name and left_phone and right_phone and left_phone == right_phone)


def _clusters(records: list[CollectedRecord]) -> list[list[CollectedRecord]]:
    """Connected components using normalized pharmacy name OR canonical Moroccan phone."""
    remaining = set(range(len(records)))
    output: list[list[CollectedRecord]] = []
    while remaining:
        first = remaining.pop()
        component = {first}
        frontier = [first]
        while frontier:
            current = frontier.pop()
            linked = {
                index for index in remaining
                if _same_pharmacy(records[current], records[index])
            }
            remaining.difference_update(linked)
            component.update(linked)
            frontier.extend(linked)
        output.append([records[index] for index in sorted(component)])
    return output


def fuse_records(
    records: list[CollectedRecord],
    *,
    allow_same_lineage_verification: bool = False,
) -> list[DutyEntry]:
    """Publish independent-lineage consensus; same-lineage verification is test-only and disabled in production."""
    official_records = [
        record for record in records
        if record.official
        and record.extraction_mode == "official_override"
        and _has_reuse_permission(record)
        and record.official_evidence
        and record.reviewed_by
    ]
    official_keys = {(record.city_slug, record.canonical_key) for record in official_records}
    output: list[DutyEntry] = []

    for record in official_records:
        output.append(DutyEntry(
            city_slug=record.city_slug,
            pharmacy_name=record.pharmacy_name,
            canonical_key=record.canonical_key,
            duty_type=record.duty_type,
            starts_at=record.starts_at,
            ends_at=record.ends_at,
            verified_at=_aware_datetime(record.collected_at).astimezone(timezone.utc).isoformat(),
            source_tier="official_override",
            phone=normalize_phone(record.phone),
            address=record.address,
            corroborated_by=(record.source_domain,),
            source_ids=(record.source_id,),
            source_urls=(record.source_url,),
            source_record_ids=(record.source_record_id,),
            official_evidence=record.official_evidence,
            reviewed_by=record.reviewed_by,
            sources=(record.source_name or record.source_domain,),
            lineage_groups=(record.lineage_group or record.source_domain,),
        ))

    windows: dict[tuple[str, str, str, str], list[CollectedRecord]] = defaultdict(list)
    for record in records:
        if record.official or (record.city_slug, record.canonical_key) in official_keys:
            continue
        if record.extraction_mode == "factual_synthesis":
            # Only atomic public facts are carried into DutyEntry; no source prose or raw content.
            pass
        elif record.extraction_mode == "full_republish" and _has_reuse_permission(record):
            pass
        else:
            # Unknown modes and official overrides without the separately reviewed path fail closed.
            continue
        if not record.source_url.startswith("https://"):
            continue
        if record.city_slug not in CITY_NAMES:
            continue
        windows[(
            record.city_slug,
            record.duty_type,
            record.starts_at,
            record.ends_at,
        )].append(record)

    verified_identities: set[tuple[str, str, str, str, str]] = set()
    for window_key, observations in windows.items():
        if not allow_same_lineage_verification:
            continue
        if window_key[0] != "tanger" or window_key[1] not in {"24h", "night", "weekend"}:
            continue
        local_duty_date = _aware_datetime(window_key[2]).astimezone(TZ).date()
        match_groups: dict[tuple[str, str], dict[tuple[str, str, str], CollectedRecord]] = defaultdict(dict)
        primaries = [record for record in observations if record.verification_role == "primary_extraction"]
        corroborators = [record for record in observations if record.verification_role == "verification_corroborator"]
        for primary in primaries:
            if primary.extraction_mode != "factual_synthesis" or not primary.source_url.startswith("https://"):
                continue
            if primary.city_slug != "tanger" or _aware_datetime(primary.collected_at).astimezone(TZ).date() != local_duty_date:
                continue
            primary_phone = normalize_phone(primary.phone)
            if not primary_phone:
                continue
            for corroborator in corroborators:
                if corroborator.extraction_mode != "factual_synthesis" or not corroborator.source_url.startswith("https://"):
                    continue
                if corroborator.city_slug != primary.city_slug or corroborator.source_domain.strip().lower() == primary.source_domain.strip().lower():
                    continue
                if not primary.lineage_group or primary.lineage_group.strip().casefold() != (corroborator.lineage_group or "").strip().casefold():
                    continue
                if _aware_datetime(corroborator.collected_at).astimezone(TZ).date() != local_duty_date:
                    continue
                if not _verification_identity_matches(primary, corroborator):
                    continue
                identity = (primary.canonical_key, primary_phone)
                for record in (primary, corroborator):
                    match_groups[identity][(record.source_domain.lower(), record.source_id, record.source_record_id)] = record

        for (canonical_key, phone), indexed in match_groups.items():
            group = list(indexed.values())
            domains = tuple(sorted({record.source_domain.strip().lower() for record in group if record.source_domain.strip()}))
            source_ids = tuple(sorted({record.source_id for record in group}))
            if len(domains) < 2 or len(source_ids) < 2:
                continue
            primary = sorted(
                (record for record in group if record.verification_role == "primary_extraction"),
                key=lambda item: (item.pharmacy_name.casefold(), item.source_id),
            )[0]
            # If an independent lineage corroborates this pharmacy/window, publish it
            # through the general two-lineage synthesis rather than the same-lineage tier.
            group_lineage = primary.lineage_group.strip().casefold() if primary.lineage_group else ""
            has_independent_match = any(
                candidate.source_id not in source_ids
                and candidate.lineage_group
                and candidate.lineage_group.strip().casefold() != group_lineage
                and _same_pharmacy(primary, candidate)
                for candidate in observations
            )
            if has_independent_match:
                continue
            verified_at = max(
                (_aware_datetime(record.collected_at) for record in group),
                key=lambda item: item.astimezone(timezone.utc),
            ).astimezone(timezone.utc).isoformat()
            names = {_verification_name_key(record) for record in group}
            output.append(DutyEntry(
                city_slug=window_key[0],
                pharmacy_name=primary.pharmacy_name,
                canonical_key=canonical_key,
                duty_type=window_key[1],
                starts_at=window_key[2],
                ends_at=window_key[3],
                verified_at=verified_at,
                source_tier="corroborated_syndicate_schedule",
                verification_status="verified",
                phone=phone,
                address=None,
                corroborated_by=domains,
                source_ids=source_ids,
                source_urls=tuple(sorted({record.source_url for record in group})),
                source_record_ids=tuple(sorted({record.source_record_id for record in group})),
                contact_warnings=("name_variant_normalized",) if len(names) > 1 else (),
                sources=tuple(sorted({record.source_name or record.source_domain for record in group})),
                lineage_groups=tuple(sorted({record.lineage_group for record in group if record.lineage_group})),
            ))
            verified_identities.add((window_key[0], phone, window_key[1], window_key[2], window_key[3]))

    for window_key, observations in windows.items():
        for group in _clusters(observations):
            domains = tuple(sorted({
                record.source_domain.strip().lower()
                for record in group if record.source_domain.strip()
            }))
            lineages = tuple(sorted({
                record.lineage_group.strip().casefold()
                for record in group
                if record.lineage_group and record.lineage_group.strip()
            }))
            # A mirror of the same upstream schedule is only one independent vote.
            if len(domains) < 2 or len(lineages) < 2:
                continue

            phone, phone_conflict = _merge_contact([normalize_phone(record.phone) for record in group])
            # Factual synthesis may publish only name, phone, duty type, city and date.
            # Addresses are retained only when an explicitly permissioned full republication
            # source contributes them to the corroborated cluster.
            address_records = [
                record for record in group
                if record.extraction_mode in {"full_republish", "official_override"}
            ]
            address, address_conflict = _merge_contact([record.address for record in address_records])
            names = {record.pharmacy_name.strip().casefold() for record in group if record.pharmacy_name.strip()}
            first = sorted(group, key=lambda item: (item.pharmacy_name.casefold(), item.source_id))[0]
            identity = (window_key[0], normalize_phone(first.phone) or "", window_key[1], window_key[2], window_key[3])
            if identity in verified_identities:
                continue
            verified_at = max(
                (_aware_datetime(record.collected_at) for record in group),
                key=lambda item: item.astimezone(timezone.utc),
            ).astimezone(timezone.utc).isoformat()

            warnings: list[str] = []
            if phone_conflict:
                warnings.append("phone_conflict_suppressed")
            if address_conflict:
                warnings.append("address_conflict_suppressed")
            if len(names) > 1:
                warnings.append("name_variant_normalized")

            output.append(DutyEntry(
                city_slug=window_key[0],
                pharmacy_name=first.pharmacy_name,
                canonical_key=first.canonical_key,
                duty_type=window_key[1],
                starts_at=window_key[2],
                ends_at=window_key[3],
                verified_at=verified_at,
                source_tier="multi_source_synthesis",
                phone=phone,
                address=address,
                corroborated_by=domains,
                source_ids=tuple(sorted({record.source_id for record in group})),
                source_urls=tuple(sorted({record.source_url for record in group})),
                source_record_ids=tuple(sorted({record.source_record_id for record in group})),
                contact_warnings=tuple(warnings),
                sources=tuple(sorted({record.source_name or record.source_domain for record in group})),
                lineage_groups=lineages,
                freshness_evidence=tuple(sorted({record.freshness_basis for record in group if record.freshness_basis})),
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
                slug, "No current multi-source factual consensus is available."
            ),
        )
    all_tiers = {item.source_tier for item in entries}
    tier = next(iter(all_tiers)) if len(all_tiers) == 1 else None
    tanger_entries = cities["tanger"].entries
    has_24h = any(item.duty_type in {"24h", "weekend"} for item in tanger_entries)
    service_notice = (
        "Call the pharmacy before travelling, especially at night. "
        "A duty listing is not real-time confirmation of opening or medicine stock."
    )
    if cities["tanger"].status == "available" and not has_24h:
        service_notice = (
            "Coverage note: no current 24h entries met the current verification threshold, and no continuous-weekend entries were verified. "
            "Their absence from this feed is not evidence that no 24h pharmacy exists. "
            "Call the pharmacy before travelling, especially at night. "
            "A duty listing is not real-time confirmation of opening or medicine stock."
        )
    return FeedDocument(
        date=feed_date,
        generated_at=generated_at,
        cities=cities,
        source_tier=tier,
        verified_at=max((item.verified_at for item in entries), default=None),
        service_notice=service_notice,
    )
