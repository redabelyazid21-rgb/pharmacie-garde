from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

DutyType = Literal["day", "night", "24h", "weekend", "holiday"]
SourceTier = Literal["official_override", "multi_source_synthesis", "corroborated_syndicate_schedule"]
FeedStatus = Literal["available", "unavailable"]
TIMEZONE = "Africa/Casablanca"
SCHEMA_VERSION = "1.0.0"


@dataclass(frozen=True, slots=True)
class DutyEntry:
    city_slug: str
    pharmacy_name: str
    canonical_key: str
    duty_type: DutyType
    starts_at: str
    ends_at: str
    verified_at: str
    source_tier: SourceTier | None = None
    verification_status: Literal["verified"] | None = None
    phone: str | None = None
    address: str | None = None
    corroborated_by: tuple[str, ...] = ()
    source_ids: tuple[str, ...] = ()
    source_urls: tuple[str, ...] = ()
    source_record_ids: tuple[str, ...] = ()
    official_evidence: str | None = None
    reviewed_by: str | None = None
    contact_warnings: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()
    lineage_groups: tuple[str, ...] = ()
    freshness_evidence: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        for key in ("corroborated_by", "source_ids", "source_urls", "source_record_ids", "contact_warnings", "sources", "lineage_groups", "freshness_evidence"):
            result[key] = list(result[key])
        if result.get("verification_status") is None:
            result.pop("verification_status", None)
        if not result.get("freshness_evidence"):
            result.pop("freshness_evidence", None)
        return result

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "DutyEntry":
        allowed = {item.name for item in cls.__dataclass_fields__.values()}
        unknown = set(value) - allowed
        if unknown:
            raise ValueError(f"unknown DutyEntry fields: {sorted(unknown)}")
        copied = dict(value)
        for key in ("corroborated_by", "source_ids", "source_urls", "source_record_ids", "contact_warnings", "sources", "lineage_groups", "freshness_evidence"):
            if key in copied:
                copied[key] = tuple(copied[key])
        return cls(**copied)


@dataclass(frozen=True, slots=True)
class CityFeed:
    city_slug: str
    display_name: str
    date: str
    status: FeedStatus
    entries: tuple[DutyEntry, ...] = ()
    source_tier: SourceTier | None = None
    verified_at: str | None = None
    unavailable_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "city_slug": self.city_slug,
            "display_name": self.display_name,
            "date": self.date,
            "status": self.status,
            "source_tier": self.source_tier,
            "verified_at": self.verified_at,
            "unavailable_reason": self.unavailable_reason,
            "entries": [entry.to_dict() for entry in self.entries],
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "CityFeed":
        allowed = {"city_slug", "display_name", "date", "status", "source_tier", "verified_at", "unavailable_reason", "entries"}
        unknown = set(value) - allowed
        if unknown:
            raise ValueError(f"unknown CityFeed fields: {sorted(unknown)}")
        return cls(
            city_slug=value["city_slug"],
            display_name=value["display_name"],
            date=value["date"],
            status=value["status"],
            source_tier=value.get("source_tier"),
            verified_at=value.get("verified_at"),
            unavailable_reason=value.get("unavailable_reason"),
            entries=tuple(DutyEntry.from_dict(item) for item in value.get("entries", [])),
        )


@dataclass(frozen=True, slots=True)
class FeedDocument:
    date: str
    generated_at: str
    cities: dict[str, CityFeed]
    schema_version: str = SCHEMA_VERSION
    timezone: str = TIMEZONE
    source_tier: SourceTier | None = None
    verified_at: str | None = None
    service_notice: str = (
        "Call the pharmacy before travelling, especially at night. "
        "A duty listing is not real-time confirmation of opening or medicine stock."
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "timezone": self.timezone,
            "date": self.date,
            "generated_at": self.generated_at,
            "source_tier": self.source_tier,
            "verified_at": self.verified_at,
            "service_notice": self.service_notice,
            "cities": {key: self.cities[key].to_dict() for key in sorted(self.cities)},
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "FeedDocument":
        allowed = {"schema_version", "timezone", "date", "generated_at", "source_tier", "verified_at", "service_notice", "cities"}
        unknown = set(value) - allowed
        if unknown:
            raise ValueError(f"unknown FeedDocument fields: {sorted(unknown)}")
        return cls(
            schema_version=value.get("schema_version", SCHEMA_VERSION),
            timezone=value.get("timezone", TIMEZONE),
            date=value["date"],
            generated_at=value["generated_at"],
            source_tier=value.get("source_tier"),
            verified_at=value.get("verified_at"),
            service_notice=value.get("service_notice", ""),
            cities={key: CityFeed.from_dict(item) for key, item in value["cities"].items()},
        )


@dataclass(frozen=True, slots=True)
class FeedManifest:
    date: str
    generated_at: str
    latest_file: str
    size_bytes: int
    sha256: str
    schema_version: str = SCHEMA_VERSION
    status: str = "available"
    city_status: dict[str, str] = field(default_factory=dict)
    source_ids: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "date": self.date,
            "generated_at": self.generated_at,
            "latest_file": self.latest_file,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "status": self.status,
            "city_status": {key: self.city_status[key] for key in sorted(self.city_status)},
            "source_ids": sorted(self.source_ids),
        }


@dataclass(frozen=True, slots=True)
class CollectedRecord:
    """An untrusted source observation. Never publish this without fusion."""

    city_slug: str
    pharmacy_name: str
    canonical_key: str
    duty_type: DutyType
    starts_at: str
    ends_at: str
    collected_at: str
    source_id: str
    source_domain: str
    source_url: str
    source_record_id: str
    republish_allowed: bool = False
    permission_evidence_url: str | None = None
    phone: str | None = None
    address: str | None = None
    official: bool = False
    official_evidence: str | None = None
    reviewed_by: str | None = None
    source_name: str | None = None
    lineage_group: str | None = None
    extraction_mode: str = "factual_synthesis"
    verification_role: str | None = None
    freshness_basis: str | None = None
