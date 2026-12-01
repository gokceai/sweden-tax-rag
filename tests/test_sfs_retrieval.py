from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from scripts import build_swedish_tax_dataset as builder
from src.core.exceptions import SfsReferenceNotFound, UncoveredSfsDate
from src.engine.rag_core import RAGEngine
from src.engine.sfs_search import SfsSearch
from src.engine.translation import SwedishTranslator


def chunk(number, provision, index, *, heading="", topic="vat"):
    return {
        "sfs_number": number, "provision": provision, "snapshot_date": "2026-11-24",
        "chunk_index": index, "section_heading": heading, "topic": topic,
    }


class SearchSafetyTest(unittest.TestCase):
    def setUp(self):
        self.catalog = {
            "rate": chunk("2023:200", "9 kap. 2 §", 0, heading="Normalskattesats"),
            "food-1": chunk("2023:200", "9 kap. 19 §", 1, heading="Livsmedel"),
            "food-2": chunk("2023:200", "9 kap. 19 §", 2, heading="Livsmedel"),
            "approval": chunk("2011:1244", "9 kap. 1 §", 0, heading="Beslut", topic="tax_procedure"),
        }
        self.vector = Mock()
        self.vector.collection.get.return_value = {
            "ids": list(self.catalog), "metadatas": list(self.catalog.values()),
        }
        self.search = SfsSearch(self.vector)
        self.addCleanup(self.search.headings.close)

    def test_scoped_standard_rate_uses_food_result(self):
        for question in (
            "What is the standard VAT rate for food in Sweden?",
            "Vilka momssatser gäller för livsmedel i Sverige?",
        ):
            matches = self.search.search(question, 8)
            self.assertEqual([self.search.provision_ids(item) for item in matches], [("food-1", "food-2")])
        self.assertEqual(self.search.search("What is the standard VAT rate in Sweden?", 8)[0]["chunk_id"], "rate")

    def test_swedish_reverse_and_english_exact_references(self):
        for question in (
            "2 § i 9 kap. mervärdesskattelagen (2023:200)",
            "Section 2 of Chapter 9 of the VAT Act (2023:200)",
            "Chapter 9, Section 2 of the VAT Act (2023:200)",
        ):
            self.assertEqual(self.search.search(question, 8)[0]["chunk_id"], "rate")
        self.vector.embed_query.assert_not_called()

    def test_multi_reference_and_chapter_scope(self):
        found = self.search.search("Jämför 2023:200 9 kap. 2 § och 2011:1244 9 kap. 1 §", 8)
        self.assertEqual([item["chunk_id"] for item in found], ["rate", "approval"])
        with self.assertRaises(SfsReferenceNotFound):
            self.search.search("Jämför 2023:200 9 kap. 2 § och 2011:1244 9 kap. 99 §", 8)

    def test_uncovered_dates_do_not_use_current_rate(self):
        for question in (
            "What was the standard VAT rate in 1993?",
            "What will be the standard VAT rate on 2028-01-01?",
        ):
            with self.assertRaises(UncoveredSfsDate):
                self.search.search(question, 8)
        self.vector.embed_query.assert_not_called()

    def test_rank_limit_applies_after_grouping_and_full_provision_is_returned(self):
        repo = Mock()
        repo.get_document_chunks.side_effect = lambda ids: [
            {**self.catalog[cid], "chunk_id": cid, "decrypted_text": cid} for cid in ids
        ]
        settings = SimpleNamespace(
            SFS_HYBRID_SEARCH=True, RETRIEVAL_FETCH_K=8, RETRIEVAL_TOP_K=1, RETRIEVAL_MAX_DISTANCE=0.5,
        )
        engine = RAGEngine(self.vector, repo, settings)
        self.addCleanup(engine.sfs_search.headings.close)
        result = engine.retrieve_provisions("Jämför 2023:200 9 kap. 19 § och 2011:1244 9 kap. 1 §")
        self.assertEqual([[part["chunk_id"] for part in group] for group in result], [["food-1", "food-2"], ["approval"]])

    def test_full_text_produces_a_body_only_candidate_with_one_embedding(self):
        with TemporaryDirectory() as directory:
            corpus = Path(directory) / "sfs.jsonl"
            rows = [
                {"chunk_id": "food-2", "source_type": "consolidated_sfs", "text": "VAT\n9 kap. 19 §\nDricksvattendirektivet"},
                {"chunk_id": "approval", "source_type": "private", "text": "Private\nHeading\nUnlistedtaxsecret"},
            ]
            corpus.write_text("\n".join(json.dumps(row) for row in rows))
            search = SfsSearch(self.vector, corpus)
        self.addCleanup(search.headings.close)
        self.vector.search_similar.return_value = []
        match, = search.search("dricksvattendirektivet", 8)
        self.assertEqual(search.provision_ids(match), ("food-1", "food-2"))
        self.assertIsNone(match["distance"])
        self.assertTrue(match["lexical_match"])
        self.vector.embed_query.assert_called_once_with("dricksvattendirektivet")
        self.vector.search_similar.assert_called_once()
        self.assertEqual(search.search("unlistedtaxsecret", 8), [])

    def test_historical_boundary_selects_one_version_and_covers_complete_years(self):
        for meta in self.catalog.values():
            meta.update(snapshot_current=True, source_kind="provision")
        for name in ("food-1", "food-2"):
            self.catalog[name].update(valid_from="2026-04-01", valid_until="2028-01-01", provision_version="new")
        self.catalog["rate"].update(valid_from="2023-07-01")
        self.catalog["old-food"] = {
            **chunk("2023:200", "9 kap. 3 §", 5, heading="Livsmedel"),
            "snapshot_current": False, "valid_from": "2023-07-01", "valid_until": "2026-04-01",
            "provision_version": "old", "source_kind": "provision",
        }
        self.vector.collection.get.return_value = {"ids": list(self.catalog), "metadatas": list(self.catalog.values())}
        search = SfsSearch(self.vector)
        self.addCleanup(search.headings.close)
        for query, expected in (
            ("2023:200 9 kap. 3 § as of 2026-03-31", "old-food"),
            ("What was VAT on food in 2025?", "old-food"),
            ("2025 yılında gıda KDV oranı nedir?", "old-food"),
            ("31 Mart 2026 tarihinde gıda KDV oranı nedir?", "old-food"),
            ("Vilken momssats gällde för livsmedel den 31 mars 2026?", "old-food"),
            ("What was VAT on food on March 31, 2026?", "old-food"),
            ("What was VAT on food in March 2026?", "old-food"),
            ("VAT on food 2026-03", "old-food"),
            ("Gıda KDV oranı 2025", "old-food"),
            ("How much was food KDV on 1 NİSAN 2026?", "food-1"),
            ("What was VAT on food on 2026-04-01?", "food-1"),
            ("What is the VAT rate for food?", "food-1"),
        ):
            with self.subTest(query=query):
                self.assertEqual(search.search(query, 8)[0]["chunk_id"], expected)
        matches = search.search("What was the standard VAT rate for food in March 2026?", 8)
        self.assertEqual([item["chunk_id"] for item in matches], ["old-food"])
        for query in (
            "VAT on food in 2026", "VAT on food on 31/03/2026", "VAT on food after 2026-03-31",
            "2023:200 9 kap. 3 § as of 2026-04-01", "VAT food in 2020", "F-tax on 2025-02-01",
            "What were food wages in March 2026?", "How do I open an ISK in March 2026?",
            "VAT for food before April 2026", "standard rate of income tax in 2025",
        ):
            with self.subTest(query=query), self.assertRaises(UncoveredSfsDate):
                search.search(query, 8)
        self.vector.embed_query.assert_not_called()


