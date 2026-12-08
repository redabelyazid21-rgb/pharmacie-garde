# Duty Feed Schema Specification v1.0.0

## Purpose and compatibility

This contract is intended for the read-only consumer in PharmaDwa Phase 4.4C. It uses the same city slugs, duty types, IANA timezone and provenance-first rules. It is a public, static JSON feed; no runtime API is required.

- Schema version: \`1.0.0\`
- Timezone: \`Africa/Casablanca\`
- First feed path: \`feeds/tanger-assilah/latest.json\`
- Integrity path: \`feeds/tanger-assilah/manifest.json\`
- Encoding: UTF-8, LF line endings, sorted object keys, two-space indentation, one final LF.
- Hash: SHA-256 over the exact UTF-8 bytes of \`latest.json\`.

## latest.json envelope

Top-level fields:

| Field | Type | Rule |
|---|---|---|
| schema_version | string | Exactly \`1.0.0\` |
| timezone | string | Exactly \`Africa/Casablanca\` |
| date | YYYY-MM-DD | Morocco local calendar date of this feed |
| generated_at | RFC 3339 | Timezone-aware feed generation timestamp |
| source_tier | enum/null | Null when no city has a verified publishable feed |
| verified_at | RFC 3339/null | Null for unavailable bootstrap; set when the feed was checked against dated evidence |
| service_notice | string | Must retain the call-before-travel warning |
| cities | object | Must contain \`tanger\` and \`assilah\` |

Each city object contains \`city_slug\`, \`display_name\`, \`date\`, \`status\` (\`available\` or \`unavailable\`), \`source_tier\`, \`verified_at\`, \`unavailable_reason\`, and \`entries\`.

An unavailable city has an empty \`entries\` array and a non-empty reason. An available city must pass every provenance and quality gate. Tanger requires at least five publishable entries. Assilah may remain unavailable when no current source exists; no records are inferred from Tanger.

## DutyEntry

| Field | Type | Rule |
|---|---|---|
| city_slug | string | \`tanger\` or \`assilah\` |
| pharmacy_name | string | Non-empty display name |
| canonical_key | string | Deterministic normalized identity key |
| duty_type | enum | \`day\`, \`night\`, \`24h\`, \`weekend\`, \`holiday\` |
| starts_at / ends_at | RFC 3339 | Timezone-aware; end strictly after start |
| verified_at | RFC 3339 | Timestamp of the latest evidence check |
| source_tier | enum | \`official_override\` or \`cross_verified_web\` |
| phone | string/null | Canonical Moroccan \`+212XXXXXXXXX\` or null |
| address | string/null | Only source-supported address text |
| corroborated_by | string[] | Distinct source domains; minimum two for web tier |
| source_ids | string[] | Source registry identifiers |
| source_urls | string[] | HTTPS source page URLs |
| source_record_ids | string[] | Stable source-local observation hashes |
| official_evidence / reviewed_by | string/null | Required for official override |
| contact_warnings | string[] | Conflict/suppression notes; must not contain speculative values |

One pharmacy cannot have duplicate overlapping active time windows in the same city. Conflicting contact values are suppressed instead of arbitrarily choosing one. Records with unknown or unsupported duty labels are rejected.

## source_tier

- \`official_override\`: a human-reviewed primary official circular, with a circular reference, HTTPS evidence URL, reviewer, aware verification timestamp and explicit reuse permission evidence.
- \`cross_verified_web\`: at least two distinct source domains agree on the same city, normalized pharmacy identity, duty type and period; every contributing source must have documented permission to reuse the necessary factual fields.

A relay or directory does not become an official source merely because it says its data originated with a Syndicat or regional body. Cross-verification does not grant copyright/database permission.

## manifest.json

| Field | Type | Rule |
|---|---|---|
| schema_version | string | \`1.0.0\` |
| date | YYYY-MM-DD | Same as latest feed |
| generated_at | RFC 3339 | Aware timestamp |
| latest_file | string | Relative path \`latest.json\` |
| size_bytes | integer | Exact file size |
| sha256 | hex string | SHA-256 of exact latest bytes |
| status | string | \`available\` or \`unavailable\` |
| city_status | object | Per-city status |
| source_ids | string[] | Sorted contributing identifiers |

Consumers should verify SHA-256 before processing. A preserved previous feed may have an older date after a source outage; consumers must compare \`date\` with the current Morocco-local date and must not present a stale feed as today's schedule.

## Safety requirements

The citizen warning must be displayed: **Call the pharmacy before travelling, especially at night.** Duty data is not real-time confirmation of opening and does not confirm medicine stock. The feed is informational and does not replace official notices, telephone confirmation or healthcare advice.
