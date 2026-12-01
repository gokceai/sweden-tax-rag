"""
SQLiteDocumentRepository for encrypted chunk storage.

Design decisions:
- Fernet encryption/decryption happens in this repository layer.
- Thread safety: a per-instance Lock guards every sqlite3 call. Connections are opened
  per-operation (safest pattern for multi-threaded use without a connection pool).
- Schema uses INSERT OR REPLACE (UPSERT) so ingest remains idempotent.
"""

from collections.abc import Callable
from contextlib import closing, contextmanager
import json
import logging
from pathlib import Path
import sqlite3
import threading

from src.core.exceptions import InfrastructureError

logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS document_chunks (
    chunk_id       TEXT PRIMARY KEY,
    encrypted_text TEXT NOT NULL,
    source         TEXT DEFAULT 'unknown',
    chunk_index    INTEGER DEFAULT 0,
    extra_metadata TEXT DEFAULT '{}'
)
"""


class SQLiteDocumentRepository:
    def __init__(self, db_path: str, encryption_manager, *, read_only: bool = False):
        self.db_path = db_path
        self.encryption_manager = encryption_manager
        self.read_only = read_only
        self._lock = threading.Lock()
        if read_only:
            if not self.ping():
                raise InfrastructureError("The published document store could not be opened")
        else:
            self._init_db()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _init_db(self) -> None:
        try:
            with self._lock, self._conn() as conn:
                conn.execute(_SCHEMA)
                conn.commit()
            logger.info("SQLite document store ready at '%s'.", self.db_path)
        except Exception as e:
            raise InfrastructureError(f"SQLite initialization failed: {e}") from e

    @contextmanager
    def _conn(self):
        address = Path(self.db_path).resolve().as_uri() + "?mode=ro" if self.read_only else self.db_path
        with closing(sqlite3.connect(address, uri=self.read_only)) as conn:
            conn.row_factory = sqlite3.Row
            with conn:
                yield conn

    # ------------------------------------------------------------------
    # Public interface (mirrors DocumentRepository)
    # ------------------------------------------------------------------

    def save_document_chunk(self, chunk_id: str, original_text: str, metadata: dict) -> bool:
        """Encrypt and upsert chunk payload into SQLite."""
        return self.save_document_chunks([(chunk_id, original_text, metadata)])

    def save_document_chunks(
        self, chunks: list[tuple[str, str, dict]], *, before_commit: Callable[[], bool] | None = None,
    ) -> bool:
        """Encrypt and upsert a batch in one transaction."""
        try:
            records = []
            for chunk_id, original_text, metadata in chunks:
                extra = {
                    key: value for key, value in metadata.items()
                    if key not in {
                        "chunk_id", "source", "chunk_index",
                        "encrypted_text", "decrypted_text", "text",
                    }
                    and value is not None
                }
                records.append((
                    chunk_id,
                    self.encryption_manager.encrypt_data(original_text),
                    metadata.get("source", "unknown"),
                    metadata.get("chunk_index", 0),
                    json.dumps(extra),
                ))
            with self._lock, self._conn() as conn:
                conn.executemany(
                    """
                    INSERT INTO document_chunks
                        (chunk_id, encrypted_text, source, chunk_index, extra_metadata)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(chunk_id) DO UPDATE SET
                        encrypted_text = excluded.encrypted_text,
                        source         = excluded.source,
                        chunk_index    = excluded.chunk_index,
                        extra_metadata = excluded.extra_metadata
                    """,
                    records,
                )
                if before_commit is not None and not before_commit():
                    conn.rollback()
                    return False
                conn.commit()
            logger.info("Encrypted and saved %s document chunks.", len(records))
            return True
        except Exception as e:
            logger.error("Save failed for %s document chunks: %s", len(chunks), e)
            return False

    def get_document_chunks(self, chunk_ids: list[str]) -> list[dict]:
        if not chunk_ids:
            return []

        placeholders = ",".join("?" for _ in chunk_ids)
        try:
            with self._lock, self._conn() as conn:
                rows = conn.execute(
                    f"SELECT * FROM document_chunks WHERE chunk_id IN ({placeholders})",
                    chunk_ids,
                ).fetchall()

            by_id = {}
            for row in rows:
                result = dict(row)
                result["decrypted_text"] = self.encryption_manager.decrypt_data(
                    result.pop("encrypted_text")
                )
                extra = json.loads(result.pop("extra_metadata", "{}"))
                result.update(extra)
                by_id[result["chunk_id"]] = result

            return [by_id[cid] for cid in chunk_ids if cid in by_id]
        except Exception as e:
            logger.error("Batch chunk read failed: %s", e)
            raise InfrastructureError(f"SQLite batch read failed: {e}") from e

    def has_document_chunk(self, chunk_id: str) -> bool:
        try:
            with self._lock, self._conn() as conn:
                row = conn.execute(
                    "SELECT 1 FROM document_chunks WHERE chunk_id = ? LIMIT 1", (chunk_id,)
                ).fetchone()
            return row is not None
        except Exception as e:
            logger.error("Chunk existence check failed (%s): %s", chunk_id, e)
            return False

    def delete_document_chunk(self, chunk_id: str) -> None:
        try:
            with self._lock, self._conn() as conn:
                conn.execute(
                    "DELETE FROM document_chunks WHERE chunk_id = ?", (chunk_id,)
                )
                conn.commit()
        except Exception as e:
            raise InfrastructureError(f"SQLite delete failed for {chunk_id}: {e}") from e

    def delete_chunk_ids(self, chunk_ids: list[str]) -> None:
        if not chunk_ids:
            return
        placeholders = ",".join("?" for _ in chunk_ids)
        try:
            with self._lock, self._conn() as conn:
                conn.execute(
                    f"DELETE FROM document_chunks WHERE chunk_id IN ({placeholders})",
                    chunk_ids,
                )
                conn.commit()
        except Exception as e:
            raise InfrastructureError(f"SQLite bulk delete failed: {e}") from e

    def delete_all_chunks(self) -> None:
        try:
            with self._lock, self._conn() as conn:
                conn.execute("DELETE FROM document_chunks")
                conn.commit()
        except Exception as e:
            raise InfrastructureError(f"SQLite full reset failed: {e}") from e

    def list_chunk_ids(self) -> set[str]:
        try:
            with self._lock, self._conn() as conn:
                rows = conn.execute(
                    "SELECT chunk_id FROM document_chunks"
                ).fetchall()
            return {row[0] for row in rows}
        except Exception as e:
            raise InfrastructureError(f"SQLite list IDs failed: {e}") from e

    def ping(self) -> bool:
        """Lightweight liveness check — verifies the DB file is accessible and schema exists."""
        try:
            with self._lock, self._conn() as conn:
                conn.execute("SELECT 1 FROM document_chunks LIMIT 1")
            return True
        except Exception as e:
            logger.error("SQLite ping failed: %s", e)
            return False
