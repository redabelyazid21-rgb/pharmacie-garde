








from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from pharmacie_garde.collectors.base import BaseCollector, SourceConfig, parse_schedule_html
from pharmacie_garde.fusion import build_document, fuse_records
from pharmacie_garde.models import CollectedRecord, TIMEZONE
from pharmacie_garde.normalize import normalize_name, normalize_phone
from pharmacie_garde.publisher import publish_bootstrap, publish_document, verify_published_files
from pharmacie_garde.collectors.official_override import load_official_override
from pharmacie_garde.validator import validate_document, validate_manifest

ROOT = Path(__file__).resolve().parent
FIXTURES = ROOT / "fixtures"
TZ = ZoneInfo(TIMEZONE)
TODAY = datetime.now(TZ).date()
GENERATED = datetime.combine(TODAY, time(10, 0), TZ).isoformat()

FR_MONTHS = (
    "janvier", "février", "mars", "avril", "mai", "juin",
    "juillet", "août", "septembre", "octobre", "novembre", "décembre",
)
FR_WEEKDAYS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")


def _date_label(value: date) -> str:
    return f"{FR_WEEKDAYS[value.weekday()]} {value.day} {FR_MONTHS[value.month - 1]} {value.year}"


def _render_fixture(filename: str) -> str:
    original = (FIXTURES / filename).read_text(encoding="utf-8")
    reference = date(2026, 12, 7) if filename == "stale_source.html" else date(2026, 12, 8)
    target = TODAY - timedelta(days=1) if filename == "stale_source.html" else TODAY
    old_label = f"{reference.day} {FR_MONTHS[reference.month - 1]} {reference.year}"
    new_label = f"{target.day} {FR_MONTHS[target.month - 1]} {target.year}"
    original = original.replace(old_label, new_label)
    original = original.replace(_date_label(reference), _date_label(target))
    old_start = reference.strftime("%d/%m/%Y")
    new_start = target.strftime("%d/%m/%Y")
    old_end = (reference + timedelta(days=1)).strftime("%d/%m/%Y")
    new_end = (target + timedelta(days=1)).strftime("%d/%m/%Y")
    return (
        original.replace(old_start, "__DUTY_START__")
        .replace(old_end, "__DUTY_END__")
        .replace("__DUTY_START__", new_start)
        .replace("__DUTY_END__", new_end)
    )


def source(source_id: str, domain: str, collector: str, reuse: bool = True, lineage_group: str | None = None, verification_role: str | None = None) -> SourceConfig:
    return SourceConfig(
        source_id=source_id,
        domain=domain,
        city_slug="tanger",
        collector=collector,
        url=f"https://{domain}/pharmacies",
        enabled=True,
        republish_allowed=reuse,
        permission_evidence_url="https://rights.example/permission" if reuse else None,
        extraction_mode="factual_synthesis",
        lineage_group=lineage_group or domain,
        source_name=domain,
        verification_role=verification_role,
    )


def parse_fixture(filename: str, src: SourceConfig):
    return parse_schedule_html(_render_fixture(filename), src, TODAY)


def sample_records():
    records = []
    records += parse_fixture("24h_source.html", source("relay-24h", "relay-one.example", "tanger_24h"))
    records += parse_fixture("duplicate_source.html", source("directory-24h", "directory.example", "tanger_24h"))
    records += parse_fixture("day_source.html", source("day-primary", "sahha.example", "tanger_day"))
    records += parse_fixture("day_source.html", source("day-secondary", "directory-day.example", "tanger_day"))
    return records


def sample_document():
    entries = fuse_records(sample_records())
    return build_document(entries, TODAY.isoformat(), GENERATED)


class NormalizationTests(unittest.TestCase):
    def test_al_and_el_and_ou_variants_have_same_identity(self):
        self.assertEqual(normalize_name("Pharmacie Al-Andalus"), normalize_name("AlAndalous"))
        self.assertEqual(normalize_name("Phcie EL Moufid"), normalize_name("Pharmacie Al Moufid"))

    def test_roman_numeral_and_number_variant(self):
        self.assertEqual(normalize_name("Pharmacie Branes II"), normalize_name("Branes 2"))

    def test_morocco_uses_utc_after_the_2026_legal_time_change(self):
        from datetime import timezone

        before_change = datetime(2026, 9, 19, 9, 0, tzinfo=TZ)
        after_change = datetime(2026, 9, 20, 9, 0, tzinfo=TZ)
        winter_guard = datetime(2026, 12, 14, 9, 0, tzinfo=TZ)

        self.assertEqual(before_change.utcoffset(), timedelta(hours=1))
        self.assertEqual(after_change.utcoffset(), timedelta(0))
        self.assertEqual(winter_guard.utcoffset(), timedelta(0))
        self.assertEqual(winter_guard.astimezone(timezone.utc).hour, 9)

    def test_moroccan_phone_formats_are_canonicalized(self):
        self.assertEqual(normalize_phone("05 39 94 69 10"), "+212539946910")
        self.assertEqual(normalize_phone("+212 539 94 69 10"), "+212539946910")
        self.assertEqual(normalize_phone("00212 539 94 69 10"), "+212539946910")
        self.assertEqual(normalize_phone("0612345678"), "+212612345678")
        self.assertIsNone(normalize_phone("0112233445"))


