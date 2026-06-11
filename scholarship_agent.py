#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sys
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse, urlunparse

import requests
import yaml
from bs4 import BeautifulSoup, Tag
from dateutil import parser as date_parser


ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
DEFAULT_SOURCES = ROOT / "config" / "sources.yml"
DEFAULT_PROFILE = ROOT / "config" / "profile.yml"
DEFAULT_CSV = DATA_DIR / "scholarships.csv"
DEFAULT_JSON = DATA_DIR / "scholarships.json"

SHEET_COLUMNS = [
    "id",
    "name",
    "source",
    "status",
    "award_amount",
    "deadline",
    "deadline_raw",
    "institutions",
    "state_or_territory",
    "fit_score",
    "fit_reasons",
    "summary",
    "url",
    "first_seen",
    "last_seen",
]


@dataclass
class Scholarship:
    id: str
    name: str
    source: str
    status: str = ""
    award_amount: str = ""
    deadline: str = ""
    deadline_raw: str = ""
    institutions: str = ""
    state_or_territory: str = ""
    fit_score: int = 0
    fit_reasons: str = ""
    summary: str = ""
    url: str = ""
    first_seen: str = ""
    last_seen: str = ""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def canonicalize_url(url: str) -> str:
    parsed = urlparse(url)
    return urlunparse((parsed.scheme, parsed.netloc.lower(), parsed.path.rstrip("/"), "", "", ""))


def stable_id(name: str, url: str) -> str:
    raw = f"{clean_text(name).lower()}|{canonicalize_url(url)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def parse_deadline(raw: str) -> str:
    raw = clean_text(raw)
    if not raw or raw.lower() in {"tbd", "n/a"}:
        return ""
    raw = re.sub(r"\s+\d{1,2}:\d{2}\s*(?:AM|PM)?\s*(?:CT|ET|MT|PT)\b", "", raw, flags=re.I)
    try:
        return date_parser.parse(raw, fuzzy=True).date().isoformat()
    except (ValueError, OverflowError):
        return ""


def load_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def fetch(url: str) -> BeautifulSoup:
    response = requests.get(
        url,
        timeout=30,
        headers={
            "User-Agent": "ScholarshipCollector/1.0 (+personal scholarship tracking)",
            "Accept": "text/html,application/xhtml+xml",
        },
    )
    response.raise_for_status()
    return BeautifulSoup(response.text, "html.parser")


def post_json(url: str, payload: dict[str, Any]) -> dict[str, Any]:
    response = requests.post(
        url,
        json=payload,
        timeout=30,
        headers={
            "User-Agent": "ScholarshipCollector/1.0 (+personal scholarship tracking)",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Origin": "https://bigfuture.collegeboard.org",
            "Referer": "https://bigfuture.collegeboard.org/scholarship-search",
        },
    )
    response.raise_for_status()
    return response.json()


def field_from_lines(lines: list[str], label: str) -> str:
    prefix = label.lower()
    for index, line in enumerate(lines):
        lowered = line.lower()
        if lowered.startswith(prefix):
            inline_value = clean_text(line[len(label) :])
            if inline_value:
                return inline_value
            if index + 1 < len(lines):
                return clean_text(lines[index + 1])
    return ""


def scholarship_summary(lines: list[str], title: str) -> str:
    skipped_labels = {"Award Amount", "Deadline", "Institutions", "State/Territory"}
    skipped_values = {title, "Open", "Closed", "Coming Soon", "Learn More"}
    for index, line in enumerate(lines):
        if line in skipped_labels or line in skipped_values:
            continue
        if index > 0 and lines[index - 1] in skipped_labels:
            continue
        if len(line) > 40:
            return line
    return ""


def keyword_matches(keyword: str, text: str) -> bool:
    keyword = keyword.lower().strip()
    if not keyword:
        return False
    if len(keyword) <= 3 and keyword.replace("+", "").isalnum():
        return re.search(rf"(?<![a-z0-9]){re.escape(keyword)}(?![a-z0-9])", text) is not None
    return keyword in text


