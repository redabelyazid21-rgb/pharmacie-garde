from __future__ import annotations

from collections import defaultdict
from datetime import datetime, time as wall_time, timezone
import re
import unicodedata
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


def _distinctive_name_tokens(value: str) -> set[str]:
    """Return meaningful name tokens; omit generic pharmacy and neighborhood descriptors."""
    folded = unicodedata.normalize("NFKD", value.casefold())
    folded = "".join(char for char in folded if not unicodedata.combining(char))
    folded = folded.translate(str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه"}))
    tokens = set(re.findall(r"[a-z0-9\u0600-\u06ff]+", folded))
    ignored = {
        "pharmacie", "pharmacy", "phcie", "pharm", "phc", "grande", "grand",
        "petite", "al", "el", "de", "du", "des", "la", "le", "les", "ibn",
        "ben", "ouled", "صيدلية",
    }
    return {token for token in tokens if len(token) >= 5 and token not in ignored}


def deterministic_identity_match_kind(
    left: CollectedRecord,
    right: CollectedRecord,
) -> str | None:
    """Match only anchored identities: phone plus compatible name, or exact name without phone conflict."""
    if left.city_slug != right.city_slug:
        return None
    try:
        left_name = _verification_name_key(left)
        right_name = _verification_name_key(right)
    except (TypeError, ValueError):
        return None
    if not left_name or not right_name:
        return None

    left_phone = normalize_phone(left.phone)
    right_phone = normalize_phone(right.phone)
    if left_phone and right_phone and left_phone == right_phone:
        if left_name == right_name or _distinctive_name_tokens(left.pharmacy_name) & _distinctive_name_tokens(right.pharmacy_name):
            return "phone_anchored"

    if left_name == right_name:
        left_phone_present = bool((left.phone or "").strip())
        right_phone_present = bool((right.phone or "").strip())
        if left_phone_present and not left_phone:
            return None
        if right_phone_present and not right_phone:
            return None
        if left_phone and right_phone and left_phone != right_phone:
            return None
        return "name_anchored"
    return None


def _resolve_deterministic_shift(
    left: CollectedRecord,
    right: CollectedRecord,
    profile: dict,
) -> tuple[str, str, str] | None:
    """Resolve the exact common time interval; never widen either source's hours."""
    try:
        left_start, left_end = _aware_datetime(left.starts_at), _aware_datetime(left.ends_at)
        right_start, right_end = _aware_datetime(right.starts_at), _aware_datetime(right.ends_at)
    except (TypeError, ValueError):
        return None

    left_date = left_start.astimezone(TZ).date()
    right_date = right_start.astimezone(TZ).date()
    if left_date != right_date or left_end <= left_start or right_end <= right_start:
        return None

    if left.duty_type == right.duty_type:
        if left_start == right_start and left_end == right_end:
            return left.duty_type, left_start.astimezone(TZ).isoformat(), left_end.astimezone(TZ).isoformat()
        if left.duty_type == "day" and profile.get("allow_same_duty_type_day_intersection") is True:
            overlap_start = max(left_start, right_start).astimezone(TZ)
            overlap_end = min(left_end, right_end).astimezone(TZ)
            day_window = profile.get("resolved_day_window", ["09:00", "21:00"])
            if not isinstance(day_window, list) or len(day_window) != 2 or overlap_end <= overlap_start:
                return None
            try:
                day_start = datetime.combine(left_date, wall_time.fromisoformat(day_window[0]), TZ)
                day_end = datetime.combine(left_date, wall_time.fromisoformat(day_window[1]), TZ)
            except (TypeError, ValueError):
                return None
            # Publish only the explicitly configured common daytime interval;
            # never widen a source's hours to fit the other source.
            if overlap_start == day_start and overlap_end == day_end:
                return "day", overlap_start.isoformat(), overlap_end.isoformat()
        return None

    allowed_pair = profile.get("allowed_duty_type_pair", ["24h", "day"])
    if set((left.duty_type, right.duty_type)) != {"24h", "day"}:
        return None
    if set(allowed_pair) != {"24h", "day"} or profile.get("resolved_duty_type") != "day":
        return None
    if profile.get("window_policy") != "intersection":
        return None

    overlap_start = max(left_start, right_start).astimezone(TZ)
    overlap_end = min(left_end, right_end).astimezone(TZ)
    if overlap_end <= overlap_start:
        return None

    resolved_type = str(profile.get("resolved_duty_type", "day"))
    if resolved_type == "day":
        day_window = profile.get("resolved_day_window", ["09:00", "21:00"])
        if not isinstance(day_window, list) or len(day_window) != 2:
            return None
        try:
            day_start = datetime.combine(left_date, wall_time.fromisoformat(day_window[0]), TZ)
            day_end = datetime.combine(left_date, wall_time.fromisoformat(day_window[1]), TZ)
        except (TypeError, ValueError):
            return None
        if overlap_start != day_start or overlap_end != day_end:
            return None

    return resolved_type, overlap_start.isoformat(), overlap_end.isoformat()


def _fuse_deterministic_profile(
    records: list[CollectedRecord],
    profile: dict | None,
) -> tuple[list[DutyEntry], set[tuple[str, str]]]:
    """Build unique two-lineage matches from one explicitly configured source pair."""
    if not isinstance(profile, dict) or not profile.get("enabled"):
        return [], set()
    source_ids = profile.get("source_ids")
    expected_lineages = profile.get("expected_lineage_groups")
    expected_domains = profile.get("expected_domains")
    city_slug = profile.get("city_slug")
    if (
        not isinstance(source_ids, list)
        or len(source_ids) != 2
        or source_ids[0] == source_ids[1]
        or not isinstance(expected_lineages, list)
        or len(expected_lineages) != 2
        or not all(isinstance(value, str) and value.strip() for value in expected_lineages)
        or len({value.strip().casefold() for value in expected_lineages}) != 2
        or not isinstance(expected_domains, list)
        or len(expected_domains) != 2
        or not all(isinstance(value, str) and value.strip() for value in expected_domains)
        or len({value.strip().casefold() for value in expected_domains}) != 2
        or not isinstance(city_slug, str)
        or not city_slug
    ):
        return [], set()

    expected_lineages = [value.strip().casefold() for value in expected_lineages]
    expected_domains = [value.strip().casefold() for value in expected_domains]
    profile_source_ids = set(source_ids)
    protected_record_keys = {
        (record.source_id, record.source_record_id)
        for record in records
        if record.source_id in profile_source_ids
    }
    left_records = [(index, record) for index, record in enumerate(records) if record.source_id == source_ids[0]]
    right_records = [(index, record) for index, record in enumerate(records) if record.source_id == source_ids[1]]
    edges: list[tuple[int, int, tuple[str, str, str]]] = []
    left_degree: dict[int, int] = defaultdict(int)
    right_degree: dict[int, int] = defaultdict(int)

    for left_index, left in left_records:
        if left.city_slug != city_slug or not left.source_url.startswith("https://"):
            continue
        for right_index, right in right_records:
            if right.city_slug != city_slug or not right.source_url.startswith("https://"):
                continue
            left_lineage = (left.lineage_group or "").strip().casefold()
            right_lineage = (right.lineage_group or "").strip().casefold()
            left_domain = left.source_domain.strip().casefold()
            right_domain = right.source_domain.strip().casefold()
            if (
                left_lineage != expected_lineages[0]
                or right_lineage != expected_lineages[1]
                or left_domain != expected_domains[0]
                or right_domain != expected_domains[1]
                or left_lineage == right_lineage
                or left_domain == right_domain
            ):
                continue

            identity_kind = deterministic_identity_match_kind(left, right)
            if identity_kind is None:
                continue
            resolved_window = _resolve_deterministic_shift(left, right, profile)
            if resolved_window is None:
                continue

            if profile.get("require_current_collected_at", True):
                try:
                    duty_date = _aware_datetime(left.starts_at).astimezone(TZ).date()
                    left_collected = _aware_datetime(left.collected_at).astimezone(TZ).date()
                    right_collected = _aware_datetime(right.collected_at).astimezone(TZ).date()
                except (TypeError, ValueError):
                    continue
                if left_collected != duty_date or right_collected != duty_date:
                    continue

            edges.append((left_index, right_index, resolved_window))
            left_degree[left_index] += 1
            right_degree[right_index] += 1

    output: list[DutyEntry] = []
    for left_index, right_index, resolved_window in edges:
        if profile.get("require_unique_one_to_one", True):
            if left_degree[left_index] != 1 or right_degree[right_index] != 1:
                continue
        left, right = records[left_index], records[right_index]
        display_record = min(
            (left, right),
            key=lambda item: (
                len(_distinctive_name_tokens(item.pharmacy_name)),
                len(item.pharmacy_name),
                item.pharmacy_name.casefold(),
                item.source_id,
            ),
        )
        duty_type, starts_at, ends_at = resolved_window
        verified_at = max(
            (_aware_datetime(left.collected_at), _aware_datetime(right.collected_at)),
            key=lambda item: item.astimezone(timezone.utc),
        ).astimezone(timezone.utc).isoformat()
        warnings: list[str] = []
        if _verification_name_key(left) != _verification_name_key(right):
            warnings.append("name_variant_normalized")
        if not normalize_phone(left.phone) or not normalize_phone(right.phone):
            warnings.append("phone_missing_on_one_source")

        domains = tuple(sorted({left.source_domain.strip().lower(), right.source_domain.strip().lower()}))
        output.append(DutyEntry(
            city_slug=city_slug,
            pharmacy_name=display_record.pharmacy_name,
            canonical_key=normalize_name(display_record.pharmacy_name),
            duty_type=duty_type,
            starts_at=starts_at,
            ends_at=ends_at,
            verified_at=verified_at,
            source_tier="multi_source_synthesis",
            phone=normalize_phone(left.phone) or normalize_phone(right.phone),
            address=None,
            corroborated_by=domains,
            source_ids=tuple(sorted({left.source_id, right.source_id})),
            source_urls=tuple(sorted({left.source_url, right.source_url})),
            source_record_ids=tuple(sorted({left.source_record_id, right.source_record_id})),
            contact_warnings=tuple(warnings),
            sources=tuple(sorted({left.source_name or left.source_domain, right.source_name or right.source_domain})),
            lineage_groups=tuple(sorted({left.lineage_group.strip().casefold(), right.lineage_group.strip().casefold()})),
        ))
    return output, protected_record_keys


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
    deterministic_profile: dict | None = None,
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
    deterministic_entries, deterministic_source_records = _fuse_deterministic_profile(
        records, deterministic_profile
    )
    output: list[DutyEntry] = list(deterministic_entries)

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
        if (record.source_id, record.source_record_id) in deterministic_source_records:
            # Do not let ambiguous or rejected deterministic-pair observations
            # fall back to the looser generic name/phone clustering path.
            continue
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