class CollectorTests(unittest.TestCase):
    def test_duty_type_uses_exact_tokens_not_the_word_aujourdhui(self):
        from pharmacie_garde.collectors.base import _duty_type
        self.assertIsNone(_duty_type("Liste mise à jour aujourd'hui"))
        self.assertEqual(_duty_type("Garde de jour"), "day")
        self.assertEqual(_duty_type("Garde de nuit"), "night")
        self.assertEqual(_duty_type("Garde 24h/24"), "24h")

    def test_tanger_24h_and_day_fixtures_parse(self):
        continuous = parse_fixture("24h_source.html", source("relay", "relay.example", "tanger_24h"))
        daytime = parse_fixture("day_source.html", source("day", "day.example", "tanger_day"))
        self.assertEqual(len(continuous), 1)
        self.assertEqual(continuous[0].duty_type, "24h")
        self.assertEqual(len(daytime), 5)
        self.assertTrue(all(item.duty_type == "day" for item in daytime))

    def test_stale_page_is_rejected_against_morocco_date(self):
        src = source("stale", "stale.example", "tanger_24h")
        with self.assertRaisesRegex(ValueError, "stale or undated"):
            parse_schedule_html(_render_fixture("stale_source.html"), src, TODAY)

    def test_pharmacies_docteurs_current_single_date_and_separate_update_stamp_parse(self):
        from pharmacie_garde.collectors.base import parse_schedule_html

        updated_at = datetime.combine(TODAY, time(13, 49, 20), timezone.utc).isoformat()
        cards = []
        for index, name in enumerate(("Pharmacie Al Faraj Rahrah", "Pharmacie Al Moustakbal", "Pharmacie Aouama Gharbia"), 1):
            cards.append(
                f"""<li class="pharmacy-card">
                  <div class="pharmacy-name-block"><h4 class="pharmacy-name">{name}</h4></div>
                  <div class="pharmacy-horaires is-open">Garde de Jour · 09h00 – 23h00</div>
                  <div>Téléphone: 05 39 00 00 0{index}</div>
                </li>"""
            )
        html = f"""<html><body>
          <p class="pharmacy-city-period"><time datetime="{TODAY.isoformat()}">{_date_label(TODAY)}</time></p>
          <span class="pharmacy-city-trust-stamp">Données modifiées le
            <time datetime="{updated_at}">{updated_at}</time>
          </span>
          <div class="pharmacy-city-status">Garde en cours : 09h00 → 23h00</div>
          <div class="pharmacies-grid quartier-pharmacies quartier-duty-pharmacies">
            {''.join(cards)}
          </div>
        </body></html>"""
        src = source(
            "pharmacies-docteurs-tanger",
            "pharmacies-docteurs.ma",
            "html",
            reuse=False,
            lineage_group="pharmacies-docteurs.ma",
        )

        records = parse_schedule_html(html, src, TODAY)
        self.assertEqual(len(records), 3)
        self.assertTrue(all(record.duty_type == "day" for record in records))
        self.assertTrue(all(record.starts_at == datetime.combine(TODAY, time(9, 0), TZ).isoformat() for record in records))
        self.assertTrue(all(record.ends_at == datetime.combine(TODAY, time(23, 0), TZ).isoformat() for record in records))

    def test_pharmacies_docteurs_rejects_update_stamp_from_another_day(self):
        from pharmacie_garde.collectors.base import parse_schedule_html

        yesterday_update = datetime.combine(TODAY - timedelta(days=1), time(12, 0), timezone.utc).isoformat()
        cards = "".join(
            f"""<li class="pharmacy-card">
              <h4 class="pharmacy-name">Pharmacie Test {index}</h4>
              <div class="pharmacy-horaires is-open">Garde de Jour · 09h00 – 23h00</div>
            </li>"""
            for index in range(1, 4)
        )
        html = f"""<html><body>
          <p class="pharmacy-city-period"><time datetime="{TODAY.isoformat()}">{_date_label(TODAY)}</time></p>
          <span class="pharmacy-city-trust-stamp"><time datetime="{yesterday_update}">{yesterday_update}</time></span>
          <div class="pharmacy-city-status">Garde en cours : 09h00 → 23h00</div>
          <div class="pharmacies-grid quartier-pharmacies quartier-duty-pharmacies">{cards}</div>
        </body></html>"""
        src = source(
            "pharmacies-docteurs-tanger",
            "pharmacies-docteurs.ma",
            "html",
            reuse=False,
            lineage_group="pharmacies-docteurs.ma",
        )
        with self.assertRaisesRegex(ValueError, "update timestamp date differs from schedule date"):
            parse_schedule_html(html, src, TODAY)

    def test_undated_live_source_requires_previous_day_diff_and_preserves_hash_evidence(self):
        from dataclasses import replace
        from pharmacie_garde.collectors.base import parse_schedule_html

        src = replace(
            source("pharmacie-en-permanence-tanger", "pharmacieenpermanence.ma", "html"),
            allow_undated_if_changed=True,
        )
        html = (FIXTURES / "undated_night_source.html").read_text(encoding="utf-8")
        previous_date = TODAY - timedelta(days=1)
        previous_names = {"Pharmacie ancienne", "Pharmacie fermée hier"}
        records = parse_schedule_html(
            html, src, TODAY,
            previous_feed_date=previous_date,
            previous_pharmacy_names=previous_names,
        )
        self.assertEqual(len(records), 3)
        self.assertTrue(all(item.duty_type == "night" for item in records))
        self.assertTrue(all(item.freshness_basis.startswith(f"anti_stale_diff:{previous_date.isoformat()}:") for item in records))
        self.assertEqual(len({item.freshness_basis for item in records}), 1)

        current_names = {normalize_name(item.pharmacy_name) for item in records}
        with self.assertRaisesRegex(ValueError, "unchanged from yesterday"):
            parse_schedule_html(
                html, src, TODAY,
                previous_feed_date=previous_date,
                previous_pharmacy_names=current_names,
            )
        with self.assertRaisesRegex(ValueError, "previous-day Tanger baseline"):
            parse_schedule_html(
                html, src, TODAY,
                previous_feed_date=TODAY - timedelta(days=2),
                previous_pharmacy_names=previous_names,
            )

    def test_undated_source_never_publishes_without_independent_lineage_corroboration(self):
        from dataclasses import replace

        pep_source = replace(
            source("pharmacie-en-permanence-tanger", "pharmacieenpermanence.ma", "html"),
            allow_undated_if_changed=True,
        )
        undated_html = (FIXTURES / "undated_night_source.html").read_text(encoding="utf-8")
        previous_date = TODAY - timedelta(days=1)
        previous_names = {"Pharmacie ancienne"}
        undated = parse_schedule_html(
            undated_html, pep_source, TODAY,
            previous_feed_date=previous_date,
            previous_pharmacy_names=previous_names,
        )
        dated_source = source("independent-night", "independent.example", "html")
        dated_html = undated_html.replace(
            "<h1>Pharmacies de garde à Tanger</h1>",
            f"<h1>Pharmacies de garde à Tanger {_date_label(TODAY)}</h1>",
        )
        independent = parse_schedule_html(dated_html, dated_source, TODAY)
        entries = fuse_records(undated + independent)
        self.assertEqual(len(entries), 3)
        self.assertTrue(all(entry.source_tier == "multi_source_synthesis" for entry in entries))
        self.assertTrue(all(len(entry.lineage_groups) == 2 for entry in entries))
        self.assertTrue(all(entry.freshness_evidence for entry in entries))
        document = build_document(entries, TODAY.isoformat(), GENERATED)
        validate_document(document, TODAY, minimum_tanger=3)
        snapshot = document.to_dict()
        restored = type(document).from_dict(snapshot)
        self.assertEqual(
            {item.freshness_evidence for item in restored.cities["tanger"].entries},
            {item.freshness_evidence for item in document.cities["tanger"].entries},
        )
    def test_sihamaroc_jsonld_extracts_only_explicit_split_night_hours(self):
        import json
        from dataclasses import replace

        entries = []
        for index in range(1, 9):
            if index <= 7:
                hours = [
                    {
                        "@type": "OpeningHoursSpecification",
                        "validFrom": TODAY.isoformat(),
                        "validThrough": (TODAY + timedelta(days=1)).isoformat(),
                        "opens": "20:00",
                        "closes": "23:59",
                    },
                    {
                        "@type": "OpeningHoursSpecification",
                        "validFrom": TODAY.isoformat(),
                        "validThrough": (TODAY + timedelta(days=1)).isoformat(),
                        "opens": "00:00",
                        "closes": "08:00",
                    },
                ]
            else:
                # A full-day interval has no safe night classification and must be ignored.
                hours = [{
                    "@type": "OpeningHoursSpecification",
                    "validFrom": TODAY.isoformat(),
                    "validThrough": (TODAY + timedelta(days=1)).isoformat(),
                    "opens": "00:00",
                    "closes": "23:59",
                }]
            entries.append({
                "@type": "ListItem",
                "position": index,
                "item": {
                    "@type": "Pharmacy",
                    "name": f"Pharmacie Test {index}",
                    "telephone": f"+21253900000{index}",
                    "address": {"@type": "PostalAddress", "streetAddress": "Must never be published"},
                    "specialOpeningHoursSpecification": hours,
                },
            })
        payload = {"@context": "https://schema.org", "@type": "ItemList", "itemListElement": entries}
        html = (
            f"<html><body><h1>Pharmacies de garde à Tanger {_date_label(TODAY)}</h1>"
            f"<script type='application/ld+json'>{json.dumps(payload)}</script></body></html>"
        )
        siha_source = source("sihamaroc-tanger-night", "sihamaroc.com", "html", reuse=False, lineage_group="sihamaroc.com")
        records = parse_schedule_html(html, siha_source, TODAY)
        self.assertEqual(len(records), 7)
        self.assertTrue(all(record.duty_type == "night" for record in records))
        self.assertTrue(all(record.starts_at == datetime.combine(TODAY, time(20, 0), TZ).isoformat() for record in records))
        self.assertTrue(all(record.ends_at == datetime.combine(TODAY + timedelta(days=1), time(8, 0), TZ).isoformat() for record in records))
        self.assertTrue(all(record.phone and record.address is None for record in records))

        corroborator = replace(
            records[0],
            source_id="independent-corroborator",
            source_domain="independent.example",
            source_url="https://independent.example/duty",
            source_record_id="independent-record",
            source_name="independent.example",
            lineage_group="independent.example",
        )
        fused = fuse_records([records[0], corroborator])
        self.assertEqual(len(fused), 1)
        self.assertEqual(fused[0].source_tier, "multi_source_synthesis")
        self.assertEqual(set(fused[0].lineage_groups), {"sihamaroc.com", "independent.example"})
        same_lineage = replace(corroborator, lineage_group="sihamaroc.com")
        self.assertEqual(fuse_records([records[0], same_lineage]), [])

    def test_assilah_missing_page_does_not_create_records(self):
        src = SourceConfig(
            "assilah", "assilah.example", "assilah", "tanger_day", "https://assilah.example", True,
            extraction_mode="factual_synthesis", lineage_group="assilah.example", source_name="assilah.example",
        )
        with self.assertRaisesRegex(ValueError, "no parseable duty cards"):
            parse_schedule_html(_render_fixture("assilah_unavailable.html"), src, TODAY)