def parse_scholarship_america(source: dict[str, Any]) -> list[Scholarship]:
    url = source["url"]
    soup = fetch(url)
    cards: list[Scholarship] = []

    for link in soup.select("a[href]"):
        title = clean_text(link.get_text(" "))
        if not title or title.lower() in {"learn more", "browse scholarships"}:
            continue

        card = link.find_parent()
        for _ in range(4):
            if not isinstance(card, Tag):
                break
            text = clean_text(card.get_text(" | "))
            if "Award Amount" in text and "Deadline" in text:
                break
            card = card.find_parent()
        if not isinstance(card, Tag):
            continue

        lines = [clean_text(part) for part in card.get_text("\n").split("\n") if clean_text(part)]
        if "Award Amount" not in " ".join(lines) or "Deadline" not in " ".join(lines):
            continue

        item_url = urljoin(url, link["href"])
        status = next((line for line in lines if line in {"Open", "Closed", "Coming Soon"}), "")
        deadline_raw = field_from_lines(lines, "Deadline")
        scholarship = Scholarship(
            id=stable_id(title, item_url),
            name=title,
            source=source["name"],
            status=status,
            award_amount=field_from_lines(lines, "Award Amount"),
            deadline=parse_deadline(deadline_raw),
            deadline_raw=deadline_raw,
            institutions=field_from_lines(lines, "Institutions"),
            state_or_territory=field_from_lines(lines, "State/Territory"),
            summary=scholarship_summary(lines, title),
            url=item_url,
        )
        cards.append(scholarship)

    return dedupe(cards)


def parse_generic(source: dict[str, Any]) -> list[Scholarship]:
    url = source["url"]
    soup = fetch(url)
    scholarships: list[Scholarship] = []

    for link in soup.select("a[href]"):
        name = clean_text(link.get_text(" "))
        if len(name) < 6 or "scholarship" not in name.lower():
            continue
        container = link.find_parent(["article", "section", "li", "div"]) or link
        text = clean_text(container.get_text(" "))
        deadline_match = re.search(r"(deadline|due date)[:\s]+([^|.;]+(?:\d{4})?)", text, re.I)
        amount_match = re.search(r"(\$[\d,]+(?:\s*-\s*\$?[\d,]+)?(?:\s*(?:award|scholarship))?)", text, re.I)
        item_url = urljoin(url, link["href"])
        deadline_raw = clean_text(deadline_match.group(2)) if deadline_match else ""
        scholarships.append(
            Scholarship(
                id=stable_id(name, item_url),
                name=name,
                source=source["name"],
                award_amount=amount_match.group(1) if amount_match else "",
                deadline=parse_deadline(deadline_raw),
                deadline_raw=deadline_raw,
                summary=text[:400],
                url=item_url,
            )
        )

    return dedupe(scholarships)


def parse_bigfuture(source: dict[str, Any]) -> list[Scholarship]:
    api_url = "https://scholarshipsearch-api.collegeboard.org/scholarships"
    include_fields = [
        "cbScholarshipId",
        "programTitleSlug",
        "programReferenceId",
        "programOrganizationName",
        "scholarshipMaximumAward",
        "programName",
        "openDate",
        "closeDate",
        "isMeritBased",
        "isNeedBased",
        "awardVerificationCriteriaDescription",
        "programSelfDescription",
        "eligibilityCriteriaDescription",
        "blurb",
    ]
    rows: list[Scholarship] = []
    search_terms = source.get("search_terms") or [""]
    for term in search_terms:
        criteria: dict[str, Any] = {"includeFields": include_fields}
        if term:
            criteria["keyword"] = term
        payload = {
            "config": {"size": int(source.get("results_per_term", 8)), "from": 0},
            "criteria": criteria,
        }
        data = post_json(api_url, payload)
        for item in data.get("data", []):
            name = clean_text(item.get("programName", ""))
            if not name:
                continue
            deadline_raw = clean_text(item.get("closeDate", ""))
            max_award = item.get("scholarshipMaximumAward")
            summary = clean_text(
                item.get("blurb")
                or item.get("programSelfDescription")
                or item.get("eligibilityCriteriaDescription")
                or ""
            )
            eligibility = clean_text(item.get("eligibilityCriteriaDescription") or "")
            organization = clean_text(item.get("programOrganizationName") or "")
            rows.append(
                Scholarship(
                    id=stable_id(name, str(item.get("cbScholarshipId") or item.get("programReferenceId") or source["url"])),
                    name=name,
                    source=source["name"],
                    status="Open",
                    award_amount=f"${float(max_award):,.0f}" if max_award else "",
                    deadline=parse_deadline(deadline_raw),
                    deadline_raw=deadline_raw,
                    institutions=organization,
                    summary=clean_text(" ".join(part for part in [summary, eligibility] if part)),
                    url=source["url"],
                )
            )
    return dedupe(rows)


