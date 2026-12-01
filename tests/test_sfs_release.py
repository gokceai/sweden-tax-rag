import io
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from cryptography.fernet import Fernet

from src.pipelines.vector_ingest import sfs_release


class ReleaseTest(unittest.TestCase):
    def test_failed_validation_preserves_active_and_rollback_checks_both_stores(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            root = directory / "index"
            root.mkdir()
            model = directory / "model"
            for name in sfs_release.MODEL_FILES:
                artifact = model / name
                artifact.parent.mkdir(parents=True, exist_ok=True)
                artifact.write_text(name)
            with (sfs_release.ROOT / "example-dataset/swedish-tax-law.jsonl").open() as source:
                rows = [source.readline(), source.readline()]
            first, second = directory / "first.jsonl", directory / "second.jsonl"
            first.write_text(rows[0])
            second.write_text(rows[1])

            def stage_stores(command, *, env, check):
                choma = Path(env["CHROMA_PERSIST_DIR"])
                choma.mkdir()
                (choma / "chroma.sqlite3").touch()
                Path(env["SQLITE_DB_PATH"]).touch()

            key = Fernet.generate_key().decode()
            pointer = root / "active.json"
            with (
                patch.dict(os.environ, {"MASTER_ENCRYPTION_KEY": key, "SFS_EMBEDDING_PATH": str(model)}),
                patch.object(sfs_release.subprocess, "run", side_effect=stage_stores),
                patch.object(sfs_release, "_verify") as verify,
            ):
                first_id = sfs_release._publish(root, first, {})
                initial = {"active": first_id, "previous": None}
                self.assertEqual(json.loads(pointer.read_bytes()), initial)
                first_release = root / "releases" / first_id
                previous = sfs_release._read_json(first_release / "manifest.json")["identity"]
                self.assertEqual(sfs_release._compatible_vectors(root, first_id, previous), first_release / "chroma")
                self.assertIsNone(sfs_release._compatible_vectors(root, first_id, {**previous, "normalizer_sha256": "changed"}))

                verify.side_effect = ValueError("invalid staged vector store")
                with self.assertRaisesRegex(ValueError, "invalid staged vector store"):
                    sfs_release._publish(root, second, initial)
                self.assertEqual(json.loads(pointer.read_bytes()), initial)
                self.assertEqual([entry.name for entry in (root / "releases").iterdir()], [first_id])

                verify.side_effect = None
                second_id = sfs_release._publish(root, second, initial)
                published = {"active": second_id, "previous": first_id}
                self.assertEqual(json.loads(pointer.read_bytes()), published)
                self.assertEqual((first_release / "corpus.jsonl").read_text(), rows[0])

                with patch.object(sys, "argv", ["sfs-release", "--data-root", str(root), "--rollback"]):
                    verify.side_effect = ValueError("invalid previous SQLite store")
                    with redirect_stderr(io.StringIO()):
                        self.assertEqual(sfs_release.main(), 1)
                    self.assertEqual(json.loads(pointer.read_bytes()), published)

                    verify.side_effect = None
                    with redirect_stdout(io.StringIO()):
                        self.assertEqual(sfs_release.main(), 0)
                verify.assert_called_with(first_release)
                self.assertEqual(json.loads(pointer.read_bytes()), {"active": first_id, "previous": second_id})

                with patch.dict(os.environ, {"MASTER_ENCRYPTION_KEY": Fernet.generate_key().decode()}):
                    with self.assertRaisesRegex(ValueError, "encryption key does not match"):
                        sfs_release._manifest(root, first_id)
                with (first_release / "corpus.jsonl").open("a") as corpus:
                    corpus.write("\n")
                with self.assertRaisesRegex(ValueError, "corpus failed its checksum"):
                    sfs_release._manifest(root, first_id)


if __name__ == "__main__":
    unittest.main()
