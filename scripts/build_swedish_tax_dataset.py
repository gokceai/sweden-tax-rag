"""Build an indexable snapshot of Swedish tax statutes from Riksdagen's SFS feed."""

import argparse
from collections import Counter
from datetime import date, datetime
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
import unicodedata
from urllib.parse import quote
from urllib.request import urlopen
from zoneinfo import ZoneInfo

from transformers import AutoTokenizer


SOURCE_URL = "https://data.riksdagen.se/dokument/sfs-{number}.html"
EMBEDDING_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
STATUTES = {
    "1999-1229": "income_tax",
    "2011-1244": "tax_procedure",
    "2011-1261": "tax_procedure",
    "2023-200": "vat",
    "2000-980": "social_contributions",
    "1991-586": "nonresident_income_tax",
    "1991-591": "nonresident_artists_tax",
    "1970-624": "dividend_withholding_tax",
    "1984-1052": "property_tax",
    "2007-1398": "municipal_property_charge",
    "1994-1776": "energy_tax",
    "2022-155": "tobacco_tax",
    "2022-156": "alcohol_tax",
    "2009-194": "household_services_tax_reduction",
    "2023-875": "corporate_top_up_tax",
}

PROVISION = re.compile(r'<a\s+class="paragraf"\s+name="([^"]+)"[^>]*>(.*?)</a>', re.S)
HEADING = re.compile(r"<h([234])\b[^>]*>(.*?)</h\1>", re.S | re.I)
CHAPTER = re.compile(r"^(\d+\s*[a-z]?\s+kap\.)", re.I)
EFFECTIVE_DATE = re.compile(
    r"/(Träder i kraft I|Upphör att gälla U|Ny beteckning [^/]+ U):(\d{4}-\d{2}-\d{2})/", re.I,
)
UNANCHORED_RENUMBERING = re.compile(r"(?m)^[ \t]*(\d+(?:[ \t]*[a-z])?[ \t]*§)(?=[ \t]+/Ny beteckning )")
HEADING_DATE = re.compile(r"/Rubriken [^/]+/", re.I)
INACTIVE_SECTION = re.compile(r"^har (?:upphävts|betecknats)(?:\s|[.!])", re.I)
AMENDMENT_NOTE = re.compile(r"\s+(?:Lag|Förordning) \((\d{4}:\d+)\)\.?$")
SUPPLEMENT = re.compile(r'<h[234]\b[^>]*>(?:<a[^>]*>)?(Övergångsbestämmelser|Bilaga\s+[^<]+).*?</h[234]>', re.I)
TRANSITION_VERSION = re.compile(r"(?m)^(\d{4}:\d+)\s*\n")
ARCHIVED_VAT = Path(__file__).resolve().parents[1] / "example-dataset/sfs-vat-original.json"
VAT_CUTOVER = date(2026, 4, 1)
# The consolidated feed prints both versions without the usual I/U markers.
# Their cutover is stated in the transitional provisions for SFS 2024:1132.
ISK_DEDUCTION_CUTOVER = date(2026, 1, 1)
ISK_EVIDENCE = {
    "2024:1131": {
        "url": "https://svenskforfattningssamling.se/sites/default/files/sfs/2024-11/SFS2024-1131.pdf#page=4",
        "sha256": "393c2d7325739e24c3ee49b6640e963cac82a2253c196386efda0763f41cde1c",
    },
    "2024:1132": {
        "url": "https://svenskforfattningssamling.se/sites/default/files/sfs/2024-11/SFS2024-1132.pdf#page=1",
        "sha256": "0e03de6b6e38fd81b1ed0e40d90f117d69401ed306077b0481cb825f13479600",
    },
}


class PlainText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in {"br", "p", "pre", "li", "blockquote", "tr"}:
            self.parts.append("\n")
        elif tag in {"td", "th"}:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in {"pre", "blockquote", "tr"}:
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(re.sub(r"\s+", " ", data))


def plain_text(markup):
    parser = PlainText()
    parser.feed(markup)
    parser.close()
    lines = (" ".join(line.split()) for line in "".join(parser.parts).splitlines())
    return unicodedata.normalize("NFC", "\n".join(line for line in lines if line))


