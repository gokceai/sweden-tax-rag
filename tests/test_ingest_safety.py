import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from cryptography.fernet import Fernet
import numpy as np

from scripts import ingest_documents_jsonl
from src.core.security import EncryptionManager
from src.db import chroma_client
from src.db.sqlite_document_repo import SQLiteDocumentRepository
from src.pipelines.vector_ingest import chunk_ingest_runner, pipeline_cli
from src.pipelines.vector_ingest.dataset_normalizer import sha256_hex
from src.pipelines.vector_ingest.dataset_validator import validate_chunks
from src.services.chunk_ingest_service import ChunkIngestService


ROOT = Path(__file__).resolve().parents[1]


class IngestSafetyTest(unittest.TestCase):
    def test_sfs_vector_reuse_embeds_only_changed_text_and_keeps_batch_order(self):
        unchanged = np.ones(384, dtype=np.float32)
        outdated = np.zeros(384, dtype=np.float32)
        regenerated = np.full(384, 2.0, dtype=np.float32)
        old_index = Mock()
        old_index.get.return_value = {
            "ids": ["changed", "stable"],
            "metadatas": [{"chunk_text_hash": sha256_hex("old")}, {"chunk_text_hash": sha256_hex("same")}],
            "embeddings": np.stack([outdated, unchanged]),
        }
        rows = [("stable", "same", {"title": "new source metadata"}), ("changed", "new", {})]
        cached = chunk_ingest_runner.reusable_embeddings(old_index, rows)
        self.assertEqual(list(cached), ["stable"])

        with (
            patch.object(chroma_client.settings, "SFS_RELEASE_ID", "active"),
            patch.object(chroma_client.chromadb, "PersistentClient") as client,
            patch.object(chroma_client.embedding_functions, "SentenceTransformerEmbeddingFunction") as embedder,
        ):
            manager = chroma_client.VectorDBManager()
            embedder.assert_not_called()
            client.return_value.get_collection.assert_called_once_with(
                name=chroma_client.settings.CHROMA_COLLECTION_NAME, embedding_function=None,
            )
            self.assertTrue(manager.add_or_update_vectors(rows[:1], reused=cached))
            embedder.assert_not_called()
            embedder.return_value.return_value = [regenerated]
            self.assertTrue(manager.add_or_update_vectors(rows, reused=cached))
            embedder.return_value.assert_called_once_with(["new"])
            write = manager.collection.upsert.call_args.kwargs
            self.assertEqual(write["ids"], ["stable", "changed"])
            self.assertEqual(write["metadatas"][0]["title"], "new source metadata")
            np.testing.assert_array_equal(write["embeddings"], [unchanged, regenerated])

    def test_destructive_flags_are_rejected_before_touching_data(self):
        cases = (
            ["--reset-chroma-collection"],
            ["--reset-document-store"],
            ["--reconcile-missing"],
            ["--apply", "--limit", "1", "--reconcile-missing"],
            ["--apply", "--limit", "1", "--reset-chroma-collection"],
        )
        for module in (chunk_ingest_runner, pipeline_cli):
            for options in cases:
                with self.subTest(module=module.__name__, options=options):
                    with patch.object(sys, "argv", ["ingest", "--input", "unused.jsonl", *options]):
                        with contextlib.redirect_stderr(io.StringIO()) as error:
                            with self.assertRaises(SystemExit) as raised:
                                module.main()
                    self.assertEqual(raised.exception.code, 2)
                    self.assertRegex(error.getvalue(), "require --apply|cannot be combined")

    def test_invalid_input_stops_before_reset(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "empty.jsonl"
            path.touch()
            with patch.object(sys, "argv", ["runner", "--input", str(path), "--apply", "--reset-document-store"]):
                with patch.object(chunk_ingest_runner, "get_document_repository") as repo:
                    with contextlib.redirect_stderr(io.StringIO()):
                        with self.assertRaises(SystemExit):
                            chunk_ingest_runner.main()
            repo.assert_not_called()

    def test_source_fields_and_counts_are_checked(self):
        with (ROOT / "example-dataset/chunks.jsonl").open() as source:
            row = json.loads(source.readline())
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "chunks.jsonl"
            for invalid in (
                {**row, "chunk_id": ""},
                {**row, "url": None},
                {**row, "chunk_index": True},
                {**row, "chunk_char_count": 0},
            ):
                path.write_text(json.dumps(invalid) + "\n")
                self.assertFalse(validate_chunks(path)[0], invalid.keys())
            path.write_text(json.dumps(row) + "\n")
            self.assertTrue(validate_chunks(path)[0])

    def test_failed_vector_batch_preserves_previous_sqlite_revision(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "chunks.db"
            repo = SQLiteDocumentRepository(str(database), EncryptionManager(Fernet.generate_key().decode()))
            repo.save_document_chunk("existing", "old", {"title": "old title"})
            vector = Mock()
            vector.add_or_update_vectors.return_value = False
            service = ChunkIngestService(repo, vector)
            updated = [("existing", "new", {"title": "new title"}), ("fresh", "fresh", {})]

            self.assertFalse(service.ingest_batch(updated))
            self.assertEqual(repo.list_chunk_ids(), {"existing"})
            self.assertEqual(repo.get_document_chunks(["existing"])[0]["decrypted_text"], "old")
            self.assertEqual(repo.get_document_chunks(["existing"])[0]["title"], "old title")

            vector.add_or_update_vectors.return_value = True
            self.assertTrue(service.ingest_batch(updated))
            self.assertEqual(repo.list_chunk_ids(), {"existing", "fresh"})
            self.assertEqual(repo.get_document_chunks(["existing"])[0]["decrypted_text"], "new")

    def test_explicit_container_seed_disable_skips_ingest(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = Path(directory) / "python"
            fake.write_text('#!/bin/sh\nprintf "%s\\n" "$*"\n')
            fake.chmod(0o700)
            dataset = Path(directory) / "exists.jsonl"
            dataset.touch()
            env = {
                **os.environ, "PATH": f"{directory}:{os.environ['PATH']}",
                "SFS_RUNTIME_PROFILE": "legacy", "SEED_ON_STARTUP": "false", "SEED_DATASET": str(dataset),
            }
            result = subprocess.run(
                ["sh", str(ROOT / "scripts/entrypoint.sh")], env=env, check=True,
                capture_output=True, text=True,
            )
            self.assertIn("-m src.api.main", result.stdout)
            self.assertNotIn("pipeline_cli.py", result.stdout)

    def test_raw_reset_validates_every_row_before_opening_stores(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "invalid.jsonl"
            path.write_text('{"text":"valid"}\n{"text":123}\n')
            with patch.object(sys, "argv", ["ingest", "--input", str(path), "--reset-all"]):
                with patch.object(ingest_documents_jsonl, "get_document_repository") as repo:
                    with contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(ingest_documents_jsonl.main(), 3)
            repo.assert_not_called()


if __name__ == "__main__":
    unittest.main()