class FusionTests(unittest.TestCase):
    def test_night_and_day_survive_and_duplicate_is_merged(self):
        entries = fuse_records(sample_records())
        self.assertEqual(len(entries), 6)
        self.assertEqual(sum(item.duty_type == "24h" for item in entries), 1)
        self.assertEqual(sum(item.duty_type == "day" for item in entries), 5)
        continuous = next(item for item in entries if item.duty_type == "24h")
        self.assertEqual(continuous.corroborated_by, ("directory.example", "relay-one.example"))
        self.assertEqual(continuous.phone, "+212539946910")
        self.assertIsNone(continuous.address)

    def test_deterministic_phone_anchor_resolves_24h_day_to_common_day_window(self):
        from datetime import datetime, time
        from dataclasses import replace

        profile = {
            "enabled": True,
            "city_slug": "tanger",
            "source_ids": ["pharmacies-docteurs-tanger", "aidoctor-tanger"],
            "expected_lineage_groups": ["pharmacies-docteurs.ma", "aidoctor.ma"],
            "expected_domains": ["pharmacies-docteurs.ma", "aidoctor.ma"],
            "allowed_duty_type_pair": ["24h", "day"],
            "resolved_duty_type": "day",
            "window_policy": "intersection",
            "resolved_day_window": ["09:00", "21:00"],
            "require_unique_one_to_one": True,
            "require_current_collected_at": True,
        }
        tomorrow = TODAY + timedelta(days=1)
        starts = datetime.combine(TODAY, time(9, 0), TZ).isoformat()
        full_day_end = datetime.combine(tomorrow, time(9, 0), TZ).isoformat()
        day_end = datetime.combine(TODAY, time(21, 0), TZ).isoformat()

        def observation(source_id, domain, lineage, name, phone, duty, end):
            return CollectedRecord(
                city_slug="tanger",
                pharmacy_name=name,
                canonical_key=normalize_name(name),
                duty_type=duty,
                starts_at=starts,
                ends_at=end,
                collected_at=GENERATED,
                source_id=source_id,
                source_domain=domain,
                source_url=f"https://{domain}/current-duty",
                source_record_id=f"{source_id}-{normalize_name(name)}",
                phone=phone,
                source_name=domain,
                lineage_group=lineage,
                extraction_mode="factual_synthesis",
            )

        pd = observation(
            "pharmacies-docteurs-tanger", "pharmacies-docteurs.ma",
            "pharmacies-docteurs.ma", "Pharmacie Souani", "+212539939868",
            "24h", full_day_end,
        )
        ai = observation(
            "aidoctor-tanger", "aidoctor.ma", "aidoctor.ma",
            "Pharmacie Grande Souani", "+212539939868", "day", day_end,
        )

        entries = fuse_records([pd, ai], deterministic_profile=profile)
        self.assertEqual(len(entries), 1)
        same_lineage_ai = replace(ai, lineage_group="pharmacies-docteurs.ma")
        self.assertEqual(fuse_records([pd, same_lineage_ai], deterministic_profile=profile), [])
        duplicate_pd = replace(pd, source_record_id="duplicate-pharmacies-docteurs-record")
        self.assertEqual(
            fuse_records([pd, duplicate_pd, ai], deterministic_profile=profile),
            [],
        )
        entry = entries[0]
        self.assertEqual(entry.pharmacy_name, "Pharmacie Souani")
        self.assertEqual(entry.duty_type, "day")
        self.assertEqual(entry.starts_at, starts)
        self.assertEqual(entry.ends_at, day_end)
        self.assertEqual(entry.phone, "+212539939868")
        self.assertIn("name_variant_normalized", entry.contact_warnings)
        self.assertEqual(set(entry.lineage_groups), {"pharmacies-docteurs.ma", "aidoctor.ma"})
        self.assertEqual(set(entry.source_ids), {"pharmacies-docteurs-tanger", "aidoctor-tanger"})

        document = build_document(entries, TODAY.isoformat(), GENERATED)
        validate_document(document, TODAY, minimum_tanger=1)

    def test_deterministic_phone_anchor_rejects_a_neighborhood_name_with_reused_phone(self):
        from datetime import datetime, time

        profile = {
            "enabled": True,
            "city_slug": "tanger",
            "source_ids": ["pharmacies-docteurs-tanger", "aidoctor-tanger"],
            "expected_lineage_groups": ["pharmacies-docteurs.ma", "aidoctor.ma"],
            "expected_domains": ["pharmacies-docteurs.ma", "aidoctor.ma"],
            "allowed_duty_type_pair": ["24h", "day"],
            "resolved_duty_type": "day",
            "window_policy": "intersection",
            "resolved_day_window": ["09:00", "21:00"],
        }
        starts = datetime.combine(TODAY, time(9, 0), TZ).isoformat()
        pd_end = datetime.combine(TODAY + timedelta(days=1), time(9, 0), TZ).isoformat()
        ai_end = datetime.combine(TODAY, time(21, 0), TZ).isoformat()

        def observation(source_id, domain, lineage, name, phone, duty, end):
            return CollectedRecord(
                city_slug="tanger", pharmacy_name=name, canonical_key=normalize_name(name),
                duty_type=duty, starts_at=starts, ends_at=end, collected_at=GENERATED,
                source_id=source_id, source_domain=domain, source_url=f"https://{domain}/roster",
                source_record_id=f"{source_id}-{normalize_name(name)}", phone=phone,
                source_name=domain, lineage_group=lineage,
            )

        pd = observation(
            "pharmacies-docteurs-tanger", "pharmacies-docteurs.ma",
            "pharmacies-docteurs.ma", "Al Aouama العوامة (1 pharmacie)",
            "+212601440335", "24h", pd_end,
        )
        ai = observation(
            "aidoctor-tanger", "aidoctor.ma", "aidoctor.ma",
            "Pharmacie Salmoun", "+212601440335", "day", ai_end,
        )
        self.assertEqual(fuse_records([pd, ai], deterministic_profile=profile), [])

    def test_deterministic_day_intersection_publishes_only_exact_common_window(self):
        from dataclasses import replace
        from datetime import datetime, time

        profile = {
            "enabled": True,
            "city_slug": "tanger",
            "source_ids": ["pharmacies-docteurs-tanger", "aidoctor-tanger"],
            "expected_lineage_groups": ["pharmacies-docteurs.ma", "aidoctor.ma"],
            "expected_domains": ["pharmacies-docteurs.ma", "aidoctor.ma"],
            "allowed_duty_type_pair": ["24h", "day"],
            "resolved_duty_type": "day",
            "allow_same_duty_type_day_intersection": True,
            "window_policy": "intersection",
            "resolved_day_window": ["09:00", "21:00"],
            "require_unique_one_to_one": True,
            "require_current_collected_at": True,
        }
        starts = datetime.combine(TODAY, time(9, 0), TZ).isoformat()
        pd_end = datetime.combine(TODAY, time(23, 0), TZ).isoformat()
        aid_end = datetime.combine(TODAY, time(21, 0), TZ).isoformat()

        def observation(source_id, domain, lineage, end, record_id):
            return CollectedRecord(
                city_slug="tanger",
                pharmacy_name="Pharmacie Al Faraj Rahrah",
                canonical_key=normalize_name("Pharmacie Al Faraj Rahrah"),
                duty_type="day",
                starts_at=starts,
                ends_at=end,
                collected_at=GENERATED,
                source_id=source_id,
                source_domain=domain,
                source_url=f"https://{domain}/pharmacies-de-garde",
                source_record_id=record_id,
                phone="+212539377416",
                source_name=domain,
                lineage_group=lineage,
                extraction_mode="factual_synthesis",
            )

        pd = observation(
            "pharmacies-docteurs-tanger",
            "pharmacies-docteurs.ma",
            "pharmacies-docteurs.ma",
            pd_end,
            "pd-al-faraj",
        )
        ai = observation(
            "aidoctor-tanger",
            "aidoctor.ma",
            "aidoctor.ma",
            aid_end,
            "ai-al-faraj",
        )
        entries = fuse_records([pd, ai], deterministic_profile=profile)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].duty_type, "day")
        self.assertEqual(entries[0].starts_at, starts)
        self.assertEqual(entries[0].ends_at, aid_end)
        self.assertEqual(set(entries[0].lineage_groups), {"pharmacies-docteurs.ma", "aidoctor.ma"})

        # A narrower or shifted overlap is not silently promoted to the canonical day window.
        shifted = replace(ai, starts_at=datetime.combine(TODAY, time(10, 0), TZ).isoformat())
        self.assertEqual(fuse_records([pd, shifted], deterministic_profile=profile), [])
        shorter = replace(ai, ends_at=datetime.combine(TODAY, time(20, 0), TZ).isoformat())
        self.assertEqual(fuse_records([pd, shorter], deterministic_profile=profile), [])

    def test_deterministic_name_anchor_allows_missing_but_not_conflicting_phone(self):
        from datetime import datetime, time
        from dataclasses import replace

        profile = {
            "enabled": True,
            "city_slug": "tanger",
            "source_ids": ["pharmacies-docteurs-tanger", "aidoctor-tanger"],
            "expected_lineage_groups": ["pharmacies-docteurs.ma", "aidoctor.ma"],
            "expected_domains": ["pharmacies-docteurs.ma", "aidoctor.ma"],
            "allowed_duty_type_pair": ["24h", "day"],
            "resolved_duty_type": "day",
            "window_policy": "intersection",
            "resolved_day_window": ["09:00", "21:00"],
        }
        starts = datetime.combine(TODAY, time(9, 0), TZ).isoformat()
        pd_end = datetime.combine(TODAY + timedelta(days=1), time(9, 0), TZ).isoformat()
        ai_end = datetime.combine(TODAY, time(21, 0), TZ).isoformat()

        def observation(source_id, domain, lineage, phone, duty, end):
            name = "Pharmacie Test Al Amal"
            return CollectedRecord(
                city_slug="tanger", pharmacy_name=name, canonical_key=normalize_name(name),
                duty_type=duty, starts_at=starts, ends_at=end, collected_at=GENERATED,
                source_id=source_id, source_domain=domain, source_url=f"https://{domain}/roster",
                source_record_id=f"{source_id}-test-al-amal", phone=phone,
                source_name=domain, lineage_group=lineage,
            )

        pd = observation(
            "pharmacies-docteurs-tanger", "pharmacies-docteurs.ma",
            "pharmacies-docteurs.ma", None, "24h", pd_end,
        )
        ai = observation(
            "aidoctor-tanger", "aidoctor.ma", "aidoctor.ma",
            "+212539123456", "day", ai_end,
        )
        entries = fuse_records([pd, ai], deterministic_profile=profile)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].phone, "+212539123456")
        self.assertIn("phone_missing_on_one_source", entries[0].contact_warnings)

        pd_with_phone = replace(pd, phone="+212539000001")
        conflicting = replace(ai, phone="+212539654321")
        self.assertEqual(
            fuse_records([pd_with_phone, conflicting], deterministic_profile=profile),
            [],
        )
        invalid_phone = replace(ai, phone="not-a-valid-Moroccan-number")
        self.assertEqual(
            fuse_records([replace(pd, phone=None), invalid_phone], deterministic_profile=profile),
            [],
        )

    def test_factual_synthesis_publishes_after_two_independent_lineages_without_reuse_permission(self):
        records = parse_fixture("24h_source.html", source("a", "a.example", "tanger_24h", reuse=False))
        records += parse_fixture("24h_source.html", source("b", "b.example", "tanger_24h", reuse=False))
        fused = fuse_records(records)
        self.assertEqual(len(fused), 1)
        self.assertEqual(fused[0].source_tier, "multi_source_synthesis")
        self.assertEqual(set(fused[0].lineage_groups), {"a.example", "b.example"})
        self.assertTrue(all(not record.republish_allowed for record in records))
        self.assertIsNone(fused[0].address)

    def test_unknown_source_lineage_does_not_count_as_an_independent_vote(self):
        from dataclasses import replace

        annuaire = parse_fixture(
            "day_source.html",
            source("annuaire-gratuit-tanger-day", "www.annuaire-gratuit.ma", "html", reuse=False),
        )
        annuaire = [replace(item, lineage_group=None) for item in annuaire]
        aidoctor = parse_fixture(
            "day_source.html",
            source("aidoctor-tanger", "aidoctor.ma", "html", reuse=False, lineage_group="aidoctor.ma"),
        )
        self.assertEqual(len(annuaire), 5)
        self.assertEqual(len(aidoctor), 5)
        self.assertEqual(fuse_records(annuaire + aidoctor), [])

    def test_same_lineage_24h_verification_is_unit_only_and_rejected_by_publisher(self):
        primary = parse_fixture("24h_source.html", source(
            "tanger-duty-relay", "pharmaciedegarde-tanger.com", "html", reuse=False,
            lineage_group="syndicat-pharmaciens-officine-tanger", verification_role="primary_extraction",
        ))
        corroborator = parse_fixture("24h_source.html", source(
            "pharmap-tanger", "pharmap.ma", "html", reuse=False,
            lineage_group="syndicat-pharmaciens-officine-tanger", verification_role="verification_corroborator",
        ))
        day_primary = parse_fixture("day_source.html", source("day-primary", "aidoctor.example", "html", lineage_group="aidoctor.ma"))
        day_secondary = parse_fixture("day_source.html", source("day-secondary", "sahha.example", "html", lineage_group="sahha.ma"))

        entries = fuse_records(primary + corroborator + day_primary + day_secondary, allow_same_lineage_verification=True)
        continuous = [entry for entry in entries if entry.duty_type == "24h"]
        daytime = [entry for entry in entries if entry.duty_type == "day"]
        self.assertEqual(len(continuous), 1)
        self.assertEqual(len(daytime), 5)
        self.assertEqual(continuous[0].verification_status, "verified")
        self.assertEqual(continuous[0].source_tier, "corroborated_syndicate_schedule")
        self.assertEqual(continuous[0].phone, "+212539946910")
        self.assertEqual(set(continuous[0].corroborated_by), {"pharmaciedegarde-tanger.com", "pharmap.ma"})
        self.assertEqual(continuous[0].lineage_groups, ("syndicat-pharmaciens-officine-tanger",))

        document = build_document(entries, TODAY.isoformat(), GENERATED)
        # This legacy same-lineage result remains unit-testable, but the production validator rejects it.
        with self.assertRaisesRegex(ValueError, "recognized source_tier"):
            validate_document(document, TODAY, minimum_tanger=5)

    def test_same_lineage_weekend_verification_is_unit_only_and_rejected_by_publisher(self):
        from dataclasses import replace

        primary_source = source(
            "tanger-duty-relay", "pharmaciedegarde-tanger.com", "html", reuse=False,
            lineage_group="syndicat-pharmaciens-officine-tanger", verification_role="primary_extraction",
        )
        corroborator_source = source(
            "pharmap-tanger", "pharmap.ma", "html", reuse=False,
            lineage_group="syndicat-pharmaciens-officine-tanger", verification_role="verification_corroborator",
        )
        primary = [replace(item, duty_type="weekend") for item in parse_fixture("24h_source.html", primary_source)]
        corroborator = [replace(item, duty_type="weekend") for item in parse_fixture("24h_source.html", corroborator_source)]
        entries = fuse_records(primary + corroborator, allow_same_lineage_verification=True)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].duty_type, "weekend")
        self.assertEqual(entries[0].source_tier, "corroborated_syndicate_schedule")
        self.assertEqual(entries[0].verification_status, "verified")
        document = build_document(entries, TODAY.isoformat(), GENERATED)
        with self.assertRaisesRegex(ValueError, "recognized source_tier"):
            validate_document(document, TODAY, minimum_tanger=1)
    def test_same_lineage_primary_and_corroborator_do_not_publish_by_default(self):
        primary = parse_fixture("24h_source.html", source(
            "tanger-duty-relay", "pharmaciedegarde-tanger.com", "html", reuse=False,
            lineage_group="syndicat-pharmaciens-officine-tanger", verification_role="primary_extraction",
        ))
        corroborator = parse_fixture("24h_source.html", source(
            "pharmap-tanger", "pharmap.ma", "html", reuse=False,
            lineage_group="syndicat-pharmaciens-officine-tanger", verification_role="verification_corroborator",
        ))
        self.assertEqual(fuse_records(primary + corroborator), [])

    def test_primary_verification_rejects_phone_mismatch_and_stale_observation(self):
        from dataclasses import replace
        primary = parse_fixture("24h_source.html", source(
            "primary", "relay.example", "html", reuse=False, lineage_group="syndicate",
            verification_role="primary_extraction",
        ))[0]
        corroborator = parse_fixture("24h_source.html", source(
            "corroborator", "pharmap.example", "html", reuse=False, lineage_group="syndicate",
            verification_role="verification_corroborator",
        ))[0]
        self.assertEqual(fuse_records([primary, replace(corroborator, phone="+212539000001")], allow_same_lineage_verification=True), [])
        stale_collected_at = datetime.combine(TODAY - timedelta(days=1), time(10, 0), TZ).isoformat()
        self.assertEqual(fuse_records([primary, replace(corroborator, collected_at=stale_collected_at)], allow_same_lineage_verification=True), [])

    def test_same_lineage_night_verification_is_unit_only(self):
        from dataclasses import replace
        primary = parse_fixture("24h_source.html", source(
            "night-primary", "pharmaciedegarde-tanger.com", "html", reuse=False,
            lineage_group="syndicat-pharmaciens-officine-tanger", verification_role="primary_extraction",
        ))[0]
        corroborator = parse_fixture("24h_source.html", source(
            "night-corroborator", "pharmap.ma", "html", reuse=False,
            lineage_group="syndicat-pharmaciens-officine-tanger", verification_role="verification_corroborator",
        ))[0]
        night_start = datetime.combine(TODAY, time(21, 0), TZ).isoformat()
        night_end = datetime.combine(TODAY + timedelta(days=1), time(9, 0), TZ).isoformat()
        records = [
            replace(primary, duty_type="night", starts_at=night_start, ends_at=night_end),
            replace(corroborator, duty_type="night", starts_at=night_start, ends_at=night_end),
        ]
        entries = fuse_records(records, allow_same_lineage_verification=True)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].duty_type, "night")
        self.assertEqual(entries[0].verification_status, "verified")
        self.assertEqual(entries[0].source_tier, "corroborated_syndicate_schedule")

    def test_full_republish_still_requires_reuse_permission_evidence(self):
        from dataclasses import replace
        records = parse_fixture("24h_source.html", source("a", "a.example", "tanger_24h", reuse=False))
        records += parse_fixture("24h_source.html", source("b", "b.example", "tanger_24h", reuse=False))
        full_republish = [replace(record, extraction_mode="full_republish") for record in records]
        self.assertEqual(fuse_records(full_republish), [])
        permitted = [
            replace(record, extraction_mode="full_republish", republish_allowed=True,
                    permission_evidence_url="https://rights.example/permission")
            for record in records
        ]
        self.assertEqual(len(fuse_records(permitted)), 1)

    def test_conflicting_contacts_are_suppressed_not_chosen(self):
        records = parse_fixture("24h_source.html", source("a", "a.example", "tanger_24h"))
        other = parse_fixture("duplicate_source.html", source("b", "b.example", "tanger_24h"))
        records[0] = records[0].__class__(**{**records[0].__dict__, "phone": "+212539000001"}) if hasattr(records[0], "__dict__") else records[0]
        # Rebuild frozen, slotted record with a deliberately conflicting value.
        from dataclasses import replace
        records[0] = replace(records[0], phone="+212539000001")
        fused = fuse_records(records + other)
        self.assertEqual(len(fused), 1)
        self.assertIsNone(fused[0].phone)
        self.assertIn("phone_conflict_suppressed", fused[0].contact_warnings)

    def test_official_override_takes_precedence_for_pharmacy_identity(self):
        web = parse_fixture("24h_source.html", source("web-a", "a.example", "tanger_24h"))[0]
        official = CollectedRecord(
            city_slug="tanger",
            pharmacy_name="Al-Andalus",
            canonical_key=web.canonical_key,
            duty_type="night",
            starts_at=datetime.combine(TODAY, time(21, 0), TZ).isoformat(),
            ends_at=datetime.combine(TODAY + timedelta(days=1), time(9, 0), TZ).isoformat(),
            collected_at=GENERATED,
            source_id="governor-circular-2026-12-08",
            source_domain="official.circular",
            source_url="https://authority.example/circular/123",
            source_record_id="record-123",
            republish_allowed=True,
            permission_evidence_url="https://authority.example/reuse",
            official=True,
            extraction_mode="official_override",
            official_evidence="Circular no. 123",
            reviewed_by="reviewer",
        )
        fused = fuse_records([web, official])
        self.assertEqual(len(fused), 1)
        self.assertEqual(fused[0].source_tier, "official_override")
        self.assertEqual(fused[0].duty_type, "night")


