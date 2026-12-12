from __future__ import annotations

import argparse
import json
import logging
import subprocess
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from pharmacie_garde.collectors.base import BaseCollector, SourceConfig
from pharmacie_garde.collectors.official_override import load_official_override
from pharmacie_garde.fusion import build_document, fuse_records
from pharmacie_garde.models import CityFeed, FeedDocument, TIMEZONE
from pharmacie_garde.publisher import publish_bootstrap, publish_document, verify_published_files
from pharmacie_garde.validator import validate_manifest
from pharmacie_garde.normalize import normalize_name

ROOT = Path(__file__).resolve().parents[2]
FEED_DIR = ROOT / "feeds" / "tanger-assilah"
TZ = ZoneInfo(TIMEZONE)
LOG = logging.getLogger("pharmacie_garde")


def _now():
    return datetime.now(TZ)


def _load_config():
    value = json.loads((ROOT / "config" / "sources.json").read_text(encoding="utf-8"))
    sources = [
        SourceConfig(
            source_id=item["source_id"],
            domain=item["domain"],
            city_slug=item["city_slug"],
            collector=item["collector"],
            url=item["url"],
            enabled=bool(item.get("enabled", False)),
            republish_allowed=(
                bool(item.get("republish_allowed", False))
                if item.get("extraction_mode", "factual_synthesis") != "factual_synthesis"
                else False
            ),
            permission_evidence_url=item.get("permission_evidence_url"),
            extraction_mode=item.get("extraction_mode", "factual_synthesis"),
            pdf_urls=tuple(item.get("pdf_urls", [])),
            lineage_group=item.get("lineage_group"),
            source_name=item.get("source_name", item["domain"]),
            verification_role=item.get("verification_role"),
            allow_undated_if_changed=bool(item.get("allow_undated_if_changed", False)),
        )
        for item in value.get("sources", [])
    ]
    return value, sources


def _load_previous_day_tanger_baseline(today: date) -> tuple[date | None, set[str]]:
    latest = FEED_DIR / "latest.json"
    try:
        # Read the committed Git objects, not the Windows autocrlf worktree bytes.
        # This keeps the previous-day SHA-256 check exact and cross-platform.
        relative_latest = latest.relative_to(ROOT).as_posix()
        relative_manifest = (FEED_DIR / "manifest.json").relative_to(ROOT).as_posix()
        latest_bytes = subprocess.check_output(
            ["git", "show", f"HEAD:{relative_latest}"], cwd=ROOT
        )
        manifest_bytes = subprocess.check_output(
            ["git", "show", f"HEAD:{relative_manifest}"], cwd=ROOT
        )
        value = json.loads(latest_bytes.decode("utf-8"))
        manifest = json.loads(manifest_bytes.decode("utf-8"))
        validate_manifest(latest_bytes, manifest)
        previous_date = date.fromisoformat(value["date"])
        tanger = value["cities"]["tanger"]
        if manifest.get("date") != previous_date.isoformat() or manifest.get("status") != "available":
            LOG.warning("undated-source baseline rejected: manifest date/status does not match the committed previous-day feed")
            return None, set()
        if previous_date != today - timedelta(days=1):
            LOG.warning("undated-source baseline rejected: latest.date=%s expected=%s", previous_date, today - timedelta(days=1))
            return None, set()
        if tanger.get("date") != previous_date.isoformat() or tanger.get("status") != "available":
            LOG.warning("undated-source baseline rejected: prior Tanger snapshot is not available/current")
            return None, set()
        names = {
            normalize_name(item.get("pharmacy_name", ""))
            for item in tanger.get("entries", [])
            if item.get("pharmacy_name")
        }
        return previous_date, {name for name in names if name}
    except Exception as exc:
        LOG.warning("undated-source baseline unavailable: %s", exc)
        return None, set()

