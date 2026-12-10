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
| `sahha.ma` | The page indicates a night roster and 0 day entries; the official producer receives HTTP 403 | Not a day corroborator; no access-control bypass |
| `pharmacies-docteurs.ma` | Direct live scrape: 8 entries, updated 10 Dec 2026 at 14:24. Every card is labelled `Garde 24/24` but shows split `13h–16h` and `20h–09h` hours. It declares an independent directory but does not identify independent source lineage for each row; its eight names match the Annuaire-Gratuit cohort and overlap the PEP list. `robots.txt` allows the public listing path, but a separate reuse licence/terms could not be verified (terms pages failed TLS retrieval). | Do not add to production or count as a second day lineage until reuse permission and genuinely independent, unambiguous day records are established |
| `annuaire-gratuit.ma` | Direct live scrape: 8 entries for 10 Dec 2026, all classified `Garde de jour` and shown until 23h, with `0` entries `24h/24`. A separately indexed page render still showed an older 10 Aug snapshot, so cache freshness is inconsistent. Its Conditions d'utilisation (last modified 19 Mar 2019) prohibit reproducing the site/part of it or redistributing/disclosing information obtained from it to third parties. | Excluded from the feed: its published reuse terms expressly prohibit third-party redistribution, regardless of current page date |
| `telecontact.ma` | Source is disabled in the source manifest because its terms restrict automated extraction | Remains disabled |

## Additional public-candidate review — 2026-12-10 evening

A final direct live-source review was performed after the initial parser/coverage audit:

- **Pharmacies Docteurs:** the public Tanger page returned HTTP 200 and declared an update on 10 December at 14:24. It listed eight records, but each card is presented as `Garde 24/24` while its detailed schedule is split into `13h–16h` and `20h–09h`. The site describes itself as an independent directory, but the page does not expose per-row provenance or a verifiable independent source lineage. The same eight pharmacy identities appear in the Annuaire-Gratuit page, and the roster overlaps the PEP entries. Its robots file allows the public listing path; this does not itself grant data-republication rights. Direct checks of likely terms pages failed TLS retrieval, so automated factual reuse permission remains unverified. It is therefore **not admitted** as a day corroborator or production source.
- **Annuaire-Gratuit:** a direct live scrape returned a page dated 10 December with eight entries, labelled `Garde de jour` until 23:00 and a page counter of zero 24h/24. However, its published Conditions d'utilisation say the user may not reproduce the site or any part of it, nor redistribute or disclose information obtained from it to a third party (section 1, last modified 19 March 2019). A separate indexed page render still showed a 10 August snapshot, so cache freshness is also inconsistent. **No Annuaire-Gratuit rows are imported or redistributed.**
- **Pharmap source methodology:** Pharmap's published source page explains that Tanger schedules are cross-checked against the Syndicate primary roster and Infozone, and explicitly cautions that two sites can reproduce the same planning. This supports keeping the relay and Pharmap in one shared syndicate lineage; their matching records are not two independent day votes.

The live content observed at `https://pharmacies-docteurs.ma/pharmacie-de-garde-tanger/` and `https://www.annuaire-gratuit.ma/pharmacie-garde-tanger.html` is useful for investigation only. No candidate from this review satisfies all three required gates simultaneously: current date, unambiguous day-duty interval and demonstrated independent/authorized provenance.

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