class ValidationAndPublisherTests(unittest.TestCase):
    def test_feed_meets_contract_and_assilah_is_truthfully_unavailable(self):
        document = sample_document()
        validate_document(document, TODAY, minimum_tanger=5)
        self.assertEqual(document.cities["tanger"].status, "available")
        self.assertEqual(document.cities["assilah"].status, "unavailable")
        self.assertEqual(document.cities["assilah"].entries, ())

    def test_service_notice_discloses_missing_24h_consensus(self):
        document = sample_document()
        day_entries = [
            entry for entry in document.cities["tanger"].entries
            if entry.duty_type != "24h"
        ]
        day_only = build_document(day_entries, TODAY.isoformat(), GENERATED)
        self.assertEqual(day_only.cities["tanger"].status, "available")
        self.assertIn("no current 24h entries met", day_only.service_notice)
        self.assertIn("not evidence that no 24h pharmacy exists", day_only.service_notice)
        self.assertIn("Call the pharmacy before travelling", day_only.service_notice)

    def test_publisher_publishes_tanger_when_assilah_is_unavailable(self):
        document = sample_document()
        self.assertEqual(document.cities["tanger"].status, "available")
        self.assertEqual(document.cities["assilah"].status, "unavailable")
        self.assertEqual(document.cities["assilah"].entries, ())
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            manifest = publish_document(document, directory, TODAY, minimum_tanger=5)
            snapshot = json.loads((directory / "latest.json").read_text(encoding="utf-8"))
            self.assertEqual(snapshot["cities"]["tanger"]["status"], "available")
            self.assertGreaterEqual(len(snapshot["cities"]["tanger"]["entries"]), 5)
            self.assertEqual(snapshot["cities"]["assilah"]["status"], "unavailable")
            self.assertEqual(snapshot["cities"]["assilah"]["entries"], [])
            self.assertEqual(manifest.city_status, {"tanger": "available", "assilah": "unavailable"})

    def test_overlapping_shift_periods_for_one_pharmacy_are_rejected(self):
        from dataclasses import replace
        document = sample_document()
        city = document.cities["tanger"]
        first = city.entries[0]
        overlapping = replace(
            first,
            duty_type="night",
            starts_at=datetime.combine(TODAY, time(20, 0), TZ).isoformat(),
            ends_at=datetime.combine(TODAY + timedelta(days=1), time(8, 0), TZ).isoformat(),
        )
        entries = (first, overlapping) + city.entries[1:]
        changed = replace(document, cities={**document.cities, "tanger": replace(city, entries=entries)})
        with self.assertRaisesRegex(ValueError, "overlapping duty windows"):
            validate_document(changed, TODAY, minimum_tanger=5)

    def test_publisher_writes_sha_and_manifest_verifies(self):
        document = sample_document()
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            manifest = publish_document(document, directory, TODAY, minimum_tanger=5)
            payload = (directory / "latest.json").read_bytes()
            self.assertEqual(hashlib.sha256(payload).hexdigest(), manifest.sha256)
            verify_published_files(directory)
            parsed_manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
            validate_manifest(payload, parsed_manifest)

    def test_tanger_publication_threshold_is_three_and_two_is_rejected(self):
        from dataclasses import replace

        document = sample_document()
        city = document.cities["tanger"]
        exactly_three = replace(city, entries=city.entries[:3])
        three_doc = replace(document, cities={**document.cities, "tanger": exactly_three})
        validate_document(three_doc, TODAY)
        with tempfile.TemporaryDirectory() as temp:
            publish_document(three_doc, Path(temp), TODAY)
        too_small = replace(city, entries=city.entries[:2])
        two_doc = replace(document, cities={**document.cities, "tanger": too_small})
        with self.assertRaisesRegex(ValueError, "minimum is 3"):
            validate_document(two_doc, TODAY)

    def test_failed_small_batch_preserves_last_valid_feed(self):
        from dataclasses import replace
        document = sample_document()
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            publish_document(document, directory, TODAY, minimum_tanger=5)
            before_latest = (directory / "latest.json").read_bytes()
            before_manifest = (directory / "manifest.json").read_bytes()

            city = document.cities["tanger"]
            too_small = replace(city, entries=city.entries[:4])
            bad_document = replace(document, cities={**document.cities, "tanger": too_small})
            with self.assertRaisesRegex(ValueError, "minimum is 5"):
                publish_document(bad_document, directory, TODAY, minimum_tanger=5)

            self.assertEqual((directory / "latest.json").read_bytes(), before_latest)
            self.assertEqual((directory / "manifest.json").read_bytes(), before_manifest)

    def test_manifest_hash_mismatch_is_rejected(self):
        document = sample_document()
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            publish_document(document, directory, TODAY, minimum_tanger=5)
            payload = (directory / "latest.json").read_bytes() + b" "
            manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                validate_manifest(payload, manifest)

    def test_deterministic_json_is_stable_for_same_document(self):
        from pharmacie_garde.publisher import deterministic_json_bytes
        document = sample_document().to_dict()
        self.assertEqual(deterministic_json_bytes(document), deterministic_json_bytes(document))