def _empty_document(now, reason: str) -> FeedDocument:
    date_text = now.date().isoformat()
    cities = {
        "tanger": CityFeed(
            city_slug="tanger",
            display_name="Tanger",
            date=date_text,
            status="unavailable",
            unavailable_reason=reason,
        ),
        "assilah": CityFeed(
            city_slug="assilah",
            display_name="Assilah",
            date=date_text,
            status="unavailable",
            unavailable_reason="No current Assilah schedule source is configured or verified.",
        ),
    }
    return FeedDocument(date=date_text, generated_at=now.isoformat(), cities=cities)


def bootstrap() -> int:
    FEED_DIR.mkdir(parents=True, exist_ok=True)
    latest = FEED_DIR / "latest.json"
    if latest.exists():
        verify_published_files(FEED_DIR)
        LOG.info("existing feed found; bootstrap left it untouched")
        return 0
    manifest = publish_bootstrap(
        _empty_document(_now(), "Initial feed shell: waiting for current permitted and corroborated schedule data."),
        FEED_DIR,
    )
    LOG.info("bootstrap feed created; status=%s sha256=%s", manifest.status, manifest.sha256)
    return 0


def sync() -> int:
    now = _now()
    today = now.date()
    config, sources = _load_config()
    records = []
    # Every collector handles its own source failures; one bad page never cancels peers.
    html_sources = [
        source for source in sources
        if source.collector != "pdf" and source.extraction_mode in {"factual_synthesis", "full_republish"}
    ]
    previous_feed_date, previous_pharmacy_names = _load_previous_day_tanger_baseline(today)
    records.extend(BaseCollector(
        html_sources,
        previous_feed_date=previous_feed_date,
        previous_pharmacy_names=previous_pharmacy_names,
    ).collect(today))
    from pharmacie_garde.collectors.pdf_ephemeral import EphemeralPDFCollector
    records.extend(EphemeralPDFCollector(sources, ROOT / "raw_inbox").collect(today))
    try:
        records.extend(load_official_override(
            ROOT / "data" / "overrides" / "tanger_assilah_official.json",
            today,
        ))
    except Exception as exc:
        LOG.error("official override rejected: %s", exc)

    allow_same_lineage = bool(
        config.get("policy", {})
        .get("primary_extraction_verification", {})
        .get("enabled", False)
    )
    entries = fuse_records(
        records,
        allow_same_lineage_verification=allow_same_lineage,
        deterministic_profile=config.get("policy", {}).get("deterministic_corroboration"),
    )
    reasons = {}
    if not entries:
        reasons["tanger"] = (
            "No current records met the minimum two-source factual-consensus and evidence requirements. "
            "The previous published feed was preserved."
        )
    document = build_document(entries, today.isoformat(), now.isoformat(), reasons)

    try:
        manifest = publish_document(
            document,
            FEED_DIR,
            expected_date=today,
            minimum_tanger=int(config["cities"]["tanger"]["min_entries"]),
        )
    except Exception as exc:
        LOG.warning("publication refused; previous feed preserved: %s", exc)
        if not (FEED_DIR / "latest.json").exists():
            publish_bootstrap(_empty_document(now, f"Initial source validation failed: {exc}"), FEED_DIR)
        return 1

    duty_counts = {
        duty_type: sum(entry.duty_type == duty_type for entry in document.cities["tanger"].entries)
        for duty_type in ("day", "night", "24h", "weekend")
    }
    LOG.info(
        "published date=%s tanger=%s assilah=%s duty_counts=%s source_tier=%s sha256=%s",
        document.date,
        len(document.cities["tanger"].entries),
        len(document.cities["assilah"].entries),
        duty_counts,
        document.cities["tanger"].source_tier,
        manifest.sha256,
    )
    return 0


def verify() -> int:
    verify_published_files(FEED_DIR)
    LOG.info("latest.json / manifest.json SHA-256 and byte length verified")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Tanger-Assilah automated pharmacy duty feed.")
    parser.add_argument("command", choices=("bootstrap", "sync", "verify"))
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.command == "bootstrap":
        return bootstrap()
    if args.command == "sync":
        return sync()
    return verify()


if __name__ == "__main__":
    raise SystemExit(main())
