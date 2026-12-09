from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import date
from pathlib import Path

from pharmacie_garde.models import FeedDocument, FeedManifest
from pharmacie_garde.validator import validate_document, validate_manifest


def deterministic_json_bytes(value: dict) -> bytes:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    return text.encode("utf-8")


def _atomic_write(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def publish_document(document: FeedDocument, directory: Path, expected_date: date, minimum_tanger: int = 5) -> FeedManifest:
    """Validate completely before touching the currently published files."""
    validate_document(document, expected_date=expected_date, minimum_tanger=minimum_tanger)
    latest_bytes = deterministic_json_bytes(document.to_dict())
    digest = hashlib.sha256(latest_bytes).hexdigest()
    all_entries = [entry for city in document.cities.values() for entry in city.entries]
    manifest = FeedManifest(
        date=document.date,
        generated_at=document.generated_at,
        latest_file="latest.json",
        size_bytes=len(latest_bytes),
        sha256=digest,
        # Tanger is the configured publication gate; unavailable Assilah must not
        # downgrade a valid Tanger feed or prevent its atomic publication.
        status="available" if document.cities["tanger"].status == "available" else "unavailable",
        city_status={slug: city.status for slug, city in document.cities.items()},
        source_ids=tuple(sorted({source for entry in all_entries for source in entry.source_ids})),
    )
    manifest_bytes = deterministic_json_bytes(manifest.to_dict())
    _atomic_write(directory / "latest.json", latest_bytes)
    _atomic_write(directory / "manifest.json", manifest_bytes)
    return manifest


def publish_bootstrap(document: FeedDocument, directory: Path) -> FeedManifest:
    """Write only an explicitly unavailable empty shell; never invent schedule rows."""
    if document.source_tier is not None or document.verified_at is not None:
        raise ValueError("bootstrap document cannot claim source tier or verification")
    if any(city.status != "unavailable" or city.entries for city in document.cities.values()):
        raise ValueError("bootstrap must have unavailable cities and zero entries")
    latest_bytes = deterministic_json_bytes(document.to_dict())
    digest = hashlib.sha256(latest_bytes).hexdigest()
    manifest = FeedManifest(
        date=document.date,
        generated_at=document.generated_at,
        latest_file="latest.json",
        size_bytes=len(latest_bytes),
        sha256=digest,
        status="unavailable",
        city_status={slug: city.status for slug, city in document.cities.items()},
        source_ids=(),
    )
    _atomic_write(directory / "latest.json", latest_bytes)
    _atomic_write(directory / "manifest.json", deterministic_json_bytes(manifest.to_dict()))
    return manifest


def verify_published_files(directory: Path) -> None:
    latest_bytes = (directory / "latest.json").read_bytes()
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    validate_manifest(latest_bytes, manifest)