class SafeTransportTests(unittest.TestCase):
    def test_fetch_uses_user_agent_and_retries_a_transient_timeout(self):
        import requests

        html = _render_fixture("24h_source.html")

        class Response:
            def __init__(self, status_code=200, text=""):
                self.status_code = status_code
                self.text = text
                self.content = text.encode("utf-8")

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise requests.HTTPError(f"HTTP {self.status_code}")

        class FakeSession:
            def __init__(self):
                self.headers = {}
                self.page_attempts = 0
                self.calls = []

            def get(self, url, timeout):
                self.calls.append((url, timeout))
                if url.endswith("/robots.txt"):
                    return Response(status_code=404)
                self.page_attempts += 1
                if self.page_attempts == 1:
                    raise requests.Timeout("temporary timeout")
                return Response(text=html)

        fake = FakeSession()
        collector = BaseCollector([source("retry", "retry.example", "tanger_24h")], session=fake)
        fetched = collector.fetch(source("retry", "retry.example", "tanger_24h"))
        self.assertIn("Al-Andalus", fetched)
        self.assertEqual(fake.page_attempts, 2)
        self.assertIn("pharmacie-garde/1.0", fake.headers["User-Agent"])
        self.assertIn("fr-MA", fake.headers["Accept-Language"])
        self.assertEqual(fake.headers["Referer"], "https://retry.example/")
        self.assertTrue(all(timeout == (5, 15) for _, timeout in fake.calls))


