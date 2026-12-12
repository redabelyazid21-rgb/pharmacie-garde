









from __future__ import annotations

import json
import re
import sys
import subprocess
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from pharmacie_garde.collectors.base import SourceConfig, parse_schedule_html, source_schedule_date
from pharmacie_garde.normalize import normalize_name, normalize_phone
from pharmacie_garde.validator import validate_manifest

_CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "sources.json"
_CONFIG_VALUE = json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
_CONFIGURED_SOURCES = {
    item["source_id"]: SourceConfig(
        source_id=item["source_id"],
        domain=item["domain"],
        city_slug=item["city_slug"],
        collector=item["collector"],
        url=item["url"],
        enabled=bool(item.get("enabled", False)),
        extraction_mode=item.get("extraction_mode", "factual_synthesis"),
        lineage_group=item.get("lineage_group"),
        source_name=item.get("source_name", item["domain"]),
        verification_role=item.get("verification_role"),
        allow_undated_if_changed=bool(item.get("allow_undated_if_changed", False)),
    )
    for item in _CONFIG_VALUE.get("sources", [])
}

USER_AGENT = (
    "pharmacie-garde-source-audit/1.0 "
    "(+https://github.com/redabelyazid21-rgb/pharmacie-garde; public duty-source audit)"
)
TIMEZONE = ZoneInfo("Africa/Casablanca")
MAX_BYTES = 5_000_000
CANDIDATES = (
    ("sihamaroc-tanger-night", "tanger", "https://sihamaroc.com/pharmacies/tanger/nuit", "independent-candidate"),
    ("sihamaroc-assilah-night", "assilah", "https://sihamaroc.com/pharmacies/asilah/nuit", "independent-candidate"),
    ("infozone-tanger", "tanger", "https://infozone.ma/pharmacies-de-garde/tanger", "syndicat-lineage-until-proven-otherwise"),
    ("pharmacies-docteurs-tanger", "tanger", "https://pharmacies-docteurs.ma/pharmacie-de-garde-tanger/", "candidate-date-sensitive"),
    ("pharmacie-en-permanence-tanger", "tanger", "https://tanger.pharmacieenpermanence.ma/", "undated-requires-anti-stale-and-independent-consensus"),
    ("tanger-duty-relay", "tanger", "https://pharmaciedegarde-tanger.com/", "syndicat-lineage-primary"),
    ("pharmap-tanger", "tanger", "https://pharmap.ma/tanger", "syndicat-lineage-corrob"),
    ("aidoctor-tanger", "tanger", "https://aidoctor.ma/pharmacie-de-garde/tanger", "independent-candidate"),
    ("sahha-tanger", "tanger", "https://sahha.ma/pharmacie-de-garde/tanger/", "independent-candidate-http-403-prior"),
    ("sahha-tanger-al-aouama", "tanger", "https://sahha.ma/pharmacie-de-garde/tanger/al-aouama", "unknown-lineage-neighbourhood-duty-list"),
    ("sahha-tanger-route-rahrah", "tanger", "https://sahha.ma/pharmacie-de-garde/tanger/route-rahrah", "unknown-lineage-neighbourhood-duty-list"),
    ("annuaire-gratuit-tanger-day", "tanger", "https://www.annuaire-gratuit.ma/pharmacie-garde-tanger/garde-jour.html", "unknown-lineage-current-day-list"),
    ("sosdoc-tanger-duty", "tanger", "https://sosdoc.ma/ar/pharmacies-de-garde/tangier", "unknown-lineage-current-day-list"),
    ("sosdoc-tanger-fr", "tanger", "https://sosdoc.ma/fr/pharmacies-de-garde/tangier", "unknown-lineage-current-day-list-french-route"),
    ("medicament-maroc-tanger", "tanger", "https://medicament-maroc.com/pharmacies-de-garde/tanger", "candidate-current-day-directory-list"),
    ("pharmaciedetanger-tanger", "tanger", "https://www.pharmaciedetanger.com/", "candidate-independent-duty-preview"),
    ("saidalia-tanger", "tanger", "https://saidalia.ma/en/garde/tanger/", "candidate-cross-checked-aggregator"),
    ("med-ma-tanger-night", "tanger", "https://www.med.ma/pharmacie/garde-24-24/tanger", "directory-candidate-not-yet-verified-as-duty-feed"),
    ("med-ma-tanger-day", "tanger", "https://www.med.ma/pharmacie/garde-jour/tanger", "directory-candidate-not-yet-verified-as-duty-feed"),
    ("lespagesmaghreb-home", "tanger", "https://www.lespagesmaghreb.com/", "home-page-only-unverified"),
    ("aidoctor-assilah", "assilah", "https://aidoctor.ma/pharmacie-de-garde/assilah", "independent-candidate-http-404-prior"),
    ("sahha-assilah", "assilah", "https://sahha.ma/pharmacie-de-garde/asilah/", "independent-candidate-http-403-prior"),
    ("annuaire-gratuit-assilah", "assilah", "https://www.annuaire-gratuit.ma/pharmacie-garde-asilah.html", "current-day-list-to-be-verified"),
)

