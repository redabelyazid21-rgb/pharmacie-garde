# pharmacie-garde

**Automated daily duty schedule producer and validator for Moroccan pharmacies (0 DH Edge Feed)**

[![CI](https://github.com/redabelyazid21-rgb/pharmacie-garde/actions/workflows/ci.yml/badge.svg)](https://github.com/redabelyazid21-rgb/pharmacie-garde/actions/workflows/ci.yml)

Public, reproducible JSON feeds for Moroccan pharmacy duty schedules. The first supported area is **Tanger-Assilah**.

## Public feed

- Latest snapshot: [feeds/tanger-assilah/latest.json](https://raw.githubusercontent.com/redabelyazid21-rgb/pharmacie-garde/main/feeds/tanger-assilah/latest.json)
- Integrity manifest: [feeds/tanger-assilah/manifest.json](https://raw.githubusercontent.com/redabelyazid21-rgb/pharmacie-garde/main/feeds/tanger-assilah/manifest.json)
- Schema: [docs/FEED-SCHEMA-SPEC.md](docs/FEED-SCHEMA-SPEC.md)
- Raw documents are never committed. \`raw_inbox/\`, PDFs and image files are ignored.

## v1.1 factual-synthesis pipeline

The source registry uses \`extraction_mode: factual_synthesis\`. Collectors extract only the atomic schedule facts required by the feed: pharmacy name, phone, duty type, city and duty date. The pipeline also keeps provenance identifiers needed to audit consensus; it does not persist page HTML, editorial copy, screenshots or PDF bytes.

A source must carry today's exact Morocco-local schedule date. A stale, undated, blocked or malformed source is isolated while the remaining collectors continue. Collection respects HTTPS and \`robots.txt\`; an explicit robots denial or an unavailable robots policy fails closed. A readable public page is not treated as permission to bypass access controls or source terms.

The fusion engine groups the same pharmacy by normalized name or canonical Moroccan phone and requires agreement on city, duty type and the exact duty interval. A \`multi_source_synthesis\` record requires at least two source domains **and** two configured lineage groups. Known mirrors of the same upstream schedule must share a \`lineage_group\`; distinct domains alone do not establish independent origins. Conflicting contact fields are suppressed rather than guessed.

## Ephemeral PDF ingestion

- Local PDFs can be dropped into \`raw_inbox/\`.
- Public PDF URLs can be explicitly listed under a PDF source's \`pdf_urls\` array in \`config/sources.json\`.
- Remote downloads require HTTPS and \`Content-Type: application/pdf\`; the default safety limits are 8 MB and 60 pages.
- Text is extracted in memory. Local and temporary files are removed in \`finally\`, including parse failures and stale-date rejections.
- Each collection cycle recursively checks \`raw_inbox/\` and fails if a PDF remains.
- Local PDF provenance uses a SHA-256 content identifier; the file itself is not retained or committed.

The current Le Journal de Tanger PDF candidate remains disabled until a current dated PDF URL is identified. The producer does not treat an old weekly issue as today's duty list.

## 0 DH architecture and daily schedule

- **GitHub repository + GitHub Actions**: scheduled collection, validation, tests and commits; no paid server, database, scraping service or API key.
- **Python + Requests + BeautifulSoup + pypdf**: bounded public-page access and ephemeral PDF text extraction.
- **Deterministic JSON + SHA-256**: integrity metadata in \`manifest.json\`.
- **Fail-closed publisher**: stale, undersized, overlapping or conflicting results never replace the last valid feed.

\`.github/workflows/daily-duty-sync.yml\` runs at **07:35 UTC** and **19:10 UTC**, plus manual \`workflow_dispatch\`. Morocco dates and timestamps are evaluated with \`zoneinfo.ZoneInfo("Africa/Casablanca")\`; cron itself remains UTC. GitHub Actions usage is subject to the repository owner's plan and quotas.

## Provenance and citizen safety

Every entry has \`source_tier\`, UTC \`verified_at\`, \`sources\`, \`source_ids\`, \`source_urls\`, \`source_record_ids\`, \`lineage_groups\` and \`corroborated_by\`. Official overrides remain a separate human-reviewed path and still require an official circular, reviewer and evidence.

**Call the pharmacy before travelling, especially at night.** A duty listing is not a real-time confirmation that a pharmacy is open or that a medicine is in stock.

## Run locally

Python 3.11+:

\`\`\`powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m unittest discover -s tests -v
python -m pharmacie_garde bootstrap
python -m pharmacie_garde sync
python -m pharmacie_garde verify
\`\`\`

A safe \`sync\` may leave the feed unchanged when too few current independent facts are available. This is intentional; the producer never fabricates missing pharmacies or silently relabels stale data.

## Project map

- \`src/pharmacie_garde/models.py\`: feed and observation records
- \`normalize.py\`: stable pharmacy identity and Moroccan phone normalization
- \`collectors/base.py\`: HTTPS transport, robots policy, date checks and HTML atomic-fact extraction
- \`collectors/pdf_ephemeral.py\`: temporary PDF extraction and mandatory purge
- \`fusion.py\`: identity clustering, consensus, contact reconciliation and provenance
- \`validator.py\`: dates, UTC verification, lineage, overlap and manifest checks
- \`publisher.py\`: atomic deterministic JSON publication with last-good-feed preservation
- \`tests/fixtures/\`: synthetic offline HTML fixtures, not real schedule data