class BootstrapAndOverrideTests(unittest.TestCase):
    def test_bootstrap_shell_is_not_replaced_by_an_empty_sync(self):
        from pharmacie_garde.models import CityFeed, FeedDocument

        empty = FeedDocument(
            date=TODAY.isoformat(),
            generated_at=GENERATED,
            cities={
                "tanger": CityFeed(
                    city_slug="tanger", display_name="Tanger", date=TODAY.isoformat(),
                    status="unavailable", unavailable_reason="No current permitted data."
                ),
                "assilah": CityFeed(
                    city_slug="assilah", display_name="Assilah", date=TODAY.isoformat(),
                    status="unavailable", unavailable_reason="No current source."
                ),
            },
        )
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            publish_bootstrap(empty, directory)
            before = (directory / "latest.json").read_bytes()
            with self.assertRaisesRegex(ValueError, "Tanger feed status=unavailable"):
                publish_document(empty, directory, TODAY, minimum_tanger=5)
            self.assertEqual((directory / "latest.json").read_bytes(), before)
            verify_published_files(directory)

    def test_disabled_official_override_template_is_empty(self):
        template = ROOT.parent / "data" / "overrides" / "tanger_assilah_official.json"
        self.assertEqual(load_official_override(template, TODAY), [])

    def test_official_override_without_reuse_permission_is_rejected(self):
        value = {
            "enabled": True,
            "source_code": "official-circular",
            "source_name": "Official circular",
            "publisher": "Competent authority",
            "circular_reference": "Circular 12/2026",
            "evidence_url": "https://authority.example/circular.pdf",
            "reuse_permission_confirmed": False,
            "reuse_terms_evidence_url": "https://authority.example/terms",
            "reviewed_by": "human-reviewer",
            "verified_at": GENERATED,
            "date": TODAY.isoformat(),
            "entries": [],
        }
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "override.json"
            path.write_text(json.dumps(value), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "reuse permission"):
                load_official_override(path, TODAY)


class AtomicSourceConfigurationTests(unittest.TestCase):
    def test_source_registry_activates_tanger_factual_synthesis_without_reuse_permission(self):
        value = json.loads((ROOT.parent / "config" / "sources.json").read_text(encoding="utf-8"))
        self.assertEqual(value["policy"]["extraction_mode"], "factual_synthesis")
        self.assertEqual(
            set(value["policy"]["atomic_fields"]),
            {"name", "phone", "duty_type", "city", "duty_date"},
        )
        self.assertFalse(value["policy"]["factual_synthesis_requires_reuse_permission"])
        self.assertFalse(value["policy"]["primary_extraction_verification"]["enabled"])
        profile = value["policy"]["deterministic_corroboration"]
        self.assertTrue(profile["enabled"])
        self.assertEqual(profile["source_ids"], ["pharmacies-docteurs-tanger", "aidoctor-tanger"])
        self.assertEqual(profile["expected_lineage_groups"], ["pharmacies-docteurs.ma", "aidoctor.ma"])
        self.assertEqual(profile["expected_domains"], ["pharmacies-docteurs.ma", "aidoctor.ma"])
        self.assertEqual(profile["allowed_duty_type_pair"], ["24h", "day"])
        self.assertEqual(profile["resolved_duty_type"], "day")
        self.assertEqual(profile["window_policy"], "intersection")
        self.assertTrue(profile["require_unique_one_to_one"])
        self.assertEqual(
            set(value["policy"]["reuse_permission_required_modes"]),
            {"full_republish", "official_override"},
        )
        tanger_sources = [item for item in value["sources"] if item["city_slug"] == "tanger" and item["collector"] == "html"]
        self.assertEqual(value["cities"]["tanger"]["min_entries"], 3)
        pharmacies_docteurs = next(item for item in tanger_sources if item["source_id"] == "pharmacies-docteurs-tanger")
        self.assertTrue(pharmacies_docteurs["enabled"])
        self.assertIn("pharmacy-city-period", pharmacies_docteurs["notes"])
        self.assertFalse(next(item for item in value["sources"] if item["source_id"] == "sihamaroc-assilah-night")["enabled"])
        pep = next(item for item in tanger_sources if item["source_id"] == "pharmacie-en-permanence-tanger")
        self.assertTrue(pep["allow_undated_if_changed"])
        self.assertFalse(next(item for item in tanger_sources if item["source_id"] == "sihamaroc-tanger-night")["enabled"])
        annuaire = next(item for item in tanger_sources if item["source_id"] == "annuaire-gratuit-tanger-day")
        self.assertFalse(annuaire["enabled"])
        self.assertIsNone(annuaire["lineage_group"])
        self.assertIn("permission", annuaire["notes"])
        self.assertTrue(tanger_sources)
        active_tanger_sources = [item for item in tanger_sources if item["enabled"]]
        self.assertTrue(active_tanger_sources)
        self.assertTrue(all(item["extraction_mode"] == "factual_synthesis" for item in active_tanger_sources))
        by_id = {item["source_id"]: item for item in tanger_sources}
        self.assertFalse(by_id["garde24-tanger"]["enabled"])
        self.assertFalse(by_id["telecontact-tanger-duty"]["enabled"])
        excluded = {item["source_id"]: item["reason"] for item in value["policy"]["excluded_automated_sources"]}
        self.assertIn("annuaire-gratuit-tanger-day", excluded)
        self.assertIn("prohibit", excluded["garde24-tanger"])
        self.assertIn("prohibit", excluded["telecontact-tanger-duty"])
        self.assertTrue(all(item["republish_allowed"] is False for item in tanger_sources))
        self.assertTrue(all(item["permission_evidence_url"] is None for item in tanger_sources))
        self.assertEqual(by_id["tanger-duty-relay"]["verification_role"], "primary_extraction")
        self.assertEqual(by_id["pharmap-tanger"]["verification_role"], "verification_corroborator")
        self.assertTrue(value["policy"]["primary_extraction_verification"]["allows_shared_upstream_lineage"])
        self.assertEqual(
            by_id["pharmap-tanger"]["lineage_group"],
            by_id["tanger-duty-relay"]["lineage_group"],
        )
        self.assertTrue(any(item["domain"] == "pharmap.ma" and item["city_slug"] == "assilah" for item in value["sources"]))

    def test_two_domains_with_one_upstream_lineage_are_not_independent(self):
        records = parse_fixture("24h_source.html", source("mirror-a", "a.example", "tanger_24h", lineage_group="same-syndicat-feed"))
        records += parse_fixture("duplicate_source.html", source("mirror-b", "b.example", "tanger_24h", lineage_group="same-syndicat-feed"))
        self.assertEqual(fuse_records(records), [])

    def test_source_config_loader_preserves_lineage_and_pdf_configuration(self):
        from pharmacie_garde.cli import _load_config
        _, loaded = _load_config()
        journal = next(item for item in loaded if item.source_id == "journaldetanger-weekly-pdf")
        self.assertEqual(journal.collector, "pdf")
        self.assertEqual(journal.extraction_mode, "factual_synthesis")
        self.assertEqual(journal.source_name, "lejournaldetanger.com")
        self.assertEqual(journal.lineage_group, "lejournaldetanger.com")
        self.assertIsInstance(journal.pdf_urls, tuple)
        self.assertFalse(journal.republish_allowed)
        self.assertIsNone(journal.permission_evidence_url)
        primary = next(item for item in loaded if item.source_id == "tanger-duty-relay")
        corroborator = next(item for item in loaded if item.source_id == "pharmap-tanger")
        self.assertEqual(primary.verification_role, "primary_extraction")
        self.assertEqual(corroborator.verification_role, "verification_corroborator")
        self.assertEqual(primary.lineage_group, corroborator.lineage_group)
        pharmacies_docteurs = next(item for item in loaded if item.source_id == "pharmacies-docteurs-tanger")
        self.assertTrue(pharmacies_docteurs.enabled)
        self.assertEqual(pharmacies_docteurs.lineage_group, "pharmacies-docteurs.ma")
        aidoctor = next(item for item in loaded if item.source_id == "aidoctor-tanger")
        self.assertEqual(aidoctor.lineage_group, "aidoctor.ma")
        self.assertNotEqual(aidoctor.lineage_group, primary.lineage_group)
        pep = next(item for item in loaded if item.source_id == "pharmacie-en-permanence-tanger")
        self.assertTrue(pep.allow_undated_if_changed)
        annuaire = next(item for item in loaded if item.source_id == "annuaire-gratuit-tanger-day")
        self.assertFalse(annuaire.enabled)
        self.assertIsNone(annuaire.lineage_group)

    def test_arabic_named_month_and_arabic_indic_digits_are_recognized(self):
        from pharmacie_garde.collectors.base import parse_schedule_date
        arabic_digits = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")
        label = f"السبت، {TODAY.day} دجنبر {TODAY.year}".translate(arabic_digits)
        self.assertEqual(parse_schedule_date(label), TODAY)

    def test_abbreviated_french_date_is_recognized(self):
        from pharmacie_garde.collectors.base import parse_schedule_date
        abbreviations = ("janv", "févr", "mars", "avr", "mai", "juin", "juil", "août", "sept", "oct", "nov", "déc")
        self.assertEqual(
            parse_schedule_date(f"Derniere synchronisation - {TODAY.day} {abbreviations[TODAY.month - 1]}. {TODAY.year}, 04:21"),
            TODAY,
        )


