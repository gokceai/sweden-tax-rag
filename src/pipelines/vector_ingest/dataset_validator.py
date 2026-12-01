"""Read and validate the exact JSONL rows an ingest run will write."""

import argparse
from collections import Counter
from datetime import date
import json
from pathlib import Path
import re
from urllib.parse import urlsplit


TEXT_FIELDS = {
    "chunk_id", "doc_id", "title", "source", "authority", "jurisdiction",
    "language", "topic", "source_family", "source_type", "content_hash",
}
INTEGER_FIELDS = {"chunk_index", "chunk_word_count", "chunk_char_count", "legal_weight"}
REQUIRED_FIELDS = TEXT_FIELDS | INTEGER_FIELDS | {"text", "url"}
SFS_VERSION_FIELDS = (
    "snapshot_current", "provision_version", "source_kind", "valid_from", "valid_until", "evidence_sha256",
)
SHA256 = re.compile(r"[a-f0-9]{64}")


def _nonempty_string(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _valid_https(value) -> bool:
    if not isinstance(value, str) or "\\" in value or any(c.isspace() or ord(c) < 32 for c in value):
        return False
    try:
        url = urlsplit(value)
        return url.scheme == "https" and bool(url.hostname) and url.username is None and url.port != 0
    except ValueError:
        return False


def _valid_source(row: dict) -> bool:
    if not _valid_https(row.get("url")):
        return False
    if row.get("source_type") != "consolidated_sfs":
        return True
    if not all(_nonempty_string(row.get(key)) for key in ("sfs_number", "provision")):
        return False
    try:
        snapshot = row.get("snapshot_date")
        if date.fromisoformat(snapshot).isoformat() != snapshot:
            return False
        if not any(field in row for field in SFS_VERSION_FIELDS):
            return True
        start, end, current = row.get("valid_from"), row.get("valid_until"), row.get("snapshot_current")
        if type(current) is not bool or row.get("source_kind") not in {"provision", "transition", "annex"}:
            return False
        if not all(SHA256.fullmatch(row.get(field) or "") for field in ("provision_version", "evidence_sha256")):
            return False
        for bound in (start, end):
            if bound is not None and date.fromisoformat(bound).isoformat() != bound:
                return False
        if start and end and start >= end:
            return False
        if current:
            return (start is None or start <= snapshot) and (end is None or snapshot < end)
        return row["source_kind"] == "provision" and bool(start and end and end <= snapshot)
    except (TypeError, ValueError):
        return False


def read_and_validate_chunks(input_path: Path) -> tuple[list[dict], bool, dict]:
    rows = []
    issues = Counter()
    ids = Counter()
    with input_path.open(encoding="utf-8") as source:
        for line in source:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                issues["json_errors"] += 1
                continue
            if not isinstance(row, dict):
                issues["json_errors"] += 1
                continue

            rows.append(row)
            if REQUIRED_FIELDS - row.keys():
                issues["missing_required_field_rows"] += 1
            if any(type(row.get(key)) is not int for key in INTEGER_FIELDS) or any(
                not _nonempty_string(row.get(key)) for key in TEXT_FIELDS
            ):
                issues["bad_type_rows"] += 1
            if any(type(row.get(key)) is int and row[key] < 0 for key in INTEGER_FIELDS):
                issues["negative_index_rows"] += 1
            if not _valid_source(row):
                issues["invalid_source_rows"] += 1
            if isinstance(row.get("chunk_id"), str):
                ids[row["chunk_id"]] += 1

            text = row.get("text")
            if not _nonempty_string(text):
                issues["empty_or_invalid_text_rows"] += 1
            elif len(text.split()) != row.get("chunk_word_count") or len(text) != row.get("chunk_char_count"):
                issues["word_or_char_count_mismatch_rows"] += 1

    issues["duplicate_chunk_ids"] = sum(count > 1 for count in ids.values())
    report = {"file": str(input_path), "total_rows": len(rows)}
    for key in (
        "json_errors", "missing_required_field_rows", "duplicate_chunk_ids",
        "empty_or_invalid_text_rows", "bad_type_rows", "negative_index_rows",
        "invalid_source_rows", "word_or_char_count_mismatch_rows",
    ):
        report[key] = issues[key]
    return rows, bool(rows) and not any(issues.values()), report


def validate_chunks(input_path: Path) -> tuple[bool, dict]:
    _, clean, report = read_and_validate_chunks(input_path)
    return clean, report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    args = parser.parse_args()
    try:
        clean, report = validate_chunks(args.input)
    except (OSError, UnicodeError) as exc:
        parser.error(str(exc))
    print("VALIDATION REPORT")
    for key, value in report.items():
        print(f"{key}: {value}")
    print(f"status: {'PASS' if clean else 'FAIL'}")
    return 0 if clean else 2


if __name__ == "__main__":
    raise SystemExit(main())
