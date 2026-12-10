# pharmacie-garde

**Automated daily duty schedule producer and validator for Moroccan pharmacies (0 DH Edge Feed)**

[![CI](https://github.com/redabelyazid21-rgb/pharmacie-garde/actions/workflows/ci.yml/badge.svg)](https://github.com/redabelyazid21-rgb/pharmacie-garde/actions/workflows/ci.yml)

Public, reproducible JSON feeds for Moroccan pharmacy duty schedules. The first supported area is **Tanger-Assilah**.

## Public feed

- Latest snapshot: [latest.json](https://raw.githubusercontent.com/redabelyazid21-rgb/pharmacie-garde/main/feeds/tanger-assilah/latest.json)
- Integrity manifest: [manifest.json](https://raw.githubusercontent.com/redabelyazid21-rgb/pharmacie-garde/main/feeds/tanger-assilah/manifest.json)
- 10 Dec 2026 daytime-source audit: [TANGER-DAY-SOURCE-AUDIT-2026-12-10.md](docs/TANGER-DAY-SOURCE-AUDIT-2026-12-10.md)
- Schema: [FEED-SCHEMA-SPEC.md](docs/FEED-SCHEMA-SPEC.md)
- Raw documents are never committed. `raw_inbox/`, PDF files and image files are ignored.

## v1.1 factual-synthesis pipeline

The source registry uses `extraction_mode: factual_synthesis`. Collectors extract only atomic schedule facts: pharmacy name, phone, duty type, city and duty date. The pipeline does not persist page HTML, editorial copy, screenshots or PDF bytes.

The Tanger relay and Pharmap mirror share one lineage group and can never count as two independent votes. Automated collection is disabled for sources whose published terms prohibit robots or systematic extraction (currently Garde24 and Telecontact). **Factual synthesis is not full republication.** In factual_synthesis, the collector emits only atomic public schedule facts (name, phone, duty type, city and duty date); it never republishes page prose, HTML, layout, images or PDF bytes. Publication requires a current Morocco-local date and exact duty-window agreement. Standard multi_source_synthesis requires two distinct source domains and two explicitly independent lineage groups. A designated Tanger 24h/night primary-extraction record may instead be published only after the explicitly configured Pharmap verification corroborator matches its normalized name, canonical phone, city, duty type, local date and window across a distinct HTTPS domain; that path records its shared upstream lineage once and marks the row verified. This mode does not require a republish_allowed flag or permission-evidence URL. full_republish and official_override remain fail-closed and require documented HTTPS reuse evidence; official overrides also require human review.

A source must carry today's exact Morocco-local schedule date. A stale, undated, blocked or malformed source is isolated while the remaining collectors continue. Collection respects HTTPS and `robots.txt`; an explicit robots denial or an unavailable robots policy fails closed.

The fusion engine groups the same pharmacy by normalized name or canonical Moroccan phone and requires agreement on city, duty type and exact duty interval. A `multi_source_synthesis` record requires at least two source domains **and** two explicitly configured independent lineage groups. Known mirrors of the same upstream schedule must share a `lineage_group`; they never count as independent votes. For Tanger `24h` and `night` duty only, the configured primary relay is separately checked against the active Pharmap corroborator: normalized pharmacy name, canonical Moroccan phone, duty type, city, exact Morocco-local duty date and duty window must match. A successful match is published as `source_tier: corroborated_syndicate_schedule` with `verification_status: verified`; the shared Syndicat lineage is recorded as one lineage, not misrepresented as independent votes. Missing or conflicting names/phones, stale observations, disabled sources or same-domain copies do not verify. Conflicting contact fields are suppressed rather than guessed.

## Ephemeral PDF ingestion

- Local PDFs can be dropped into `raw_inbox/` for ephemeral extraction and immediate deletion.
- Public PDF URLs can be explicitly listed under a PDF source's `pdf_urls` array in `config/sources.json`.
- Remote downloads require HTTPS and `Content-Type: application/pdf`; the default limits are 8 MB and 60 pages.
- Text is extracted in memory. Local and temporary files are removed in `finally`, including stale-date and parse failures.
- Every collection cycle recursively checks `raw_inbox/` and fails if a PDF remains.
- Local PDF facts are not published unless the source itself has a documented and configured reuse basis.

The Le Journal de Tanger PDF candidate remains disabled until a current dated PDF URL is identified. An old weekly issue is never treated as today's duty list.

## 0 DH architecture and daily schedule

- **GitHub repository + GitHub Actions**: scheduled collection, validation, tests and commits; no paid server, database, scraping service or API key.
- **Python + Requests + BeautifulSoup + pypdf**: bounded public-page access and ephemeral PDF text extraction.
- **Deterministic JSON + SHA-256**: integrity metadata in `manifest.json`.
- **Fail-closed publisher**: stale, undersized, overlapping, unpermitted or conflicting results never replace the last valid feed.

`.github/workflows/daily-duty-sync.yml` runs at **07:35 UTC** and **19:10 UTC**, plus manual `workflow_dispatch`. Morocco dates and timestamps are evaluated with `zoneinfo.ZoneInfo('Africa/Casablanca')`; cron itself remains UTC. GitHub Actions usage is subject to the repository owner's plan and quotas.

## Provenance and citizen safety

Every entry has `source_tier`, UTC `verified_at`, `sources`, `source_ids`, `source_urls`, `source_record_ids`, `lineage_groups` and `corroborated_by`. Official overrides remain a separate human-reviewed path and require a primary circular, reviewer, HTTPS evidence and documented reuse permission.

**Call the pharmacy before travelling, especially at night.** A duty listing is not real-time confirmation that a pharmacy is open or that a medicine is in stock.

## Run locally

Python 3.11+:

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m unittest discover -s tests -v
python -m pharmacie_garde bootstrap
python -m pharmacie_garde sync
python -m pharmacie_garde verify
```

A safe `sync` may leave the feed unchanged while current dated evidence or the required corroboration is missing. This is intentional; the producer never fabricates schedules.

## Project map

- `src/pharmacie_garde/models.py`: feed and observation records
- `collectors/base.py`: HTTPS transport, robots policy, date checks and HTML atomic-fact extraction
- `collectors/pdf_ephemeral.py`: temporary PDF extraction and mandatory purge
- `fusion.py`: identity clustering, reuse gate, independent-lineage consensus and provenance
- `validator.py`: dates, UTC verification, lineage, overlap and manifest checks
- `publisher.py`: atomic deterministic JSON publication with last-good-feed preservation
- `tests/fixtures/`: synthetic offline HTML fixtures, not real schedules