def section_body(markup):
    # A subheading followed by substantive text can belong to the same section.
    # Strip only headings and empty anchors at the end before the next section.
    headings = list(HEADING.finditer(markup))
    if headings and not HEADING_DATE.sub("", plain_text(markup[headings[-1].end():])).strip():
        for heading in reversed(headings):
            if HEADING_DATE.sub("", plain_text(markup[heading.end():])).strip():
                break
            markup = markup[:heading.start()]
    return HEADING_DATE.sub("", plain_text(markup)).strip()


def restore_unanchored_provisions(markup):
    """Some renumbered provisions start with a plain-text section label."""
    inserts = []
    synthetic_anchors = set()
    for label in UNANCHORED_RENUMBERING.finditer(markup):
        previous = list(PROVISION.finditer(markup, 0, label.start()))
        chapter = re.match(r"K\d+[a-z]?(?=P)", previous[-1][1], re.I) if previous else None
        if chapter is None:
            raise ValueError(f"Cannot associate an unanchored section with its chapter: {label[1]}")
        number = "".join(label[1].split())[:-1]
        anchor = f"{chapter[0]}P{number}"
        synthetic_anchors.add(anchor)
        inserts.append((label.start(), label.end(), f'<a class="paragraf" name="{anchor}"><b>{label[1]}</b></a>'))
    for start, end, replacement in reversed(inserts):
        markup = markup[:start] + replacement + markup[end:]
    return markup, synthetic_anchors


