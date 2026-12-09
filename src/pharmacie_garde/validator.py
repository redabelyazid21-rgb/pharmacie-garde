from __future__ import annotations

import hashlib
import re
from urllib.parse import urlparse
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from pharmacie_garde.models import FeedDocument, SCHEMA_VERSION, TIMEZONE
from pharmacie_garde.normalize import normalize_phone

TZ = ZoneInfo(TIMEZONE)
ALLOWED_TIERS = {"official_override", "multi_source_synthesis", "corroborated_syndicate_schedule"}
ALLOWED_TYPES = {"day", "night", "24h", "weekend", "holiday"}
REQUIRED_CITIES = {"tanger", "assilah"}


def _aware(value: str, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field} must include a timezone offset")
    return parsed


def validate_document(document: FeedDocument, expected_date: date, minimum_tanger: int = 5) -> None:
    if document.schema_version != SCHEMA_VERSION:
        raise ValueError("unsupported feed schema version")
    if document.timezone != TIMEZONE:
        raise ValueError("feed timezone must be Africa/Casablanca")
    if document.date != expected_date.isoformat():
        raise ValueError("stale feed date; source must match today's Morocco-local date")
    generated = _aware(document.generated_at, "generated_at")
    if generated.astimezone(TZ).date() != expected_date:
        raise ValueError("generated_at does not fall on today's Morocco-local date")
    if set(document.cities) != REQUIRED_CITIES:
        raise ValueError("feed must contain exactly Tanger and Assilah city objects")
    # Tanger is the production launch gate. Assilah is validated independently below:
    # an unavailable Assilah object is valid and never blocks an otherwise valid Tanger feed.
    tanger = document.cities["tanger"]
    if tanger.status != "available" or len(tanger.entries) < minimum_tanger:
        raise ValueError(
            f"Tanger feed status={tanger.status}, entries={len(tanger.entries)}; minimum is {minimum_tanger}"
        )
    if document.verified_at is not None:
        top_verified = _aware(document.verified_at, "verified_at")
        if top_verified.utcoffset() != timedelta(0):
            raise ValueError("top-level verified_at must be UTC")
        if top_verified.astimezone(TZ).date() != expected_date:
            raise ValueError("top-level verified_at must be from today's Morocco-local date")
    if "Call the pharmacy before travelling" not in document.service_notice:
        raise ValueError("citizen call-before-travel warning is mandatory")

    for city_slug, city in document.cities.items():
        if city.city_slug != city_slug or city.date != expected_date.isoformat():
            raise ValueError(f"city identity/date mismatch for {city_slug}")
        if city.status not in ("available", "unavailable"):
            raise ValueError(f"invalid status for {city_slug}")
        if city.status == "unavailable":
            if city.entries:
                raise ValueError(f"unavailable city {city_slug} cannot have entries")
            if not city.unavailable_reason:
                raise ValueError(f"unavailable city {city_slug} needs a reason")
            if city.source_tier is not None or city.verified_at is not None:
                raise ValueError(f"unavailable city {city_slug} cannot claim source verification")
            continue
        if not city.entries:
            raise ValueError(f"available city {city_slug} must have entries")
        if city_slug == "tanger" and len(city.entries) < minimum_tanger:
            raise ValueError(f"Tanger feed has {len(city.entries)} entries; minimum is {minimum_tanger}")

        city_tiers = {entry.source_tier for entry in city.entries}
        expected_city_tier = next(iter(city_tiers)) if len(city_tiers) == 1 else None
        if city.source_tier != expected_city_tier:
            raise ValueError(f"city source_tier summary mismatch for {city_slug}")
        if city.verified_at is None:
            raise ValueError(f"available city {city_slug} needs verified_at")
        city_verified = _aware(city.verified_at, "city.verified_at")
        if city_verified.utcoffset() != timedelta(0):
            raise ValueError(f"city verified_at for {city_slug} must be UTC")
        if city_verified.astimezone(TZ).date() != expected_date:
            raise ValueError(f"city verified_at for {city_slug} must be from today's Morocco-local date")

        windows: dict[str, list[tuple[datetime, datetime, str]]] = {}
        for entry in city.entries:
            if entry.city_slug != city_slug:
                raise ValueError("entry city_slug does not match containing city")
            if not entry.pharmacy_name.strip() or not entry.canonical_key.strip():
                raise ValueError("pharmacy name and canonical key are required")
            if entry.duty_type not in ALLOWED_TYPES:
                raise ValueError(f"unsupported duty type: {entry.duty_type}")
            if entry.source_tier not in ALLOWED_TIERS:
                raise ValueError("every published record needs a recognized source_tier")
            start = _aware(entry.starts_at, "starts_at")
            end = _aware(entry.ends_at, "ends_at")
            verified = _aware(entry.verified_at, "verified_at")
            if end <= start:
                raise ValueError("duty end must be after duty start")
            if start.astimezone(TZ).date() != expected_date:
                raise ValueError("duty start must match the expected Morocco-local date")
            if verified.utcoffset() != timedelta(0):
                raise ValueError("record verified_at must be UTC")
            if verified.astimezone(TZ).date() != expected_date:
                raise ValueError("record verified_at must be from today's Morocco-local date")
            if not entry.source_ids or not entry.source_urls or not entry.source_record_ids or not entry.sources:
                raise ValueError("source identifiers, URLs, source names and record IDs are mandatory")
            if any(not (url.startswith("https://") or url.startswith("ephemeral://sha256/")) for url in entry.source_urls):
                raise ValueError("source URLs must be HTTPS or an ephemeral content-hash reference")
            if entry.source_tier == "multi_source_synthesis":
                if len(set(entry.corroborated_by)) < 2 or len(set(entry.source_ids)) < 2:
                    raise ValueError("multi_source_synthesis requires two distinct source domains")
                if len(set(entry.lineage_groups)) < 2:
                    raise ValueError("multi_source_synthesis requires two independent lineage groups")
            if entry.source_tier == "corroborated_syndicate_schedule":
                if city_slug != "tanger":
                    raise ValueError("corroborated_syndicate_schedule is Tanger-only")
                if entry.address is not None:
                    raise ValueError("corroborated factual entries cannot publish addresses")
                if entry.duty_type not in {"24h", "night"}:
                    raise ValueError("corroborated_syndicate_schedule is only valid for 24h/night duties")
                if entry.verification_status != "verified":
                    raise ValueError("corroborated syndicate entries must have verification_status=verified")
                if not entry.phone or normalize_phone(entry.phone) != entry.phone:
                    raise ValueError("corroborated syndicate entries require an exact normalized phone")
                if len(set(entry.corroborated_by)) < 2 or len(set(entry.source_ids)) < 2:
                    raise ValueError("corroborated syndicate entries require two distinct source domains and source IDs")
                if len({urlparse(url).netloc.lower() for url in entry.source_urls if url.startswith("https://")}) < 2:
                    raise ValueError("corroborated syndicate entries require two HTTPS source domains")
                if len(set(entry.lineage_groups)) != 1:
                    raise ValueError("corroborated syndicate entries must record their shared upstream lineage")
            elif entry.verification_status is not None:
                raise ValueError("verification_status=verified requires corroborated_syndicate_schedule tier")
            if entry.source_tier == "official_override":
                if not entry.official_evidence or not entry.reviewed_by:
                    raise ValueError("official_override requires circular evidence and reviewer")
                if not any(url.startswith("https://") for url in entry.source_urls):
                    raise ValueError("official_override requires an HTTPS evidence URL")
            if entry.phone and normalize_phone(entry.phone) != entry.phone:
                raise ValueError("phone must be normalized to +212 format or null")
            windows.setdefault(entry.canonical_key, []).append((start, end, entry.duty_type))

        # No same-pharmacy overlap, including overlaps between different duty labels.
        for canonical, slots in windows.items():
            slots.sort(key=lambda item: item[0])
            for previous, current in zip(slots, slots[1:]):
                if current[0] < previous[1]:
                    raise ValueError(f"overlapping duty windows for pharmacy key {canonical}")

        seen = set()
        for entry in city.entries:
            identity = (entry.canonical_key, entry.duty_type, entry.starts_at, entry.ends_at)
            if identity in seen:
                raise ValueError("duplicate pharmacy duty record")
            seen.add(identity)

    available = [entry for city in document.cities.values() for entry in city.entries]
    tiers = {entry.source_tier for entry in available}
    expected_tier = next(iter(tiers)) if len(tiers) == 1 else None
    if document.source_tier != expected_tier:
        raise ValueError("top-level source_tier must summarize the published entries")


def validate_manifest(latest_bytes: bytes, manifest: dict) -> None:
    digest = hashlib.sha256(latest_bytes).hexdigest()
    if manifest.get("sha256") != digest:
        raise ValueError("manifest SHA-256 does not match latest.json")
    if manifest.get("size_bytes") != len(latest_bytes):
        raise ValueError("manifest size_bytes does not match latest.json")
    if manifest.get("latest_file") != "latest.json":
        raise ValueError("manifest latest_file must be latest.json")
    if not re.fullmatch(r"[0-9a-f]{64}", str(manifest.get("sha256", ""))):
        raise ValueError("manifest contains an invalid SHA-256 value")