def parse_scholarships_com(source: dict[str, Any]) -> list[Scholarship]:
    url = source["url"]
    soup = fetch(url)
    cards: list[Scholarship] = []

    for slide in soup.select(".slick-slide"):
        lines = [clean_text(part) for part in slide.get_text("\n").split("\n") if clean_text(part)]
        if "Amount:" not in lines or "Deadline:" not in lines:
            continue
        amount_index = lines.index("Amount:")
        deadline_index = lines.index("Deadline:")
        if amount_index == 0 or amount_index + 1 >= len(lines) or deadline_index + 1 >= len(lines):
            continue

        title = lines[amount_index - 1]
        if not title or "scholarship" not in title.lower():
            continue

        deadline_raw = lines[deadline_index + 1]
        summary = next(
            (
                line
                for line in lines[deadline_index + 2 :]
                if len(line) > 60 and line not in {"Scholarship Details", "Eligibility Criteria", "Application Process"}
            ),
            "",
        )
        cards.append(
            Scholarship(
                id=stable_id(title, url),
                name=title,
                source=source["name"],
                status="Open",
                award_amount=lines[amount_index + 1],
                deadline=parse_deadline(deadline_raw),
                deadline_raw=deadline_raw,
                summary=summary,
                url=url,
            )
        )

    return dedupe(cards)


def dedupe(items: list[Scholarship]) -> list[Scholarship]:
    seen: dict[str, Scholarship] = {}
    for item in items:
        seen.setdefault(item.id, item)
    return list(seen.values())


def score_fit(item: Scholarship, profile: dict[str, Any]) -> Scholarship:
    student = profile.get("student", {})
    reasons: list[str] = []
    score = 0

    state = item.state_or_territory.lower()
    for wanted in student.get("states", []):
        if wanted.lower() in state:
            score += 25
            reasons.append(f"state: {wanted}")

    institutions = item.institutions.lower()
    for wanted in student.get("institutions", []):
        if wanted.lower() in institutions:
            score += 20
            reasons.append(f"institution: {wanted}")

    haystack = " ".join([item.name, item.summary, item.institutions, item.state_or_territory]).lower()
    for keyword in student.get("keywords", []):
        if keyword_matches(keyword, haystack):
            score += 10
            reasons.append(f"keyword: {keyword}")

    if item.status.lower() == "open":
        score += 30
        reasons.append("currently open")
    elif item.status.lower() == "coming soon":
        score += 15
        reasons.append("coming soon")

    item.fit_score = score
    item.fit_reasons = "; ".join(reasons)
    return item


def merge_with_history(current: list[Scholarship], previous_path: Path) -> list[Scholarship]:
    seen_at = now_iso()
    previous: dict[str, dict[str, Any]] = {}
    if previous_path.exists():
        previous_items = json.loads(previous_path.read_text(encoding="utf-8"))
        previous = {item["id"]: item for item in previous_items}

    merged: list[Scholarship] = []
    for item in current:
        old = previous.get(item.id, {})
        item.first_seen = old.get("first_seen") or seen_at
        item.last_seen = seen_at
        merged.append(item)
    return merged


def apply_filters(items: list[Scholarship], profile: dict[str, Any]) -> list[Scholarship]:
    filters = profile.get("filters", {})
    include_closed = bool(filters.get("include_closed", False))
    minimum_score = int(filters.get("minimum_fit_score", 0))
    disqualifying_keywords = [keyword.lower() for keyword in filters.get("disqualifying_keywords", [])]

    filtered = []
    for item in items:
        if not include_closed and not is_still_open(item):
            continue
        eligibility_text = " ".join(
            [item.name, item.summary, item.institutions, item.state_or_territory, item.source]
        ).lower()
        if any(keyword in eligibility_text for keyword in disqualifying_keywords):
            continue
        if item.fit_score < minimum_score:
            continue
        filtered.append(item)
    return sorted(filtered, key=lambda row: (row.deadline or "9999-99-99", -row.fit_score, row.name.lower()))


