


from __future__ import annotations

import json
import re
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from pharmacie_garde.collectors.base import SourceConfig, parse_schedule_html
from pharmacie_garde.normalize import normalize_name, normalize_phone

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
    ("sahha-tanger", "tanger", "https://sahha.ma/pharmacie-de-garde/tanger/", "independent-candidate"),
    ("med-ma-tanger-night", "tanger", "https://www.med.ma/pharmacie/garde-24-24/tanger", "candidate"),
    ("med-ma-tanger-day", "tanger", "https://www.med.ma/pharmacie/garde-jour/tanger", "candidate"),
    ("lespagesmaghreb-home", "tanger", "https://www.lespagesmaghreb.com/", "home-page-only-unverified"),
    ("aidoctor-assilah", "assilah", "https://aidoctor.ma/pharmacie-de-garde/assilah", "independent-candidate"),
    ("sahha-assilah", "assilah", "https://sahha.ma/pharmacie-de-garde/asilah/", "independent-candidate"),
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

def inspect(source_id: str, city: str, url: str, today_date) -> dict:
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
        headings = {
            re.sub(r"\s+", " ", node.get_text(" ", strip=True)).casefold()
            for node in soup.find_all(["h1", "h2", "h3", "h4", "strong"])
            if re.search(r"pharmacie|pharmacy", node.get_text(" ", strip=True), re.I)
        }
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
        elif page_date is None:
            status_label = "http_200_undated_requires_anti_stale"
        else:
            status_label = "http_200_dated_schedule_candidate"

        parsed_records = 0
        parse_duty_types = []
        parse_result = "not_run"
        fingerprints = []
        if schedule_signal and headings:
            parsed_source = SourceConfig(
                source_id=source_id,
                domain=urlparse(url).netloc.lower(),
                city_slug=city,
                collector="html",
                url=url,
                enabled=True,
                extraction_mode="factual_synthesis",
                lineage_group={
                    "pharmap-tanger": "syndicat-pharmaciens-officine-tanger",
                    "infozone-tanger": "syndicat-pharmaciens-officine-tanger",
                    "sihamaroc-tanger-night": "sihamaroc.com",
                    "sihamaroc-assilah-night": "sihamaroc.com",
                    "aidoctor-tanger": "aidoctor.ma",
                    "pharmacie-en-permanence-tanger": "pharmacieenpermanence.ma",
                }.get(source_id, source_id),
                source_name=urlparse(url).netloc.lower(),
            )
            try:
                parsed = parse_schedule_html(response.text, parsed_source, today_date)
                parsed_records = len(parsed)
                parse_duty_types = sorted({item.duty_type for item in parsed})
                parse_result = "parsed"
                import hashlib
                fingerprints = []
                for item in parsed:
                    name_key = normalize_name(item.pharmacy_name)
                    phone_key = normalize_phone(item.phone) or ""
                    window_key = "|".join((item.duty_type, item.starts_at, item.ends_at))
                    def digest(value: str) -> str:
                        return hashlib.sha256(value.encode("utf-8")).hexdigest()
                    fingerprints.append({
                        "strict": digest("|".join((name_key, phone_key, window_key))),
                        "name": digest("|".join((name_key, window_key))),
                        "phone": digest("|".join((phone_key, window_key))) if phone_key else None,
                    })

            except Exception as exc:
                parse_result = f"rejected_{type(exc).__name__}:{str(exc)[:100]}"
        return {
            "http_status": status,
            "robots": robots_result,
            "final_url": final_url,
            "content_type": content_type,
            "page_date": page_date,
            "pharmacy_headings": len(headings),
            "schedule_signal": schedule_signal,
            "candidate_status": status_label,
            "parsed_records": parsed_records,
            "parse_duty_types": parse_duty_types,
            "parse_result": parse_result,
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
    print(f"GitHub Actions source audit — Morocco date {today}")
    print("No page HTML, full text, names, phone numbers or addresses are persisted.")
    results = []
    for source_id, city, url, lineage_note in CANDIDATES:
        result = inspect(source_id, city, url, today_date)
        row = {"source_id": source_id, "city": city, "lineage_note": lineage_note, **result}
        results.append(row)
        print(json.dumps({key: value for key, value in row.items() if key != "fingerprints"}, ensure_ascii=True, sort_keys=True))
    by_id = {item["source_id"]: item for item in results}
    pairs = (
        ("tanger-duty-relay", "pharmap-tanger"),
        ("sihamaroc-tanger-night", "pharmap-tanger"),
        ("sihamaroc-tanger-night", "aidoctor-tanger"),
        ("aidoctor-tanger", "pharmap-tanger"),
        ("sihamaroc-assilah-night", "aidoctor-assilah"),
    )
    for left_id, right_id in pairs:
        left = by_id.get(left_id, {})
        right = by_id.get(right_id, {})
        left_fps = left.get("fingerprints", [])
        right_fps = right.get("fingerprints", [])
        report = {}
        for key in ("strict", "name", "phone"):
            lvalues = {item[key] for item in left_fps if item.get(key)}
            rvalues = {item[key] for item in right_fps if item.get(key)}
            report[key] = len(lvalues & rvalues)
        print(json.dumps({
            "corroboration_pair": [left_id, right_id],
            "left_lineage": left.get("lineage_group"),
            "right_lineage": right.get("lineage_group"),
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
