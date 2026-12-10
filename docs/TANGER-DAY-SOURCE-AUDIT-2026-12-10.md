# Tanger Day-Duty Source Audit — 2026-12-10

**Repository:** `redabelyazid21-rgb/pharmacie-garde`  
**Branch:** `main`  
**Audit time:** 2026-12-10, approximately 17:46 UTC  
**Timezone for roster dates:** `Africa/Casablanca`

## Decision

No new daytime source was admitted into the verified feed for 10 December 2026. The two-source, independent-lineage threshold is unchanged. Aidoctor's 27 current `day` rows remain single-lineage evidence and are not published as corroborated day schedules.

The producer feed therefore remains accurately classified as **24h-only** for this date: six current Tanger 24h rows have already passed the two-domain syndicate corroboration rule. No day record was inferred, copied, or promoted from a single publisher.

## Live page findings

### Pharmacie En Permanence — Tanger

The current public page `https://tanger.pharmacieenpermanence.ma/` returned HTTP 200 in a live scrape. It declared an update recorded on 10 December 2026 and showed:

- 6 guards in the `Toutes` (all) count;
- `24h/24 = 0`;
- `Jour = 0`;
- `Nuit = 0`;
- all six cards show only `20h–09h`.

The page therefore has six total listings but **zero records classified** into any of its 24h/day/night filters. The overnight `20h–09h` window is not a full 24-hour window and is not a daytime interval. Treating these cards as a typed schedule would be a classification guess. The parser now reads the total count and all category counters separately and raises a specific fail-closed diagnostic with `displayed_total=6, 24h/24=0, Jour=0, Nuit=0`; it does not manufacture schedule types.

The source remains enabled for future collection. It may contribute when a future page provides current day entries with unambiguous per-card duty labels and intervals. Its current page cannot corroborate Aidoctor's day cohort.

### Other public candidates

| Candidate | Current evidence on 10 December | Decision |
|---|---|---|
| `aidoctor.ma` | 27 day entries; one independent source lineage | Do not publish as a day consensus alone |
| `sahha.ma` | Public page indicates 12 night entries and 0 day entries; automated producer fetch returned HTTP 403 | Not a day corroborator; no access-control bypass |
| `pharmacies-docteurs.ma` | Current page shows 8 24h-labelled entries and overnight split hours; no verifiable day cohort | Not admitted for day corroboration |
| `annuaire-gratuit.ma` | The inspected page was dated 10 August 2026, not 10 December | Stale; excluded |
| `telecontact.ma` | Source is disabled in the source manifest because its terms restrict automated extraction | Remains disabled |

## Parser guard

`src/pharmacie_garde/collectors/base.py` now recognises the current PEP coverage-summary pattern for this source ID. When the current page reports zero `Jour` rows, collection fails with an explicit diagnostic rather than silently returning zero parseable cards or guessing from the 20:00–09:00 text. A regression test in `tests/test_pipeline.py` locks this fail-closed behaviour.

The guard does not lower or bypass:
- the minimum two distinct source domains for an individual 24h record;
- the minimum two distinct independent lineage groups for a day record;
- the current Morocco-local date requirement;
- source-specific access or reuse restrictions.

## Current feed disposition

The producer's verified feed for 10 December is dated and SHA-256 protected. It contains six individually verified 24h records corroborated by `pharmaciedegarde-tanger.com` and `pharmap.ma`, within their shared syndicate lineage. It contains zero day records because no independent day corroborator was available. See the corresponding `feeds/tanger-assilah/latest.json` and `manifest.json` on `main`.

**Status:** The producer-side data gap is understood and guarded against false classification. A second permitted, current, independent daytime source is still required before daytime coverage can be published.