def robots_allow(session: requests.Session, url: str) -> tuple[bool, str]:
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    robots_url = f"{origin}/robots.txt"
    try:
        response = session.get(robots_url, timeout=(5, 12), allow_redirects=True)
        if response.status_code in (404, 410):
            return True, f"robots_http_{response.status_code}_no_policy_file"
        if response.status_code >= 400:
            return False, f"robots_http_{response.status_code}"
        parser = RobotFileParser()
        parser.set_url(robots_url)
        parser.parse(response.text.splitlines())
        allowed = parser.can_fetch(USER_AGENT, url)
        return allowed, "robots_allowed" if allowed else "robots_disallow"
    except requests.RequestException as exc:
        return False, f"robots_unavailable_{type(exc).__name__}"

def inspect(source_id: str, city: str, url: str, today_date: date, previous_feed_date: date | None, previous_pharmacy_names: set[str]) -> dict:
    session = requests.Session()
    session.headers.update({
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.5",
        "Accept-Language": "fr-MA,fr;q=0.9,ar-MA;q=0.8,en;q=0.5",
    })
    allowed, robots_result = robots_allow(session, url)
    if not allowed:
        session.close()
        return {"http_status": None, "robots": robots_result, "final_url": None,
                "content_type": None, "page_date": None, "pharmacy_headings": 0,
                "schedule_signal": False, "candidate_status": "not_fetched_robots",
                "parsed_records": 0, "parse_duty_types": [], "parse_result": "not_run"}
    try:
        response = session.get(url, timeout=(5, 15), allow_redirects=True)
        status = response.status_code
        content_type = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
        final_url = response.url
        if urlparse(final_url).scheme != "https":
            return {"http_status": status, "robots": robots_result, "final_url": final_url,
                    "content_type": content_type, "page_date": None, "pharmacy_headings": 0,
                    "schedule_signal": False, "candidate_status": "redirected_off_https",
                    "parsed_records": 0, "parse_duty_types": [], "parse_result": "not_run"}
        if status != 200:
            return {"http_status": status, "robots": robots_result, "final_url": final_url,
                    "content_type": content_type, "page_date": None, "pharmacy_headings": 0,
                    "schedule_signal": False, "candidate_status": "http_not_200",
                    "parsed_records": 0, "parse_duty_types": [], "parse_result": "not_run"}
        if len(response.content) > MAX_BYTES or "html" not in content_type:
            return {"http_status": status, "robots": robots_result, "final_url": final_url,
                    "content_type": content_type, "page_date": None, "pharmacy_headings": 0,
                    "schedule_signal": False, "candidate_status": "not_bounded_html",
                    "parsed_records": 0, "parse_duty_types": [], "parse_result": "not_run"}
        soup = BeautifulSoup(response.text, "html.parser")
        page_text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
        date_signals = []
        date_token_pattern = re.compile(
            r"(?<!\d)(?:20\d{2}-\d{2}-\d{2}|\d{1,2}[/.]\d{1,2}[/.]20\d{2}|\d{1,2}\s+[A-Za-zéûôîàùç]{3,12}\.?\s+20\d{2})(?!\d)",
            re.I,
        )
        for node in [soup.title, *soup.find_all("h1"), *soup.find_all("time")]:
            if node is None:
                continue
            value = re.sub(r"\s+", " ", node.get_text(" ", strip=True))
            if value and date_token_pattern.search(value):
                date_signals.append({
                    "tag": node.name,
                    "class": node.get("class", []),
                    "datetime": node.get("datetime"),
                    "date_tokens": date_token_pattern.findall(value)[:4],
                })
        dom_structure = None
        if source_id in {"sihamaroc-tanger-night", "pharmacies-docteurs-tanger", "pharmacie-en-permanence-tanger", "annuaire-gratuit-tanger-day", "sosdoc-tanger-duty", "annuaire-gratuit-assilah"}:
            from collections import Counter
            class_counts = Counter()
            for node in soup.find_all(["article", "div", "li", "section", "h1", "h2", "h3", "h4", "table", "tr"]):
                classes = node.get("class") or []
                if classes:
                    class_counts[f"{node.name}:" + ".".join(classes)] += 1
            heading_structure = []
            for node in soup.find_all(["h2", "h3", "h4"])[:30]:
                parent = node.parent
                heading_structure.append({
                    "tag": node.name,
                    "class": node.get("class", []),
                    "text_length": len(node.get_text(" ", strip=True)),
                    "parent_tag": parent.name if parent else None,
                    "parent_class": parent.get("class", []) if parent else [],
                })
            li_signatures = []
            for node in soup.find_all("li"):
                value = re.sub(r"\\s+", " ", node.get_text(" ", strip=True))
                phone_signal = bool(re.search(r"(?:\\+212|0[5-7])(?:[ .()-]*\\d){8,10}", value))
                duty_signals = {
                    "24h": bool(re.search(r"24\\s*h|24\\s*heures?", value, re.I)),
                    "night": bool(re.search(r"nuit|night", value, re.I)),
                    "day": bool(re.search(r"jour|day", value, re.I)),
                    "weekend": bool(re.search(r"week\\s*-?\\s*end", value, re.I)),
                }
                if len(value) >= 20 and (phone_signal or any(duty_signals.values())):
                    child_tags = Counter(child.name for child in node.find_all(True, recursive=False))
                    li_signatures.append({
                        "class": node.get("class", []),
                        "text_length": len(value),
                        "phone_signal": phone_signal,
                        "duty_signals": duty_signals,
                        "child_tags": dict(child_tags),
                        "parent_tag": node.parent.name if node.parent else None,
                        "parent_class": node.parent.get("class", []) if node.parent else [],
                    })
                if len(li_signatures) >= 40:
                    break
            json_ld_signatures = []
            for script in soup.find_all("script", type="application/ld+json")[:10]:
                try:
                    payload = json.loads(script.string or script.get_text())
                except (TypeError, ValueError):
                    continue
                objects = payload if isinstance(payload, list) else [payload]
                item_samples = []
                hours_counter = Counter()
                item_list_total = 0
                for top in objects:
                    if not isinstance(top, dict):
                        continue
                    entries = top.get("itemListElement") or []
                    item_list_total += len(entries) if isinstance(entries, list) else 0
                    for entry in entries[:20] if isinstance(entries, list) else []:
                        if not isinstance(entry, dict):
                            continue
                        item = entry.get("item") if isinstance(entry.get("item"), dict) else entry
                        if not isinstance(item, dict):
                            continue
                        raw_hours = item.get("specialOpeningHoursSpecification") or item.get("openingHoursSpecification") or []
                        if isinstance(raw_hours, dict):
                            raw_hours = [raw_hours]
                        hours_schema = []
                        for hours in raw_hours[:5] if isinstance(raw_hours, list) else []:
                            if isinstance(hours, dict):
                                signature = (
                                    str(hours.get("validFrom") or ""),
                                    str(hours.get("validThrough") or ""),
                                    str(hours.get("opens") or ""),
                                    str(hours.get("closes") or ""),
                                )
                                hours_counter[signature] += 1
                                hours_schema.append({
                                    "keys": sorted(hours.keys())[:20],
                                    "opens": hours.get("opens"),
                                    "closes": hours.get("closes"),
                                    "validFrom": hours.get("validFrom"),
                                    "validThrough": hours.get("validThrough"),
                                    "dayOfWeek_count": len(hours.get("dayOfWeek", [])) if isinstance(hours.get("dayOfWeek"), list) else int(bool(hours.get("dayOfWeek"))),
                                })
                        item_samples.append({
                            "outer_keys": sorted(entry.keys())[:20],
                            "item_keys": sorted(item.keys())[:30],
                            "item_type": item.get("@type"),
                            "name_type": type(item.get("name")).__name__,
                            "url_present": bool(item.get("url")),
                            "telephone_present": bool(item.get("telephone")),
                            "address_present": bool(item.get("address")),
                            "hours_schema": hours_schema,
                            "description_length": len(str(item.get("description") or "")),
                        })
                json_ld_signatures.append({
                    "top_level_types": [str(item.get("@type")) for item in objects if isinstance(item, dict)][:5],
                    "graph_count": sum(len(item.get("@graph", [])) for item in objects if isinstance(item, dict)),
                    "item_list_count": item_list_total,
                    "hours_signature_counts": [
                        {"validFrom": key[0], "validThrough": key[1], "opens": key[2], "closes": key[3], "count": count}
                        for key, count in sorted(hours_counter.items())
                    ],
                    "item_samples": item_samples[:8],
                })
            dom_structure = {
                "element_counts": {tag: len(soup.find_all(tag)) for tag in ("article", "h1", "h2", "h3", "h4", "table", "tr", "li")},
                "class_counts": dict(class_counts.most_common(35)),
                "heading_structure": heading_structure,
                "li_signatures": li_signatures,
                "json_ld_signatures": json_ld_signatures,
            }
        headings = {
            re.sub(r"\s+", " ", node.get_text(" ", strip=True)).casefold()
            for node in soup.find_all(["h1", "h2", "h3", "h4", "strong"])
            if re.search(r"pharmacie|pharmacy", node.get_text(" ", strip=True), re.I)
        }
        date_rejection = None
        if source_id == "pharmacies-docteurs-tanger":
            try:
                page_date_value = source_schedule_date(
                    soup, _CONFIGURED_SOURCES[source_id], page_text
                )
                page_date = page_date_value.isoformat() if page_date_value else None
            except ValueError as exc:
                page_date = None
                date_rejection = str(exc)[:160]
        else:
            date_match = re.search(
                r"(?<!\d)(20\d{2})-(\d{2})-(\d{2})(?!\d)|"
                r"(?<!\d)(\d{1,2})[/.](\d{1,2})[/.](20\d{2})(?!\d)|"
                r"(?<!\d)(\d{1,2})\s+([A-Za-zéûôîàùç]{3,12})\.?\s+(20\d{2})(?!\d)",
                page_text,
                re.I,
            )
            page_date = date_match.group(0) if date_match else None
        schedule_signal = bool(re.search(
            r"pharmacie.{0,40}(?:de garde|garde)|(?:de garde|garde).{0,40}pharmacie|"
            r"permanence|\b24\s*h\s*/?\s*24\b|\bjour\b|\bnuit\b",
            page_text,
            re.I,
        ))
        if not schedule_signal:
            status_label = "http_200_no_duty_schedule_signal"
        elif not headings:
            status_label = "http_200_schedule_signal_no_pharmacy_headings"
        elif date_rejection:
            status_label = "http_200_invalid_duty_period"
        elif page_date is None:
            status_label = "http_200_undated_requires_anti_stale"
        else:
            status_label = "http_200_dated_schedule_candidate"

        parsed_records = 0
        parse_duty_types = []
        parse_result = "not_run"
        fingerprints = []
        if schedule_signal and headings:
            parsed_source = _CONFIGURED_SOURCES.get(source_id)
            if parsed_source is None:
                parsed_source = SourceConfig(
                    source_id=source_id,
                    domain=urlparse(url).netloc.lower(),
                    city_slug=city,
                    collector="html",
                    url=url,
                    enabled=True,
                    extraction_mode="factual_synthesis",
                    # Unknown lineage stays unknown; a different domain is not proof of independence.
                    lineage_group=None,
                    source_name=urlparse(url).netloc.lower(),
                )
            try:
                parsed = parse_schedule_html(response.text, parsed_source, today_date, previous_feed_date=previous_feed_date, previous_pharmacy_names=previous_pharmacy_names)
                parsed_records = len(parsed)
                parse_duty_types = sorted({item.duty_type for item in parsed})
                parse_result = "parsed"
                if source_id == "pharmacie-en-permanence-tanger" and page_date is None:
                    status_label = "http_200_undated_anti_stale_diff_pass"
                import hashlib
                fingerprints = []
                window_counts = {}
                for item in parsed:
                    name_key = normalize_name(item.pharmacy_name)
                    phone_key = normalize_phone(item.phone) or ""
                    window_key = "|".join((item.duty_type, item.starts_at, item.ends_at))
                    window_counts[window_key] = window_counts.get(window_key, 0) + 1
                    def digest(value: str) -> str:
                        return hashlib.sha256(value.encode("utf-8")).hexdigest()
                    fingerprints.append({
                        "strict": digest("|".join((name_key, phone_key, window_key))),
                        "name": digest("|".join((name_key, window_key))),
                        "phone": digest("|".join((phone_key, window_key))) if phone_key else None,
                        "name_only": digest(name_key),
                        "phone_only": digest(phone_key) if phone_key else None,
                    })

            except Exception as exc:
                parse_result = f"rejected_{type(exc).__name__}:{str(exc)[:100]}"
        return {
            "http_status": status,
            "robots": robots_result,
            "final_url": final_url,
            "content_type": content_type,
            "page_date": page_date,
            "date_rejection": date_rejection,
            "date_signals_from_title_h1_time": date_signals,
            "dom_structure": dom_structure,
            "pharmacy_headings": len(headings),
            "schedule_signal": schedule_signal,
            "candidate_status": status_label,
            "parsed_records": parsed_records,
            "parse_duty_types": parse_duty_types,
            "parse_result": parse_result,
            "parsed_window_counts": locals().get("window_counts", {}),
            "fingerprints": fingerprints,
            "lineage_group": parsed_source.lineage_group if schedule_signal and headings and parse_result == "parsed" else None,
        }
    except requests.RequestException as exc:
        return {"http_status": None, "robots": robots_result, "final_url": None,
                "content_type": None, "page_date": None, "pharmacy_headings": 0,
                "schedule_signal": False, "candidate_status": f"fetch_error_{type(exc).__name__}",
                "parsed_records": 0, "parse_duty_types": [], "parse_result": "not_run"}
    finally:
        session.close()

