from base64 import b64decode
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from src.core.exceptions import UncoveredSfsDate
from src.frontend.app import research
from src.frontend.workspace import COPY, initial_workspace, settings


class WorkspaceTest(unittest.TestCase):
    def test_institution_emblems_are_local_and_opt_in(self):
        with TemporaryDirectory() as directory, patch.object(settings, "LEGAL_EMBLEMS_DIR", directory):
            fallback = initial_workspace()
            self.assertIn('class="symbol-ministry"', fallback)
            self.assertNotIn("data:image/", fallback)
            png = b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jf8sAAAAASUVORK5CYII="
            )
            (Path(directory) / "se-justice.png").write_bytes(png)
            configured = initial_workspace()
        self.assertIn("data:image/png;base64,", configured)
        self.assertNotIn('class="symbol-ministry"', configured)
        self.assertIn('class="symbol-court"', configured)

    def test_all_languages_cover_navigation_voice_examples_and_policies(self):
        english = COPY["en"]
        for locale, copy in COPY.items():
            with self.subTest(locale=locale):
                self.assertEqual(english.keys(), copy.keys())
                self.assertEqual(english["examples"].keys(), copy["examples"].keys())
                self.assertEqual(english["policies"].keys(), copy["policies"].keys())
                self.assertTrue(all(copy["policies"].values()))

    def test_each_language_returns_one_body_with_the_same_official_source(self):
        row = {
            "sfs_number": "2023:200", "provision": "9 kap. 2 §", "language": "sv",
            "jurisdiction": "SE",
            "title": "Mervärdesskattelag", "url": "https://data.riksdagen.se/dokument/sfs-2023-200.html#K9",
            "decrypted_text": "Mervärdesskattelag\n9 kap. 2 §\nSkatt tas ut.",
        }
        engine = Mock()
        engine.retrieve_provisions.return_value = [[row]]
        english = Mock()
        english.translate.return_value = "Tax is levied."
        turkish = Mock()
        turkish.translate.return_value = "Vergi alınır."
        with (
            patch("src.core.dependencies.get_rag_engine", return_value=engine),
            patch("src.core.dependencies.get_swedish_translator", return_value=english),
            patch("src.core.dependencies.get_turkish_translator", return_value=turkish),
        ):
            self.assertEqual(research("Question", "tr", "DE"), {"status": "scope"})
            engine.retrieve_provisions.assert_not_called()
            for language, body, label in (
                ("sv", "Skatt tas ut.", "9 kap. 2 §"),
                ("en", "Tax is levied.", "Chapter 9 · Section 2"),
                ("tr", "Vergi alınır.", "Bölüm 9 · Madde 2"),
            ):
                result = research("Question", language)
                self.assertEqual(result["status"], "answered")
                item, = result["results"]
                self.assertEqual(item["text"], body)
                self.assertEqual(item["provision"], label)
                self.assertEqual(item["url"], row["url"])
                self.assertEqual(item["translated"], language != "sv")

            turkish.translate.return_value = None
            fallback, = research("Question", "tr")["results"]
            self.assertIsNone(fallback["text"])
            self.assertEqual(fallback["url"], row["url"])

            engine.retrieve_provisions.return_value = [[{**row, "jurisdiction": "DE"}]]
            self.assertEqual(research("Question", "tr"), {"status": "empty"})

            engine.retrieve_provisions.side_effect = UncoveredSfsDate("2026-11-24")
            self.assertEqual(research("Question", "tr"), {"status": "date"})


if __name__ == "__main__":
    unittest.main()