def split_for_embedding(prefix, body, tokenizer):
    budget = 120 - len(tokenizer.encode(prefix, add_special_tokens=False))
    if budget < 32:
        raise ValueError(f"Section heading leaves too little room for the provision: {prefix}")
    offsets = tokenizer(body, add_special_tokens=False, return_offsets_mapping=True, verbose=False)["offset_mapping"]
    start = 0
    while start < len(offsets):
        end = min(start + budget, len(offsets))
        if end < len(offsets):
            if len(offsets) - end < 20:
                end = start + (len(offsets) - start) // 2
            for boundary in range(end, max(start + budget // 2, start + 1), -1):
                left, right = offsets[boundary - 1][1], offsets[boundary][0]
                if "\n" in body[left:right] or body[left - 1:left] in {".", ";", ":"}:
                    end = boundary
                    break
            while end > start + 1 and offsets[end - 1][1] == offsets[end][0]:
                end -= 1
        piece = body[offsets[start][0]:offsets[end - 1][1]].strip()
        if piece:
            yield f"{prefix}\n{piece}"
        start = end


def build_statute(number, topic, html, snapshot, tokenizer, *, include_history=False):
    header, divider, main = html.partition("<hr")
    title_match = re.search(r"<h2\b[^>]*>(.*?)</h2>", header, re.S | re.I)
    header_text = plain_text(re.sub(r"<style>.*?</style>", "", header, flags=re.S))
    if not divider or not title_match or f"SFS nr: {number.replace('-', ':')}" not in header_text:
        raise ValueError(f"The source did not contain the expected SFS {number} header")
    issue_date = re.search(r"Utfärdad\s*:\s*(\d{4}-\d{2}-\d{2})", header_text)
    if issue_date and snapshot < date.fromisoformat(issue_date[1]):
        raise ValueError(f"Snapshot {snapshot} predates the issuance of SFS {number} on {issue_date[1]}")
    title = plain_text(title_match[1])
    amended = re.search(r"t\.o\.m\.\s+SFS\s+(\d{4}:\d+)", header)
    version = amended[1] if amended else number.replace("-", ":")
    main = re.sub(r'<div class="sfstoc">.*?</div>', "", main, flags=re.S)
    sections = list(SUPPLEMENT.finditer(main))
    supplements = main
    if sections:
        main = main[:sections[0].start()]
    main, synthetic_anchors = restore_unanchored_provisions(main)

    provisions = list(PROVISION.finditer(main))
    if not provisions:
        raise ValueError(f"No section anchors were found for SFS {number}")

    source_hash = hashlib.sha256(html.encode("utf-8")).hexdigest()
    anchors = Counter(provision[1] for provision in provisions)
    doc_id = f"sfs-{number}"
    chapter = ""
    chapter_title = ""
    heading = ""
    rows = []
    seen = set()
    source_url = SOURCE_URL.format(number=number)

    def emit(anchor, label, section, body, *, dates=None, current=True, amendment=None,
             url=source_url, kind="provision", archived=None):
        dates = dates or {}
        prefix = f"{title}\n{label}" + (f" · {section}" if section and section != label else "")
        start, end = dates.get("I"), dates.get("U")
        suffix = "" if current else f"-from-{start}"
        for part, text in enumerate(split_for_embedding(prefix, body, tokenizer), start=1):
            rows.append({
                "chunk_id": f"{doc_id}-{anchor.lower()}{suffix}-{part:02d}",
                "doc_id": doc_id, "chunk_index": len(rows), "title": title, "url": url,
                "source": "Sveriges riksdag" if not archived else "Svensk författningssamling",
                "authority": "sveriges_riksdag", "jurisdiction": "SE", "language": "sv", "topic": topic,
                "source_family": "legislation", "source_type": "consolidated_sfs",
                "legal_weight": 100 if number != "2011-1261" else 90,
                "sfs_number": number.replace("-", ":"), "amended_through": version,
                "provision_amendment": amendment, "snapshot_date": snapshot.isoformat(),
                "provision": label, "section_heading": section, "content_hash": source_hash,
                "provision_version": hashlib.sha256(f"{anchor}\n{start}\n{end}\n{body}".encode()).hexdigest(),
                "source_kind": kind, "snapshot_current": current,
                "valid_from": start.isoformat() if start else None,
                "valid_until": end.isoformat() if end else None,
                "evidence_sha256": archived["sha256"] if archived else source_hash,
                "chunk_word_count": len(text.split()), "chunk_char_count": len(text), "text": text,
            })

    for index, provision in enumerate(provisions):
        previous_end = provisions[index - 1].end() if index else 0
        previous = main[previous_end:provision.start()]
        for match in HEADING.finditer(previous):
            heading_text = plain_text(match[2])
            chapter_match = CHAPTER.match(heading_text)
            if chapter_match:
                chapter = chapter_match[1]
                chapter_title = heading_text[chapter_match.end():].strip()
                heading = ""
            elif match[1] == "4":
                heading = heading_text

        next_start = provisions[index + 1].start() if index + 1 < len(provisions) else len(main)
        body = section_body(main[provision.end():next_start])
        dates = {kind[-1].upper(): date.fromisoformat(value) for kind, value in EFFECTIVE_DATE.findall(body)}
        anchor = provision[1]
        if number == "1999-1229" and anchor == "K42P48":
            if "Lag (2024:1131)" in body:
                dates["I"] = date(2025, 1, 1)
                dates["U"] = ISK_DEDUCTION_CUTOVER
            elif "Lag (2024:1132)" in body:
                dates["I"] = ISK_DEDUCTION_CUTOVER
        if number == "2023-200" and anchor in {"K9P2", "K9P19"} and "Lag (2026:118)" in body:
            dates.setdefault("I", VAT_CUTOVER)
        start, end = dates.get("I"), dates.get("U")
        current = (not start or start <= snapshot) and (not end or snapshot < end)
        if not current and not (include_history and start and end and start <= snapshot and end <= snapshot):
            continue
        body = EFFECTIVE_DATE.sub("", body).strip()
        if not body or INACTIVE_SECTION.match(body):
            continue

        amendment = AMENDMENT_NOTE.search(body)
        if amendment:
            body = body[:amendment.start()].rstrip()
        if not body:
            continue

        if current and anchor in seen:
            raise ValueError(f"Multiple effective versions for {doc_id} #{anchor} at {snapshot}")
        if current:
            seen.add(anchor)
        label = " ".join(part for part in (chapter, plain_text(provision[2])) if part)
        section = heading or chapter_title
        url = source_url
        if anchors[anchor] == 1 and anchor not in synthetic_anchors:
            url += f"#{quote(anchor)}"
        elif chapter_anchor := re.match(r"K\d+[a-z]?(?=P)", anchor, re.I):
            url += f"#{chapter_anchor[0]}"
        evidence = None
        if number == "1999-1229" and anchor == "K42P48" and amendment:
            evidence = ISK_EVIDENCE.get(amendment[1])
        if evidence:
            url = evidence["url"]
        emit(anchor, label, section, body, dates=dates, current=current,
             amendment=amendment[1] if amendment else None, url=url, archived=evidence)
    if not rows:
        raise ValueError(f"No effective provisions were found for SFS {number} at {snapshot}")

    if include_history:
        for index, match in enumerate(sections):
            limit = sections[index + 1].start() if index + 1 < len(sections) else len(supplements)
            body = plain_text(supplements[match.end():limit])
            label = " ".join(match[1].split())
            if label.lower().startswith("bilaga"):
                if body and not body.lower().startswith("/bilagan är inte med"):
                    anchor = "bilaga-" + re.sub(r"[^a-z0-9]+", "-", label[6:].lower()).strip("-")
                    emit(anchor, label, label, body, kind="annex")
                continue
            amendments = list(TRANSITION_VERSION.finditer(body))
            for position, identifier in enumerate(amendments):
                end = amendments[position + 1].start() if position + 1 < len(amendments) else len(body)
                provision = f"Övergångsbestämmelser {identifier[1]}"
                emit(f"transition-{identifier[1].replace(':', '-')}", provision, "Övergångsbestämmelser",
                     body[identifier.end():end].strip(), amendment=identifier[1], url=source_url + "#overgang", kind="transition")
        if number == "2023-200" and snapshot >= VAT_CUTOVER:
            original = json.loads(ARCHIVED_VAT.read_text(encoding="utf-8"))
            for entry in original["provisions"]:
                emit(entry["anchor"], entry["label"], entry["heading"], entry["text"], current=False,
                     dates={"I": date(2023, 7, 1), "U": VAT_CUTOVER}, url=original["url"], archived=original)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--as-of", required=True, type=date.fromisoformat)
    parser.add_argument("--output", type=Path, default=Path("example-dataset/swedish-tax-law.jsonl"))
    parser.add_argument("--source-dir", type=Path, help="Use official HTML archived for the requested snapshot date")
    parser.add_argument("--tokenizer", default=EMBEDDING_MODEL)
    args = parser.parse_args()
    if not args.source_dir and args.as_of != datetime.now(ZoneInfo("Europe/Stockholm")).date():
        parser.error("A different snapshot date requires official HTML archived for that date via --source-dir")

    tokenizer = AutoTokenizer.from_pretrained(args.tokenizer)
    rows = []
    for number, topic in STATUTES.items():
        if args.source_dir:
            html = (args.source_dir / f"sfs-{number}.html").read_bytes().decode("utf-8-sig")
        else:
            with urlopen(SOURCE_URL.format(number=number), timeout=45) as response:
                html = response.read().decode("utf-8-sig")
        rows.extend(build_statute(number, topic, html, args.as_of, tokenizer, include_history=True))

    counts = Counter(row["chunk_id"] for row in rows)
    if any(count != 1 for count in counts.values()):
        raise ValueError("Duplicate chunk IDs in the generated corpus")
    token_counts = tokenizer([row["text"] for row in rows], verbose=False, return_length=True)["length"]
    if max(token_counts) > 128:
        raise ValueError(f"At least one chunk exceeds the embedding limit: {max(token_counts)} tokens")

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=args.output.parent, delete=False) as output:
        staged = Path(output.name)
        try:
            for row in rows:
                output.write(json.dumps(row, ensure_ascii=False) + "\n")
            output.close()
            staged.chmod(0o644)
            staged.replace(args.output)
        finally:
            staged.unlink(missing_ok=True)
    for number, count in Counter(row["sfs_number"] for row in rows).items():
        print(f"SFS {number}: {count} chunks")
    print(f"Wrote {len(rows)} chunks from {len(STATUTES)} official texts to {args.output}")


if __name__ == "__main__":
    main()
