# Duty Feed Schema Specification v1.1

## Purpose and compatibility

This is the static JSON contract intended for the read-only PharmaDwa Phase 4.4C consumer.

- Schema version: `1.0.0`
- Timezone: `Africa/Casablanca`
- Feed: `feeds/tanger-assilah/latest.json`
- Manifest: `feeds/tanger-assilah/manifest.json`
- JSON encoding: UTF-8, LF line endings, sorted keys, two-space indentation and one final LF.
- Integrity: SHA-256 over the exact bytes of `latest.json`.

## Atomic fact extraction and reuse gate

Public HTML and transient PDFs are used only to extract the atomic fields `name`, `phone`, `duty_type`, `city` and `duty_date`. The record additionally carries provenance metadata so factual synthesis can be audited. The producer does not persist source HTML, editorial text, page images or raw PDFs.

Extraction and publication are separate. Each external source must set `republish_allowed: true` and provide an HTTPS `permission_evidence_url` documenting the applicable reuse permission before its observation can enter the public feed. The current source registry keeps all external sources disabled for publication. Cross-source agreement does not replace this requirement.

A date must match the current `Africa/Casablanca` date. Stale, undated, blocked or malformed sources are isolated individually. Collection respects `robots.txt` and does not bypass access restrictions.

## latest.json envelope

| Field | Type | Rule |
|---|---|---|
| schema_version | string | Exactly `1.0.0` |
| timezone | string | Exactly `Africa/Casablanca` |
| date | YYYY-MM-DD | Morocco-local date of this feed |
| generated_at | RFC 3339 | Timezone-aware generation timestamp |
| source_tier | enum/null | Null if no single tier summarizes the feed |
| verified_at | RFC 3339/null | UTC timestamp of the latest accepted evidence check |
| service_notice | string | Must retain the call-before-travel warning |
| cities | object | Exactly `tanger` and `assilah` |

An unavailable city has an empty `entries` list and a non-empty reason. Tanger requires at least five accepted entries. Assilah remains unavailable until current, permitted, independent evidence exists; its schedule is never inferred from Tanger.

## DutyEntry

| Field | Type | Rule |
|---|---|---|
| city_slug | string | `tanger` or `assilah` |
| pharmacy_name | string | Non-empty display name |
| canonical_key | string | Deterministic normalized identity |
| duty_type | enum | `day`, `night`, `24h`, `weekend`, `holiday` |
| starts_at / ends_at | RFC 3339 | Timezone-aware; end strictly after start |
| verified_at | RFC 3339 | Must be UTC |
| source_tier | enum | `official_override` or `multi_source_synthesis` |
| phone | string/null | Canonical Moroccan `+212XXXXXXXXX` or null |
| address | string/null | Source-supported address; disagreements are suppressed |
| corroborated_by | string[] | Distinct source domains |
| sources | string[] | Source names/domains |
| lineage_groups | string[] | Distinct configured source lineages |
| source_ids | string[] | Source registry identifiers |
| source_urls | string[] | HTTPS source URLs; local PDF provenance is not publishable by default |
| source_record_ids | string[] | Stable observation hashes |
| official_evidence / reviewed_by | string/null | Required for official override |
| contact_warnings | string[] | Non-sensitive field-conflict warnings |

Synthesis requires every observation to have `republish_allowed: true` and a documented HTTPS permission-evidence URL, plus at least two distinct source domains and two explicitly configured lineage groups confirming the same city, normalized pharmacy identity (name or canonical phone), duty type and exact interval. Known mirrors of one upstream schedule must use the same `lineage_group`. Records with an unset lineage are not independent. Distinct hostnames alone do not prove independent origin.

Conflicting phone/address fields are suppressed. The validator rejects overlapping duty windows for the same pharmacy, even when duty labels differ.

## source_tier

- `official_override`: human-reviewed primary official circular with circular reference, HTTPS evidence URL, reviewer, verification timestamp and documented reuse permission.
- `multi_source_synthesis`: current factual observations from at least two permitted and independently configured source lineages that agree on identity and duty window. `verified_at` is UTC.

A secondary relay is never described as official solely because it attributes its data to a union or public body. Factual synthesis does not permit crawling where robots policy or access restrictions disallow it.

## Ephemeral PDF ingestion

PDF inputs may come from `raw_inbox/**/*.pdf` or explicitly configured HTTPS `pdf_urls`. Remote input must declare `Content-Type: application/pdf`. The maximum input size is 8 MB and the maximum page count is 60.

Each local or temporary PDF is removed in a `finally` block whether extraction succeeds, the schedule is stale or parsing fails. A post-cycle recursive check rejects leftover PDFs under `raw_inbox/`. No PDF or extracted page image enters Git or the public JSON feed.

## manifest.json

| Field | Type | Rule |
|---|---|---|
| schema_version | string | `1.0.0` |
| date | YYYY-MM-DD | Same as latest feed |
| generated_at | RFC 3339 | Timezone-aware timestamp |
| latest_file | string | `latest.json` |
| size_bytes | integer | Exact byte length |
| sha256 | hex string | SHA-256 of exact latest bytes |
| status | string | `available` or `unavailable` |
| city_status | object | Per-city status |
| source_ids | string[] | Sorted contributing identifiers |

Consumers must verify SHA-256 and compare `date` with the current Morocco-local date. A preserved prior feed must not be presented as today's schedule if its date is stale.

## Citizen safety

Display: **Call the pharmacy before travelling, especially at night.** The feed is informational; it is not real-time confirmation of opening and does not confirm medicine stock.
