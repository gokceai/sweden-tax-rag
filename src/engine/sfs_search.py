"""Retrieve verified SFS versions with exact references, BM25, and dense search."""

from calendar import monthrange
from datetime import date
import json
from pathlib import Path
import re
import sqlite3
from threading import Lock

from src.core.exceptions import SfsReferenceLimit, SfsReferenceNotFound, UncoveredSfsDate


SFS_NUMBER = re.compile(r"\b(?:19|20)\d{2}:\d+\b")
REFERENCE_NUMBER = r"\d+(?:\s*[a-z](?!\w))?"
PROVISIONS = (
    re.compile(
        rf"(?:(?P<chapter>{REFERENCE_NUMBER})\s+kap\.?\s*)?(?P<section>{REFERENCE_NUMBER})\s*§(?!§)"
        rf"(?:\s+i\s+(?P<after_chapter>{REFERENCE_NUMBER})\s+kap\.?)?", re.I,
    ),
    re.compile(rf"\bchapter\s+(?P<chapter>{REFERENCE_NUMBER})\s*,?\s+section\s+(?P<section>{REFERENCE_NUMBER})", re.I),
    re.compile(rf"\bsection\s+(?P<section>{REFERENCE_NUMBER})(?:\s+(?:of|in)\s+chapter\s+(?P<chapter>{REFERENCE_NUMBER}))?", re.I),
)
WORD = re.compile(r"[^\W\d_]+", re.UNICODE)
STOPWORDS = set("a and are for how in is of on the to what which who do does i en ett den det de för av är och om på som till vad vem vilka vilken hur sverige sweden".split())
VAT = re.compile(r"\b(?:vat|moms\w*|mervärdesskatt\w*|kdv)\b", re.I)
FOOD = re.compile(r"\b(?:food\w*|livsmedel\w*|gıda\w*)\b", re.I)
ISK = re.compile(r"\b(?:isk|investeringssparkonto\w*|investment savings account\w*)\b", re.I)
DEDUCTION = re.compile(r"\b(?:avdrag\w*|deduction\w*|allowance\w*|indirim\w*|muaf\w*|limit\w*)\b", re.I)
STANDARD_RATE = re.compile(r"\b(?:standard\s+\w*\s*rate|standard\s+rate|normalskattesats\w*|allmän\w*\s+momssats\w*|standart\s+kdv)\b", re.I)
GENERAL_VAT = re.compile(
    r"(?:vilken är den allmänna momssatsen(?: i sverige)?|"
    r"what is the standard vat rate(?: in sweden)?|"
    r"(?:isveç|i̇sveç|İsveç)[’']?te standart kdv oranı nedir|"
    r"(?:the )?standard vat rate|(?:den )?allmänna momssatsen|normalskattesatsen)\??",
    re.I,
)
VAT_RATE = re.compile(r"\b(?:rates?|momssats\w*|skattesats\w*|oran\w*)\b", re.I)
VAT_SCOPE_HEADINGS = (
    (FOOD, ("livsmedel",)),
    (re.compile(r"\b(?:restaurant\w*|restaurang\w*|catering\w*|restoran\w*)\b", re.I), ("restaurang", "catering")),
    (re.compile(r"\b(?:export\w*|utförsel\w*|ihracat\w*)\b", re.I), ("export", "utförsel")),
)
MONTHS = {
    name: number
    for number, names in enumerate((
        "january januari ocak", "february februari şubat", "march mars mart", "april nisan", "may maj mayıs",
        "june juni haziran", "july juli temmuz", "august augusti ağustos", "september eylül",
        "october oktober ekim", "november kasım", "december aralık",
    ), 1)
    for name in names.split()
}
MONTHS.update({name.replace("ı", "i"): number for name, number in MONTHS.items() if "ı" in name})
MONTH = "|".join(sorted(MONTHS))
REQUESTED_DATE = re.compile(
    r"\b(?:18|19|20|21)\d{2}-\d{1,2}-\d{1,2}\b|"
    r"\b(?P<iso_year>(?:18|19|20|21)\d{2})-(?P<iso_month>\d{2})(?![\d-])|"
    rf"\b(?P<day>\d{{1,2}})\s+(?P<month>{MONTH})\s+(?P<named_year>\d{{4}})\b|"
    rf"\b(?P<month_first>{MONTH})\s+(?P<day_second>\d{{1,2}}),?\s+(?P<year_last>\d{{4}})\b|"
    rf"\b(?P<whole_month>{MONTH})\s+(?P<month_year>\d{{4}})\b|"
    r"\b(?:as of|in|on|during|for|under|i|år|den|per)\s+(?P<year_before>(?:18|19|20|21)\d{2})(?![\d:/-]|\.\d)|"
    r"\b(?P<year_after>(?:18|19|20|21)\d{2})(?=\s+(?:yıl\w*|tax year|beskattningsår)\b|['’](?:de|te|da|ta)\b)|"
    r"(?<![\w:/-])(?P<ending_year>(?:18|19|20|21)\d{2})(?=\s*[?!.]*\s*$)|"
    r"\b(?:last year|next year|this year|förra året|nästa år|geçen yıl|gelecek yıl|bu yıl)\b", re.I,
)
AMBIGUOUS_DATE = re.compile(
    r"\b\d{1,4}[./]\d{1,2}[./]\d{1,4}\b|"
    rf"\b(?:before|after|since|före|efter|sedan)\s+(?:(?:18|19|20|21)\d{{2}}(?![\d:])|"
    rf"(?:\d{{1,2}}\s+)?(?:{MONTH})\s+\d)", re.I,
)


