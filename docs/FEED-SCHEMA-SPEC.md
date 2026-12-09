# Duty Feed Schema Specification v1.1

## Purpose and compatibility

This is the static JSON contract intended for the read-only PharmaDwa Phase 4.4C consumer.

- Schema version: `1.0.0`
- Timezone: `Africa/Casablanca`
- Feed: `feeds/tanger-assilah/latest.json`
- Manifest: `feeds/tanger-assilah/manifest.json`
- JSON encoding: UTF-8, LF line endings, sorted keys, two-space indentation and one final LF.
- Integrity: SHA-256 over the exact bytes of `latest.json`.

## Atomic fact extraction and publication modes

Public HTML and transient PDFs are used only to extract the atomic fields `name`, `phone`, `duty_type`, `city` and `duty_date`. The record additionally carries provenance metadata so factual synthesis can be audited. The producer does not persist source HTML, editorial text, page images or raw PDFs.

Publication behavior is mode-specific:

- factual_synthesis emits only the atomic public facts name, phone, duty_type, city and duty_date. It does not republish page prose, HTML, layout, images, addresses or PDF bytes. It does not require republish_allowed: true or a permission_evidence_url.
- Standard factual_synthesis publication requires the exact current Africa/Casablanca date, the same normalized pharmacy identity, duty type and exact time window, two distinct source domains and at least two explicitly independent lineage_group values.
- Exception for Tanger 24h/night only: a record from the configured primary extraction source can be published when the enabled verification corroborator matches the normalized Latin pharmacy name, canonical Moroccan phone, city, duty type, Morocco-local date and exact window across a distinct HTTPS domain. The resulting row uses source_tier corroborated_syndicate_schedule and verification_status verified. Both observations retain their shared upstream lineage as one lineage; they are not counted as independent lineage votes. The exception does not apply to day duties, Assilah, disabled sources, stale observations, missing phones or conflicting names/phones.
- full_republish and official_override remain fail-closed: they require republish_allowed: true and a documented HTTPS permission_evidence_url. Official overrides additionally require a primary circular, reviewer and human-review evidence.
- Known mirrors of the same upstream schedule are one lineage, not independent votes. Sources whose published terms prohibit automated extraction are excluded from the collector registry (currently Garde24 and Telecontact). In Tanger, tanger-duty-relay is explicitly configured as primary_extraction and pharmap-tanger as verification_corroborator. Their shared syndicat-pharmaciens-officine-tanger lineage cannot satisfy the generic independent-lineage quorum, but the designated 24h/night cross-check may verify a row under the separate corroborated_syndicate_schedule tier.

The source registry enables current Tanger factual-synthesis collectors. Assilah is evaluated independently and remains unavailable with entries: [] until its own current data satisfy the required independent-source quorum. Assilah availability does not gate Tanger publication, and Tanger data are never inferred into Assilah.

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

An unavailable city has an empty `entries` list and a non-empty reason. Tanger requires at least five accepted entries. Assilah remains unavailable until its own current, independently corroborated evidence exists; factual synthesis does not require reuse permission, and its schedule is never inferred from Tanger.

## DutyEntry

| Field | Type | Rule |
|---|---|---|
| city_slug | string | `tanger` or `assilah` |
| pharmacy_name | string | Non-empty display name |
| canonical_key | string | Deterministic normalized identity |
| duty_type | enum | `day`, `night`, `24h`, `weekend`, `holiday` |
| starts_at / ends_at | RFC 3339 | Timezone-aware; end strictly after start |
| verified_at | RFC 3339 | Must be UTC |
| source_tier | enum | `official_override`, `multi_source_synthesis` or `corroborated_syndicate_schedule` |
| phone | string/null | Canonical Moroccan `+212XXXXXXXXX` or null |
| verification_status | string/null | `verified` only for `corroborated_syndicate_schedule`; omitted for other tiers |
| address | string/null | Source-supported address; disagreements are suppressed |
| corroborated_by | string[] | Distinct source domains |
| sources | string[] | Source names/domains |
| lineage_groups | string[] | Configured source lineage(s); corroborated_syndicate_schedule records the single shared upstream lineage |
| source_ids | string[] | Source registry identifiers |
| source_urls | string[] | HTTPS source URLs; local PDF provenance is not publishable by default |
| source_record_ids | string[] | Stable observation hashes |
| official_evidence / reviewed_by | string/null | Required for official override |
| contact_warnings | string[] | Non-sensitive field-conflict warnings |

Standard factual_synthesis publication requires at least two distinct source domains and two explicitly configured independent lineage groups confirming the same city, normalized pharmacy identity, duty type and exact interval on the current Morocco-local date. The explicit Tanger 24h/night primary-corroborator exception instead requires an exact normalized name plus canonical phone match, same city, duty type, duty window and current local date across the configured primary and corroborator on two distinct HTTPS domains. That row is tagged verification_status verified and source_tier corroborated_syndicate_schedule; its shared upstream lineage is stored once and is not counted as an independent vote. The exception does not apply to day duties or Assilah. Both factual_synthesis paths do not require reuse-permission evidence because only atomic public facts are emitted. Records with an unset lineage are not independent. Distinct hostnames alone do not prove independent origin. full_republish and official_override continue to require republish_allowed: true plus a documented HTTPS permission-evidence URL.

Conflicting phone/address fields are suppressed. The validator rejects overlapping duty windows for the same pharmacy, even when duty labels differ.

## source_tier

- `official_override`: human-reviewed primary official circular with circular reference, HTTPS evidence URL, reviewer, verification timestamp and documented reuse permission.
- `multi_source_synthesis`: current atomic factual observations from at least two independent, explicitly configured source lineages and two source domains that agree on identity and exact duty window. This mode does not require reuse permission. verified_at is UTC.
- corroborated_syndicate_schedule: Tanger-only 24h/night observations with an exact normalized-name and canonical-phone match between the configured primary relay and active verification corroborator on the current Morocco-local date and exact window. Requires two distinct HTTPS source domains, one shared lineage_group, and verification_status verified. The shared schedule lineage is not represented as two independent votes.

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


## service_notice

The top-level service_notice always advises users to call the pharmacy before travelling and clarifies that a listing is not real-time confirmation of opening or medicine stock. When no 24h entry meets the applicable current verification threshold, the notice explicitly states that 24h coverage is not verified in the feed and that its absence is not proof that no 24h pharmacy exists.