class ExtendedCollectorTests(unittest.TestCase):
    def test_pharmap_table_rows_are_extracted_as_atomic_facts(self):
        src = source("pharmap", "pharmap.ma", "html")
        html = f"""<html><body><h1>Pharmacies de garde a Tanger - aujourd'hui {TODAY.day} {FR_MONTHS[TODAY.month - 1]} {TODAY.year}</h1>
        <table><tr><th>Pharmacie</th><th>Adresse</th><th>Telephone</th><th>Type</th></tr>
        <tr><td>Pharmacie Test Centre</td><td>Rue de Test, Tanger</td><td>+212539123456</td><td>Jour</td></tr>
        <tr><td>Pharmacie Test Nuit</td><td>Centre, Tanger</td><td>+212539654321</td><td>Nuit</td></tr>
        </table></body></html>"""
        records = parse_schedule_html(html, src, TODAY)
        self.assertEqual({item.duty_type for item in records}, {"day", "night"})
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0].source_name, "pharmap.ma")

    def test_pharmacies_docteurs_uses_roster_start_date_not_next_day_or_update_stamp(self):
        tomorrow = TODAY + timedelta(days=1)
        first_label = f"{FR_WEEKDAYS[TODAY.weekday()]} {TODAY.day} {FR_MONTHS[TODAY.month - 1]}"
        second_label = _date_label(tomorrow)
        cards = []
        for index in range(1, 4):
            cards.append(
                f"""
                <li class="pharmacy-card">
                  <h4>Pharmacie Test Roster {index}</h4>
                  <p>24h Ouverte actuellement</p>
                  <p>24h/24</p>
                  <p>Téléphone: +2125391234{index:02d}</p>
                </li>
                """
            )
        html = f"""<html><body>
          <h1>Pharmacie de garde à Tanger</h1>
          <p class="pharmacy-city-period">
            <time datetime="{TODAY.isoformat()}">{first_label}</time> –
            <time datetime="{tomorrow.isoformat()}">{second_label}</time>
          </p>
          <span class="pharmacy-city-trust-stamp">
            Données modifiées le <time datetime="{TODAY.isoformat()}T19:34:21+00:00">12/12/2026 à 19:34</time>
          </span>
          <p>Garde en cours : 20h00 → 09h00 demain</p>
          <ul>{''.join(cards)}</ul>
        </body></html>"""
        src = source(
            "pharmacies-docteurs-tanger",
            "pharmacies-docteurs.ma",
            "html",
            reuse=False,
            lineage_group="pharmacies-docteurs.ma",
        )

        records = parse_schedule_html(html, src, TODAY)
        self.assertEqual(len(records), 3)
        self.assertEqual({item.duty_type for item in records}, {"24h"})
        self.assertTrue(all(
            item.starts_at == datetime.combine(TODAY, time(9, 0), TZ).isoformat()
            and item.ends_at == datetime.combine(tomorrow, time(9, 0), TZ).isoformat()
            for item in records
        ))

        stale_range = html.replace(
            f'datetime="{TODAY.isoformat()}"',
            f'datetime="{(TODAY - timedelta(days=1)).isoformat()}"',
            1,
        ).replace(
            f'datetime="{tomorrow.isoformat()}"',
            f'datetime="{TODAY.isoformat()}"',
            1,
        )
        with self.assertRaisesRegex(ValueError, "stale or undated"):
            parse_schedule_html(stale_range, src, TODAY)

        malformed_range = html.replace(
            f'datetime="{tomorrow.isoformat()}"',
            f'datetime="{(TODAY + timedelta(days=2)).isoformat()}"',
            1,
        )
        with self.assertRaisesRegex(ValueError, "one-day local interval"):
            parse_schedule_html(malformed_range, src, TODAY)

    def test_pharmacies_docteurs_excludes_neighborhood_rollup_cards(self):
        tomorrow = TODAY + timedelta(days=1)
        html = f"""<html><body>
          <p class="pharmacy-city-period">
            <time datetime="{TODAY.isoformat()}">{_date_label(TODAY)}</time>
            <time datetime="{tomorrow.isoformat()}">{_date_label(tomorrow)}</time>
          </p>
          <ul>
            <li class="pharmacy-card">
              <h4>Al Aouama العوامة (1 pharmacie)</h4>
              <p>Garde 24h/24</p>
              <p>Téléphone: +212601440335</p>
            </li>
            <li class="pharmacy-card">
              <h4>Pharmacie Salmoun</h4>
              <p>Garde 24h/24</p>
              <p>Téléphone: +212601440335</p>
            </li>
          </ul>
        </body></html>"""
        src = source(
            "pharmacies-docteurs-tanger",
            "pharmacies-docteurs.ma",
            "html",
            reuse=False,
            lineage_group="pharmacies-docteurs.ma",
        )

        records = parse_schedule_html(html, src, TODAY)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].pharmacy_name, "Pharmacie Salmoun")
        self.assertEqual(records[0].phone, "+212601440335")

    def test_annuaire_gratuit_tanger_uses_its_twelve_day_cards_and_23h_close(self):
        src = source(
            "annuaire-gratuit-tanger-day",
            "www.annuaire-gratuit.ma",
            "html",
            reuse=False,
            lineage_group=None,
        )
        cards = []
        for index in range(1, 13):
            cards.append(
                f"""
                <li class="ag_pharmacy_card ag-phc is-open">
                  <a><h3 class="ag-phc-name">Pharmacie Annuaire Test {index}</h3></a>
                  <div class="ag-pharmacy-details">
                    <p>Garde de jour — ouvert jusqu'à 23h</p>
                    <p>Téléphone: +2125391234{index:02d}</p>
                  </div>
                </li>
                """
            )
        html = f"""<html><head><title>Pharmacie de garde Tanger {TODAY.day} {FR_MONTHS[TODAY.month - 1]} {TODAY.year}</title></head>
        <body>
          <h1>Pharmacies de garde à Tanger - {TODAY.day} {FR_MONTHS[TODAY.month - 1]} {TODAY.year}</h1>
          <p>12 pharmacies de garde du Jour ouvertes aujourd'hui à Tanger.</p>
          <p>0 ouvertes 24h/24. Garde de jour jusqu'à 23h.</p>
          <ul class="ag_pharmacy_list">{''.join(cards)}</ul>
        </body></html>"""
        records = parse_schedule_html(html, src, TODAY)
        self.assertEqual(len(records), 12)
        self.assertEqual({item.duty_type for item in records}, {"day"})
        self.assertTrue(all(
            item.starts_at == datetime.combine(TODAY, time(9, 0), TZ).isoformat()
            and item.ends_at == datetime.combine(TODAY, time(23, 0), TZ).isoformat()
            for item in records
        ))
        self.assertTrue(all(item.address is None for item in records))
        self.assertEqual(len({item.canonical_key for item in records}), 12)

    def test_pharmacie_en_permanence_zero_day_coverage_is_not_misclassified(self):
        src = source(
            "pharmacie-en-permanence-tanger",
            "pharmacieenpermanence.ma",
            "html",
        )
        html = f"""<html><body>
        <h1>Pharmacies de garde à Tanger {_date_label(TODAY)}</h1>
        <div>Toutes 6 24 h / 24 0 Jour 0 Nuit 0</div>
        <article><h3>Pharmacie Test</h3><p>20h–09h</p></article>
        </body></html>"""
        with self.assertRaisesRegex(ValueError, "zero classified day guards") as raised:
            parse_schedule_html(html, src, TODAY)
        self.assertIn(
            "displayed_total=6, 24h/24=0, Jour=0, Nuit=0",
            str(raised.exception),
        )

    def test_structured_json_schedule_yields_atomic_current_day_facts(self):
        import json
        src = source("structured", "structured.example", "html")
        payload = {
            "city": {"slug": "tanger"},
            "latestDate": TODAY.isoformat(),
            "pharmacies": [{
                "name": "Pharmacie JSON Test",
                "phone": "+212539123456",
                "address": "Centre, Tanger",
                "shiftType": "day",
            }],
        }
        html = (
            f"<html><body><h1>Pharmacies de garde à Tanger {_date_label(TODAY)}</h1>"
            f'<script type="application/json">{json.dumps(payload, ensure_ascii=False)}</script>'
            "</body></html>"
        )
        records = parse_schedule_html(html, src, TODAY)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].pharmacy_name, "Pharmacie JSON Test")
        self.assertEqual(records[0].phone, "+212539123456")
        self.assertEqual(records[0].duty_type, "day")
        self.assertEqual(records[0].starts_at, datetime.combine(TODAY, time(9, 0), TZ).isoformat())
        self.assertEqual(records[0].ends_at, datetime.combine(TODAY, time(21, 0), TZ).isoformat())
        self.assertEqual(records[0].extraction_mode, "factual_synthesis")

    def test_stale_source_is_isolated_while_current_peer_continues(self):
        import requests

        current_html = _render_fixture("24h_source.html")
        stale_html = _render_fixture("stale_source.html")

        class Response:
            def __init__(self, text="", status_code=200):
                self.text = text
                self.content = text.encode("utf-8")
                self.status_code = status_code
            def raise_for_status(self):
                if self.status_code >= 400:
                    raise requests.HTTPError(f"HTTP {self.status_code}")

        class Session:
            def __init__(self):
                self.headers = {}
            def get(self, url, timeout):
                if url.endswith("/robots.txt"):
                    return Response(status_code=404)
                return Response(stale_html if "stale" in url else current_html)

        current = source("current", "current.example", "html")
        stale = source("stale", "stale.example", "html")
        records = BaseCollector([current, stale], session=Session()).collect(TODAY)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].source_id, "current")