def main() -> int:
    today_date = datetime.now(TIMEZONE).date()
    today = today_date.isoformat()
    previous_feed_date = None
    previous_pharmacy_names: set[str] = set()
    repo_root = Path(__file__).resolve().parents[1]
    latest_path = repo_root / "feeds" / "tanger-assilah" / "latest.json"
    manifest_path = latest_path.with_name("manifest.json")
    try:
        relative_latest = latest_path.relative_to(repo_root).as_posix()
        relative_manifest = manifest_path.relative_to(repo_root).as_posix()
        latest_bytes = subprocess.check_output(
            ["git", "show", f"HEAD:{relative_latest}"], cwd=repo_root
        )
        manifest_bytes = subprocess.check_output(
            ["git", "show", f"HEAD:{relative_manifest}"], cwd=repo_root
        )
        validate_manifest(latest_bytes, json.loads(manifest_bytes.decode("utf-8")))
        previous_value = json.loads(latest_bytes.decode("utf-8"))
        candidate_date = date.fromisoformat(previous_value["date"])
        previous_tanger = previous_value["cities"]["tanger"]
        manifest_value = json.loads(manifest_bytes.decode("utf-8"))
        if (
            candidate_date == today_date - timedelta(days=1)
            and manifest_value.get("date") == candidate_date.isoformat()
            and manifest_value.get("status") == "available"
            and previous_tanger.get("date") == candidate_date.isoformat()
            and previous_tanger.get("status") == "available"
        ):
            previous_feed_date = candidate_date
            previous_pharmacy_names = {
                normalize_name(item.get("pharmacy_name", ""))
                for item in previous_tanger.get("entries", []) if item.get("pharmacy_name")
            }
    except Exception as exc:
        print(f"Yesterday baseline unavailable: {type(exc).__name__}")
    print(f"GitHub Actions source audit — Morocco date {today}; verified baseline={previous_feed_date}")
    print("No page HTML, full text, names, phone numbers or addresses are persisted.")
    results = []
    for source_id, city, url, lineage_note in CANDIDATES:
        result = inspect(source_id, city, url, today_date, previous_feed_date, previous_pharmacy_names)
        row = {"source_id": source_id, "city": city, "lineage_note": lineage_note, **result}
        results.append(row)
        print(json.dumps({key: value for key, value in row.items() if key != "fingerprints"}, ensure_ascii=True, sort_keys=True))
    by_id = {item["source_id"]: item for item in results}
    pairs = (
        ("tanger-duty-relay", "pharmap-tanger"),
        ("pharmacie-en-permanence-tanger", "tanger-duty-relay"),
        ("pharmacie-en-permanence-tanger", "sihamaroc-tanger-night"),
        ("sihamaroc-tanger-night", "pharmap-tanger"),
        ("pharmacie-en-permanence-tanger", "sihamaroc-tanger-night"),
        ("pharmacie-en-permanence-tanger", "aidoctor-tanger"),
        ("pharmacie-en-permanence-tanger", "pharmap-tanger"),
        ("pharmacies-docteurs-tanger", "sihamaroc-tanger-night"),
        ("pharmacies-docteurs-tanger", "aidoctor-tanger"),
        ("pharmacies-docteurs-tanger", "tanger-duty-relay"),
        ("pharmacies-docteurs-tanger", "pharmap-tanger"),
        ("sihamaroc-tanger-night", "aidoctor-tanger"),
        ("aidoctor-tanger", "pharmap-tanger"),
        ("sihamaroc-assilah-night", "aidoctor-assilah"),
        ("annuaire-gratuit-tanger-day", "sosdoc-tanger-duty"),
        ("annuaire-gratuit-tanger-day", "sosdoc-tanger-fr"),
        ("annuaire-gratuit-tanger-day", "medicament-maroc-tanger"),
        ("annuaire-gratuit-tanger-day", "pharmaciedetanger-tanger"),
        ("annuaire-gratuit-tanger-day", "saidalia-tanger"),
        ("annuaire-gratuit-tanger-day", "sihamaroc-tanger-night"),
        ("annuaire-gratuit-tanger-day", "pharmacies-docteurs-tanger"),
        ("annuaire-gratuit-assilah", "sihamaroc-assilah-night"),
        ("sosdoc-tanger-duty", "sihamaroc-tanger-night"),
        ("sahha-tanger-al-aouama", "pharmap-tanger"),
        ("sahha-tanger-al-aouama", "sihamaroc-tanger-night"),
        ("sahha-tanger-route-rahrah", "pharmap-tanger"),
        ("sahha-tanger-route-rahrah", "sihamaroc-tanger-night"),
        ("sahha-tanger-route-rahrah", "aidoctor-tanger"),
        ("annuaire-gratuit-tanger-day", "aidoctor-tanger"),
        ("sosdoc-tanger-duty", "aidoctor-tanger"),
    )
    for left_id, right_id in pairs:
        left = by_id.get(left_id, {})
        right = by_id.get(right_id, {})
        left_fps = left.get("fingerprints", [])
        right_fps = right.get("fingerprints", [])
        report = {}
        for key in ("strict", "name", "phone", "name_only", "phone_only"):
            lvalues = {item[key] for item in left_fps if item.get(key)}
            rvalues = {item[key] for item in right_fps if item.get(key)}
            report[key] = len(lvalues & rvalues)
        left_lineage = left.get("lineage_group")
        right_lineage = right.get("lineage_group")
        independent_lineages = bool(left_lineage and right_lineage and left_lineage != right_lineage)
        print(json.dumps({
            "corroboration_pair": [left_id, right_id],
            "left_lineage": left_lineage,
            "right_lineage": right_lineage,
            "independent_lineages": independent_lineages,
            "independently_corroborated_strict_windows": report["strict"] if independent_lineages else 0,
            "matching_duty_windows": report,
        }, ensure_ascii=True, sort_keys=True))
    eligible = [
        item for item in results
        if item["http_status"] == 200
        and item["robots"] in {"robots_allowed", "robots_http_404_no_policy_file", "robots_http_410_no_policy_file"}
        and item["schedule_signal"]
        and item["pharmacy_headings"] > 0
        and item["parsed_records"] > 0
    ]
    print("Candidate URLs with HTTP 200 + permitted robots + actual records from current parser:",
          ", ".join(item["source_id"] for item in eligible) or "none")
    # This audit never authorizes extraction or publication; the producer applies all evidence gates.
    return 0

if __name__ == "__main__":
    sys.exit(main())