TRANSITION = re.compile(r"\b(?:övergångsbestämmelse\w*|transitional provision\w*|geçiş hükm\w*)", re.I)
ANNEX_WORD = re.compile(r"\b(?:bilaga\w*|annex\w*|appendix)\b", re.I)
ANNEX = re.compile(r"\b(?:bilaga|annex|appendix)\s+(\d+(?:[a-z]\b|\s+[a-hj-z]\b)?(?:\s*\.\s*\d+)?)", re.I)
DATE_ERROR_DETAIL = "Use an exact section or a covered topic and an ISO date such as 2026-04-01."


def provision_body(text: str) -> str:
    return text.split("\n", 2)[-1].strip()


def historical_references(query):
    if VAT.search(query):
        if FOOD.search(query):
            yield "2023:200", ("9 kap. 3 §", "9 kap. 19 §")
        elif STANDARD_RATE.search(query):
            yield "2023:200", ("9 kap. 2 §",)
    if ISK.search(query) and DEDUCTION.search(query):
        yield "1999:1229", ("42 kap. 48 §",)


class SfsSearch:
    def __init__(self, vector_db, corpus_path=None, max_distance=0.5):
        self.vector_db = vector_db
        self.max_distance = max_distance
        catalog = vector_db.collection.get(include=["metadatas"])
        self.metadata_by_id = {
            chunk_id: meta
            for chunk_id, meta in zip(catalog["ids"], catalog["metadatas"], strict=True)
            if meta and meta.get("sfs_number") and meta.get("provision")
        }
        self.versioned = bool(self.metadata_by_id) and all(
            "snapshot_current" in meta for meta in self.metadata_by_id.values()
        )
        snapshots = {meta.get("snapshot_date") for meta in self.metadata_by_id.values()}
        self.snapshot = next(iter(snapshots)) if len(snapshots) == 1 else None
        self.references = {}
        self.groups = {}
        self.group_by_id = {}
        self.standard_vat = []
        self.supplements = {}
        for chunk_id, meta in self.metadata_by_id.items():
            key = (meta["sfs_number"], meta["provision"], meta.get("provision_version"))
            self.groups.setdefault(key, []).append(chunk_id)
            self.group_by_id[chunk_id] = key
        for key, ids in self.groups.items():
            ids.sort(key=lambda cid: self.metadata_by_id[cid]["chunk_index"])
            representative = ids[0]
            meta = self.metadata_by_id[representative]
            number, provision, _ = key
            kind = meta.get("source_kind", "provision")
            if kind == "provision":
                reference = (number, self._provision_key(provision))
                self.references.setdefault(reference, []).append(representative)
            else:
                label = meta.get("provision_amendment") if kind == "transition" else self._annex_id(provision)
                self.supplements.setdefault((kind, label), []).append(representative)
            if meta.get("topic") == "vat" and meta.get("section_heading", "").lower().startswith("normalskattesats"):
                self.standard_vat.append(representative)

        bodies = {}
        if corpus_path:
            with Path(corpus_path).open(encoding="utf-8") as corpus:
                for line in corpus:
                    if line.strip():
                        row = json.loads(line)
                        if row.get("source_type") == "consolidated_sfs":
                            bodies[row["chunk_id"]] = provision_body(row["text"])
        self.headings = sqlite3.connect(":memory:", check_same_thread=False)
        self._lock = Lock()
        self.headings.execute("CREATE TABLE catalog (rep TEXT UNIQUE, statute TEXT, topic TEXT, kind TEXT, is_current INTEGER)")
        self.headings.execute("CREATE VIRTUAL TABLE sections USING fts5(title, heading, body)")
        entries = []
        indexed_text = []
        for rowid, ids in enumerate(self.groups.values(), 1):
            rep = ids[0]
            meta = self.metadata_by_id[rep]
            entries.append((
                rowid, rep, meta["sfs_number"], meta.get("topic", ""), meta.get("source_kind", "provision"),
                meta.get("snapshot_current", True),
            ))
            indexed_text.append((
                rowid, meta.get("title", ""), meta.get("section_heading", ""),
                " ".join(bodies.get(cid, "") for cid in ids),
            ))
        with self.headings:
            self.headings.executemany(
                "INSERT INTO catalog(rowid, rep, statute, topic, kind, is_current) VALUES (?, ?, ?, ?, ?, ?)",
                entries,
            )
            self.headings.executemany("INSERT INTO sections(rowid, title, heading, body) VALUES (?, ?, ?, ?)", indexed_text)

    def provision_ids(self, item):
        return tuple(self.groups[self.group_by_id[item["chunk_id"]]])

    @staticmethod
    def _provision_matches(text):
        matches = sorted(
            (match for pattern in PROVISIONS for match in pattern.finditer(text)),
            key=lambda match: (match.start(), -match.end()),
        )
        end = 0
        for match in matches:
            if match.start() < end:
                continue
            end = match.end()
            groups = match.groupdict()
            chapter = groups.get("chapter") or groups.get("after_chapter") or ""
            yield match, ("".join(chapter.lower().split()), "".join(groups["section"].lower().split()))

    @classmethod
    def _provision_key(cls, reference):
        return next((key for _, key in cls._provision_matches(reference)), None)

    @staticmethod
    def _annex_id(label):
        match = ANNEX.search(label)
        return "".join(match[1].lower().split()) if match else None

    def _date_window(self, question):
        if AMBIGUOUS_DATE.search(question):
            raise UncoveredSfsDate(self.snapshot, DATE_ERROR_DETAIL)
        dates = list(REQUESTED_DATE.finditer(question))
        if not dates:
            return question, None
        try:
            windows = set()
            for match in dates:
                if year_text := match["year_before"] or match["year_after"] or match["ending_year"]:
                    year = int(year_text)
                    windows.add((date(year, 1, 1), date(year, 12, 31)))
                    continue
                if match["iso_month"]:
                    year, month_number = int(match["iso_year"]), int(match["iso_month"])
                    _, last_day = monthrange(year, month_number)
                    windows.add((date(year, month_number, 1), date(year, month_number, last_day)))
                    continue
                if month := match["month"] or match["month_first"] or match["whole_month"]:
                    month_number = MONTHS[month.casefold().replace("\u0307", "").replace("ı", "i")]
                    year = int(match["named_year"] or match["year_last"] or match["month_year"])
                    if match["whole_month"]:
                        _, last_day = monthrange(year, month_number)
                        windows.add((date(year, month_number, 1), date(year, month_number, last_day)))
                        continue
                    day = date(year, month_number, int(match["day"] or match["day_second"]))
                else:
                    day = date.fromisoformat(match[0])
                windows.add((day, day))
            start, end = windows.pop()
            if windows or not self.snapshot or end.isoformat() > self.snapshot:
                raise ValueError
        except ValueError as exc:
            raise UncoveredSfsDate(self.snapshot, DATE_ERROR_DETAIL) from exc
        query = " ".join(REQUESTED_DATE.sub(" ", question).split()).strip(" ?,")
        return query, (start.isoformat(), end.isoformat())

    def _available(self, cid, window):
        meta = self.metadata_by_id[cid]
        if window is None or window == (self.snapshot, self.snapshot):
            return meta.get("snapshot_current", True)
        start, end = window
        return (
            bool(meta.get("valid_from"))
            and meta["valid_from"] <= start
            and (not meta.get("valid_until") or end < meta["valid_until"])
        )

    def _exact_matches(self, question, numbers, window):
        provisions = list(self._provision_matches(question))
        if not numbers or not provisions:
            return []
        if len(numbers) == len(provisions):
            pairs = [(number, provision) for number, (_, provision) in zip(numbers, provisions, strict=True)]
        else:
            pairs = [
                (min(numbers, key=lambda number: max(number.start() - match.end(), match.start() - number.end(), 0)), provision)
                for match, provision in provisions
            ]
        keys = dict.fromkeys((number[0], provision) for number, provision in pairs)
        missing = []
        exact = []
        for number, (chapter, section) in keys:
            matches = self.references.get((number, (chapter, section)), ())
            selected = [cid for cid in matches if self._available(cid, window)]
            if len(selected) == 1:
                exact.extend(selected)
            elif window is not None:
                raise UncoveredSfsDate(self.snapshot, DATE_ERROR_DETAIL)
            else:
                label = f"{chapter} kap. " if chapter else ""
                missing.append(f"{number} · {label}{section} §")
        if missing:
            raise SfsReferenceNotFound(missing)
        return exact

    def _results(self, ids, *, exact=False, as_of=None):
        return [
            {"chunk_id": cid, "distance": 0.0, "metadata": self.metadata_by_id[cid],
             "exact_reference": exact, "as_of": as_of}
            for cid in ids
        ]

    def _lexical(self, match, clauses, parameters, limit):
        if not match:
            return []
        where = " AND ".join(["sections MATCH ?", *clauses])
        with self._lock:
            return [row[0] for row in self.headings.execute(
                f"SELECT catalog.rep FROM sections JOIN catalog ON sections.rowid = catalog.rowid WHERE {where} "
                "ORDER BY bm25(sections, 0.35, 3.0, 1.0), catalog.rep LIMIT ?",
                (match, *parameters, limit),
            )]

    def _rank(self, query, where, clauses, parameters, limit):
        words = list(dict.fromkeys(
            word for word in WORD.findall(query.lower()) if len(word) >= 3 and word not in STOPWORDS
        ))[:24]
        terms = words.copy()
        if VAT.search(query):
            terms.append("mervärdesskatt")
        lexical = self._lexical(" OR ".join(f'"{word}"*' for word in dict.fromkeys(terms)), clauses, parameters, limit)
        strong = set()
        if len(words) >= 2 or (words and len(words[0]) >= 8):
            strong_matches = self._lexical(" AND ".join(f'"{word}"*' for word in words), clauses, parameters, limit)
            lexical = list(dict.fromkeys(lexical + strong_matches))
            strong = set(strong_matches)

        embedding = self.vector_db.embed_query(query)
        dense = {}
        for item in self.vector_db.search_similar(query, n_results=limit * 3, query_embedding=embedding, where=where):
            chunk_id = item["chunk_id"]
            if chunk_id not in self.group_by_id or item["distance"] is None or item["distance"] > self.max_distance:
                continue
            rep = self.groups[self.group_by_id[chunk_id]][0]
            dense.setdefault(rep, item["distance"])

        ranks = {cid: 1 / (60 + i) for i, cid in enumerate(dense, 1)}
        for i, cid in enumerate(lexical, 1):
            if cid in dense or cid in strong:
                ranks[cid] = ranks.get(cid, 0) + 1 / (60 + i)
        order = sorted(ranks, key=lambda cid: (-ranks[cid], dense.get(cid, float("inf")), cid))
        result = self._results(order[:limit])
        for item in result:
            cid = item["chunk_id"]
            item["distance"] = dense.get(cid)
            item["lexical_match"] = cid in strong
        return result

    def search(self, query, n_results):
        query, window = self._date_window(query)
        numbers = list(SFS_NUMBER.finditer(query))
        exact = self._exact_matches(query, numbers, window)
        if len(exact) > n_results:
            raise SfsReferenceLimit(n_results)
        if exact:
            return self._results(exact, exact=True, as_of=window)

        historical = window is not None and window != (self.snapshot, self.snapshot)
        if historical:
            selected = []
            statutes = {match[0] for match in numbers}
            for statute, labels in historical_references(query):
                if not statutes or statute in statutes:
                    selected.extend(
                        cid for label in labels
                        for cid in self.references.get((statute, self._provision_key(label)), ())
                        if self._available(cid, window)
                    )
            if not selected:
                raise UncoveredSfsDate(self.snapshot, DATE_ERROR_DETAIL)
            return self._results(list(dict.fromkeys(selected))[:n_results], as_of=window)

        annex = self._annex_id(query)
        if annex:
            candidates = self.supplements.get(("annex", annex), ())
            numbers_set = {match[0] for match in numbers}
            eligible = [cid for cid in candidates if not numbers_set or self.metadata_by_id[cid]["sfs_number"] in numbers_set]
            return self._results(eligible[:n_results], exact=True, as_of=window)

        if TRANSITION.search(query) and numbers:
            candidates = [
                cid for number in numbers for cid in self.supplements.get(("transition", number[0]), ())
            ]
            if candidates:
                return self._results(list(dict.fromkeys(candidates))[:n_results], exact=True, as_of=window)

        if GENERAL_VAT.fullmatch(query):
            current = [cid for cid in self.standard_vat if self._available(cid, window)]
            if current:
                return self._results(current[:n_results], as_of=window)

        kind = "transition" if TRANSITION.search(query) else "annex" if ANNEX_WORD.search(query) else "provision"
        clauses = ["catalog.is_current = 1", "catalog.kind = ?"]
        parameters = [kind]
        filters = [{"snapshot_current": True}, {"source_kind": kind}] if self.versioned else []
        if numbers:
            statutes = list(dict.fromkeys(match[0] for match in numbers))
            clauses.append(f"catalog.statute IN ({','.join('?' for _ in statutes)})")
            parameters.extend(statutes)
            filters.append({"sfs_number": {"$in": statutes}})
        elif VAT.search(query) and VAT_RATE.search(query):
            clauses.append("catalog.topic = ?")
            parameters.append("vat")
            filters.append({"topic": "vat"})
            terms = [term for pattern, aliases in VAT_SCOPE_HEADINGS if pattern.search(query) for term in aliases]
            if terms:
                match = "heading : (" + " OR ".join(f'"{term}"*' for term in terms) + ")"
                hits = self._lexical(match, clauses, parameters, n_results)
                return self._results(hits, as_of=window)
        where = {"$and": filters} if len(filters) > 1 else (filters[0] if filters else None)
        candidates = self._rank(query, where, clauses, parameters, n_results)
        for item in candidates:
            item["as_of"] = window
        return candidates