class SnapshotParsingTest(unittest.TestCase):
    def test_renumbered_plain_section_is_distinct_from_sports(self):
        html = """<h2>VAT law</h2><p>SFS nr: 2023:200</p><p>Utfärdad: 2023-04-27</p><hr>
        <h3 name="K9">9 kap. Skattesatser</h3>
        <h4>Idrott</h4><a class="paragraf" name="K9P18"><b>18 §</b></a>Idrottsregeln.
        <h4>Livsmedel</h4>
        19 § /Ny beteckning 9 kap. 3 § U:2028-01-01/
        Livsmedelsregeln.<p><a name="K9P18S6"></a></p>
        """
        with patch.object(builder, "split_for_embedding", side_effect=lambda prefix, body, _: [f"{prefix}\n{body}"]):
            with self.assertRaisesRegex(ValueError, "predates"):
                builder.build_statute("2023-200", "vat", html, date(1900, 1, 1), None)
            rows = builder.build_statute("2023-200", "vat", html, date(2026, 11, 24), None)
            future = builder.build_statute("2023-200", "vat", html, date(2028, 1, 1), None)
        self.assertEqual([row["provision"] for row in rows], ["9 kap. 18 §", "9 kap. 19 §"])
        self.assertNotIn("Livsmedelsregeln", rows[0]["text"])
        self.assertIn("Livsmedelsregeln", rows[1]["text"])
        self.assertTrue(rows[1]["url"].endswith("#K9"))
        self.assertEqual([row["provision"] for row in future], ["9 kap. 18 §"])

    def test_translation_keeps_numbered_items_in_separate_passages(self):
        translator = object.__new__(SwedishTranslator)
        text = "Undantag för\n1. vatten, och\n2. spritdrycker."
        with patch.object(translator, "_token_count", return_value=10):
            self.assertEqual(translator._passages(text), text.splitlines())

    def test_transition_parts_and_annexes_have_distinct_reference_keys(self):
        html = """<h2>Tax law</h2>SFS nr: 2023:300<hr>
        <a class="paragraf" name="P1"><b>1 §</b></a>Skatteplikt.
        <h3 name="overgang">Övergångsbestämmelser</h3>
        2023:300<br>Denna lag träder i kraft.<p>2024:400<br>Äldre regler gäller.<p>
        <h3>Bilaga 39 a</h3><p>Förteckning</p>
        <h3>Bilaga 67</h3><p>/Bilagan är inte med här./</p>"""
        with patch.object(builder, "split_for_embedding", side_effect=lambda prefix, body, _: [f"{prefix}\n{body}"]):
            rows = builder.build_statute("2023-300", "tax", html, date(2026, 11, 24), None, include_history=True)
        self.assertEqual([row["source_kind"] for row in rows], ["provision", "transition", "transition", "annex"])
        self.assertNotIn("Äldre regler", rows[1]["text"])
        self.assertEqual(rows[2]["provision_amendment"], "2024:400")
        self.assertTrue(rows[2]["url"].endswith("#overgang"))
        self.assertEqual(SfsSearch._annex_id("Bilaga 39 a i 1999:1229"), "39a")
        self.assertEqual(SfsSearch._annex_id("Bilaga 67 i 1999:1229"), "67")

    def test_translation_retries_shorter_passages_without_weakening_validation(self):
        translator = object.__new__(SwedishTranslator)
        text = "Skatten är 12 procent. Lag (2020:864)."
        with patch.object(translator, "_passages", return_value=[text]):
            with patch.object(translator, "_translate_passages", side_effect=[[None], ["Tax is 12 percent.", "Act (2020:864)."]]) as generate:
                self.assertEqual(translator._translate(text), "Tax is 12 percent.\n\nAct (2020:864).")
                generate.assert_called_with(["Skatten är 12 procent.", "Lag (2020:864)."])
            with patch.object(translator, "_translate_passages", side_effect=[[None], ["Tax is 12 percent.", None]]):
                self.assertIsNone(translator._translate(text))

    def test_cached_translation_can_finish_while_an_uncached_request_is_running(self):
        translator = object.__new__(SwedishTranslator)
        translator.cache = OrderedDict({"cached": "English text"})
        translator._cache_lock = Lock()
        started, release = Event(), Event()

        def translate(_):
            started.set()
            self.assertTrue(release.wait(timeout=5))
            return "New English text"

        with patch.object(translator, "_translate", side_effect=translate) as generate, ThreadPoolExecutor(3) as pool:
            first = pool.submit(translator.translate, "uncached")
            try:
                self.assertTrue(started.wait(timeout=2))
                duplicate = pool.submit(translator.translate, "uncached")
                cached = pool.submit(translator.translate, "cached")
                self.assertEqual(cached.result(timeout=2), "English text")
            finally:
                release.set()
            self.assertEqual(first.result(timeout=2), "New English text")
            self.assertEqual(duplicate.result(timeout=2), "New English text")
            generate.assert_called_once_with("uncached")


if __name__ == "__main__":
    unittest.main()
