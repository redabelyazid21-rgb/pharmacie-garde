# pharmacie-garde

**Automated daily duty schedule producer and validator for Moroccan pharmacies (0 DH Edge Feed)**

[![CI](https://github.com/redabelyazid21-rgb/pharmacie-garde/actions/workflows/ci.yml/badge.svg)](https://github.com/redabelyazid21-rgb/pharmacie-garde/actions/workflows/ci.yml)

Public, reproducible JSON feeds for Moroccan pharmacy duty schedules. The first supported area is **Tanger-Assilah**.

## Public feed

- Latest snapshot: [feeds/tanger-assilah/latest.json](https://raw.githubusercontent.com/redabelyazid21-rgb/pharmacie-garde/main/feeds/tanger-assilah/latest.json)
- Integrity manifest: [feeds/tanger-assilah/manifest.json](https://raw.githubusercontent.com/redabelyazid21-rgb/pharmacie-garde/main/feeds/tanger-assilah/manifest.json)
- Raw documents are never committed. \`raw_inbox/\`, PDF files and image files are ignored.

The bootstrap feed is intentionally marked \`unavailable\`: no names, phone numbers or hours are invented. A city becomes \`available\` only after current-date, evidence, source-permission, cross-verification and minimum-quality gates all pass.

## 0 DH architecture

- **GitHub repository + GitHub Actions**: scheduled collection, validation, tests and commits; no paid server, database, RPC, scraping service or API key.
- **Python standard library + Requests + BeautifulSoup**: bounded public-page GET requests; clear user agent, timeout and small retry budget.
- **Deterministic JSON + SHA-256**: immutable audit metadata in \`manifest.json\`.
- **Fail-closed publisher**: bad, stale, undersized or conflicting results never replace the last valid feed.
- **Official override**: reviewed official circular records take precedence when a complete evidence and reuse-permission record is present.

## Daily schedule

\`.github/workflows/daily-duty-sync.yml\` runs at **07:35 UTC** and **19:10 UTC** (08:35 and 20:10 Morocco local time during the current UTC+1 season), plus manual \`workflow_dispatch\`. Morocco daylight-saving transitions are resolved at runtime through \`zoneinfo.ZoneInfo("Africa/Casablanca")\`; cron itself remains UTC.

The workflow checks out \`main\`, runs collectors, validates the complete feed, and commits only changed files under \`feeds/\`. The job has \`contents: write\`; repository default workflow permission is also configured to read/write. No job can commit source pages, PDF files or images.

## Source and legal policy

A page being publicly readable is **not** treated as permission to republish its contents. The current source registry records the candidate pages and keeps \`republish_allowed: false\` until an operator records the applicable permission and its evidence URL. This is deliberate: cross-verification improves confidence but does not itself grant reuse rights.

The Tanger 24-hour relay identifies itself as an independent service using schedules attributed to the Syndicat des Pharmaciens d’Officine de Tanger; it is not the Syndicat or a government publication. It is never labelled \`official_override\`. Only a human-reviewed official circular with a documented reuse basis can receive that tier.

## Reliability and citizen safety

Every published record carries \`source_tier\`, \`verified_at\`, source references and \`corroborated_by\`. Web records require at least two distinct permitted sources. Official records require reviewer, circular reference, HTTPS evidence and reuse permission. Conflicts in phone/address values suppress the conflicting field instead of choosing arbitrarily.

**Call the pharmacy before travelling, especially at night.** A duty listing is not a real-time confirmation that the pharmacy is open or that a medicine is in stock.

## Run locally

Python 3.11+:

\`\`\`powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m unittest discover -s tests -v
python -m pharmacie_garde bootstrap
python -m pharmacie_garde sync
\`\`\`

\`sync\` may leave the current feed unchanged. That is an expected safe outcome when sources are stale, permission is not established, Tanger has fewer than five resolved pharmacies, or records conflict.

## Project map

- \`src/pharmacie_garde/models.py\`: strict feed records
- \`normalize.py\`: deterministic pharmacy identity and Moroccan phone normalization
- \`collectors/\`: common transport, Tanger 24h/night and day collectors, official-circular loader
- \`fusion.py\`: deduplication, contact reconciliation and source-tier assignment
- \`validator.py\`: date, provenance, overlap, minimum-count and manifest gates
- \`publisher.py\`: atomic deterministic JSON publication with previous-feed preservation
- \`tests/fixtures/\`: synthetic offline HTML fixtures; never presented as real schedules

See [FEED-SCHEMA-SPEC.md](docs/FEED-SCHEMA-SPEC.md).
