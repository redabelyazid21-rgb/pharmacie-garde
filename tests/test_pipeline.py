from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from datetime import date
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
TODAY = date(2026, 12, 8)
TZ = ZoneInfo(TIMEZONE)
GENERATED = "2026-12-08T10:00:00+01:00"


def source(source_id: str, domain: str, collector: str, reuse: bool = True) -> SourceConfig:
    return SourceConfig(
        source_id=source_id,
        domain=domain,
        city_slug="tanger",
        collector=collector,
        url=f"https://{domain}/pharmacies",
        enabled=True,
        republish_allowed=reuse,
        permission_evidence_url="https://rights.example/permission" if reuse else None,
    )


def parse_fixture(filename: str, src: SourceConfig):
    return parse_schedule_html((FIXTURES / filename).read_text(encoding="utf-8"), src, TODAY)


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

    def test_moroccan_phone_formats_are_canonicalized(self):
        self.assertEqual(normalize_phone("05 39 94 69 10"), "+212539946910")
        self.assertEqual(normalize_phone("+212 539 94 69 10"), "+212539946910")
        self.assertEqual(normalize_phone("00212 539 94 69 10"), "+212539946910")
        self.assertEqual(normalize_phone("0612345678"), "+212612345678")
        self.assertIsNone(normalize_phone("0112233445"))


class CollectorTests(unittest.TestCase):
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
            parse_schedule_html((FIXTURES / "stale_source.html").read_text(encoding="utf-8"), src, TODAY)

    def test_assilah_missing_page_does_not_create_records(self):
        src = SourceConfig("assilah", "assilah.example", "assilah", "tanger_day", "https://assilah.example", True, True, "https://rights.example")
        with self.assertRaisesRegex(ValueError, "no parseable duty cards"):
            parse_schedule_html((FIXTURES / "assilah_unavailable.html").read_text(encoding="utf-8"), src, TODAY)


class FusionTests(unittest.TestCase):
    def test_night_and_day_survive_and_duplicate_is_merged(self):
        entries = fuse_records(sample_records())
        self.assertEqual(len(entries), 6)
        self.assertEqual(sum(item.duty_type == "24h" for item in entries), 1)
        self.assertEqual(sum(item.duty_type == "day" for item in entries), 5)
        continuous = next(item for item in entries if item.duty_type == "24h")
        self.assertEqual(continuous.corroborated_by, ("directory.example", "relay-one.example"))
        self.assertEqual(continuous.phone, "+212539946910")
        self.assertEqual(continuous.address, "118 boulevard Mohammed V, Tanger")

    def test_unpermitted_web_sources_never_enter_the_public_feed(self):
        records = parse_fixture("24h_source.html", source("a", "a.example", "tanger_24h", reuse=False))
        records += parse_fixture("24h_source.html", source("b", "b.example", "tanger_24h", reuse=False))
        self.assertEqual(fuse_records(records), [])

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
            starts_at="2026-12-08T21:00:00+01:00",
            ends_at="2026-12-09T09:00:00+01:00",
            collected_at=GENERATED,
            source_id="governor-circular-2026-12-08",
            source_domain="official.circular",
            source_url="https://authority.example/circular/123",
            source_record_id="record-123",
            republish_allowed=True,
            permission_evidence_url="https://authority.example/reuse",
            official=True,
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

    def test_overlapping_shift_periods_for_one_pharmacy_are_rejected(self):
        from dataclasses import replace
        document = sample_document()
        city = document.cities["tanger"]
        first = city.entries[0]
        overlapping = replace(
            first,
            duty_type="night",
            starts_at="2026-12-08T20:00:00+01:00",
            ends_at="2026-12-09T08:00:00+01:00",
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

        html = (FIXTURES / "24h_source.html").read_text(encoding="utf-8")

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
            "verified_at": "2026-12-08T12:00:00+01:00",
            "date": TODAY.isoformat(),
            "entries": [],
        }
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "override.json"
            path.write_text(json.dumps(value), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "reuse permission"):
                load_official_override(path, TODAY)


if __name__ == "__main__":
    unittest.main()