def is_still_open(item: Scholarship) -> bool:
    status = item.status.lower()
    if status == "closed":
        return False
    if item.deadline:
        try:
            return date.fromisoformat(item.deadline) >= date.today()
        except ValueError:
            return status in {"open", "coming soon"}
    return status in {"open", "coming soon"}


def write_json(items: list[Scholarship], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([asdict(item) for item in items], indent=2), encoding="utf-8")


def write_csv(items: list[Scholarship], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=SHEET_COLUMNS)
        writer.writeheader()
        for item in items:
            writer.writerow({column: getattr(item, column) for column in SHEET_COLUMNS})


def sync_google_sheet(items: list[Scholarship], worksheet_name: str = "Scholarships") -> None:
    sheet_id = os.environ.get("GOOGLE_SHEET_ID")
    service_account_json = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON")
    credentials_file = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")

    if not sheet_id:
        print("GOOGLE_SHEET_ID is not set; skipped Google Sheets sync.", file=sys.stderr)
        return

    import gspread

    if service_account_json:
        credentials = json.loads(service_account_json)
        client = gspread.service_account_from_dict(credentials)
    elif credentials_file:
        client = gspread.service_account(filename=credentials_file)
    else:
        print(
            "Set GOOGLE_SERVICE_ACCOUNT_JSON or GOOGLE_APPLICATION_CREDENTIALS to sync Google Sheets.",
            file=sys.stderr,
        )
        return

    spreadsheet = client.open_by_key(sheet_id)
    try:
        worksheet = spreadsheet.worksheet(worksheet_name)
    except gspread.WorksheetNotFound:
        worksheet = spreadsheet.add_worksheet(title=worksheet_name, rows=1000, cols=len(SHEET_COLUMNS))

    values = [SHEET_COLUMNS] + [
        [str(getattr(item, column) or "") for column in SHEET_COLUMNS] for item in items
    ]
    worksheet.clear()
    worksheet.update(values, value_input_option="USER_ENTERED")


def collect(args: argparse.Namespace) -> list[Scholarship]:
    sources_config = load_yaml(Path(args.sources))
    profile = load_yaml(Path(args.profile))
    collected: list[Scholarship] = []

    parsers = {
        "bigfuture": parse_bigfuture,
        "scholarship_america": parse_scholarship_america,
        "scholarships_com": parse_scholarships_com,
        "generic": parse_generic,
    }

    for source in sources_config.get("sources", []):
        parser_name = source.get("parser", "generic")
        parser = parsers.get(parser_name)
        if not parser:
            print(f"Unknown parser '{parser_name}' for {source.get('name')}; skipping.", file=sys.stderr)
            continue
        try:
            collected.extend(parser(source))
        except requests.RequestException as exc:
            print(f"Could not fetch {source.get('name')}: {exc}", file=sys.stderr)

    scored = [score_fit(item, profile) for item in dedupe(collected)]
    merged = merge_with_history(scored, Path(args.json_output))
    return apply_filters(merged, profile)


def main() -> int:
    parser = argparse.ArgumentParser(description="Collect scholarships and optionally sync them to Google Sheets.")
    parser.add_argument("--sources", default=str(DEFAULT_SOURCES), help="Path to sources.yml")
    parser.add_argument("--profile", default=str(DEFAULT_PROFILE), help="Path to profile.yml")
    parser.add_argument("--csv-output", default=str(DEFAULT_CSV), help="CSV output path")
    parser.add_argument("--json-output", default=str(DEFAULT_JSON), help="JSON history output path")
    parser.add_argument("--sync-google-sheet", action="store_true", help="Sync results to Google Sheets")
    args = parser.parse_args()

    items = collect(args)
    write_json(items, Path(args.json_output))
    write_csv(items, Path(args.csv_output))
    if args.sync_google_sheet:
        sync_google_sheet(items)

    print(f"Collected {len(items)} scholarships.")
    print(f"CSV: {Path(args.csv_output).resolve()}")
    print(f"JSON: {Path(args.json_output).resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