class EphemeralPDFTests(unittest.TestCase):
    def test_ephemeral_pdf_extract_and_purge(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from pharmacie_garde.collectors.pdf_ephemeral import EphemeralPDFCollector

        with tempfile.TemporaryDirectory() as temp:
            inbox = Path(temp) / "raw_inbox"
            inbox.mkdir()
            pdf_path = inbox / "current-duty.pdf"
            pdf_path.write_bytes(b"%PDF-1.4 test fixture")
            page_text = (
                f"{_date_label(TODAY)}\n"
                "Garde 24h/24\n"
                "Pharmacie Test Centrale +212 5 39 12 34 56\n"
            )
            fake_reader = lambda *args, **kwargs: SimpleNamespace(
                pages=[SimpleNamespace(extract_text=lambda: page_text)]
            )
            with patch("pharmacie_garde.collectors.pdf_ephemeral.PdfReader", side_effect=fake_reader):
                records = EphemeralPDFCollector([], inbox).collect(TODAY)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0].duty_type, "24h")
            self.assertEqual(records[0].phone, "+212539123456")
            self.assertFalse(pdf_path.exists())
            self.assertEqual(list(inbox.rglob("*.pdf")), [])

    def test_stale_pdf_is_purged_even_when_no_facts_are_emitted(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from pharmacie_garde.collectors.pdf_ephemeral import EphemeralPDFCollector

        with tempfile.TemporaryDirectory() as temp:
            inbox = Path(temp) / "raw_inbox"
            inbox.mkdir()
            pdf_path = inbox / "stale.pdf"
            pdf_path.write_bytes(b"%PDF-1.4 stale fixture")
            fake_reader = lambda *args, **kwargs: SimpleNamespace(
                pages=[SimpleNamespace(extract_text=lambda: "1 February 2026\nPharmacie Test")]
            )
            with patch("pharmacie_garde.collectors.pdf_ephemeral.PdfReader", side_effect=fake_reader):
                records = EphemeralPDFCollector([], inbox).collect(TODAY)
            self.assertEqual(records, [])
            self.assertFalse(pdf_path.exists())

    def test_remote_pdf_requires_application_pdf_and_purges_temp_file(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from pharmacie_garde.collectors.base import SourceConfig
        from pharmacie_garde.collectors.pdf_ephemeral import EphemeralPDFCollector

        class Response:
            def __init__(self, status_code=200, headers=None):
                self.status_code = status_code
                self.headers = headers or {}
                self.text = ""
            def raise_for_status(self):
                if self.status_code >= 400:
                    raise RuntimeError("HTTP error")
            def iter_content(self, chunk_size):
                yield b"%PDF-1.4 temporary fixture"
            def close(self):
                pass

        class Session:
            def __init__(self):
                self.headers = {}
            def get(self, url, timeout, **kwargs):
                if url.endswith("/robots.txt"):
                    return Response(404)
                return Response(200, {"Content-Type": "application/pdf"})

        src = SourceConfig(
            source_id="weekly-pdf",
            domain="weekly.example",
            city_slug="tanger",
            collector="pdf",
            url="https://weekly.example/current.pdf",
            enabled=True,
            extraction_mode="factual_synthesis",
            pdf_urls=("https://weekly.example/current.pdf",),
            lineage_group="weekly.example",
            source_name="weekly.example",
        )
        page_text = (
            f"{_date_label(TODAY)}\n"
            "Garde 24h/24\n"
            "Pharmacie PDF Centrale +212 5 39 12 34 56\n"
        )
        fake_reader = lambda *args, **kwargs: SimpleNamespace(
            pages=[SimpleNamespace(extract_text=lambda: page_text)]
        )
        with tempfile.TemporaryDirectory() as temp:
            with patch("pharmacie_garde.collectors.pdf_ephemeral.PdfReader", side_effect=fake_reader):
                records = EphemeralPDFCollector([src], Path(temp), session=Session()).collect(TODAY)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0].source_url, "https://weekly.example/current.pdf")
            self.assertEqual(list(Path(temp).glob("*.pdf")), [])




if __name__ == "__main__":
    unittest.main()
