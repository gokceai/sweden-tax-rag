from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from chromadb.api.types import Embedding


@dataclass
class IngestResult:
    chunk_id: str
    document_store_written: bool
    chroma_written: bool
    updated_existing: bool = False


class ChunkIngestService:
    def __init__(self, document_repo, vector_db):
        self.document_repo = document_repo
        self.vector_db = vector_db

    def ingest_chunk(self, chunk_id: str, text: str, metadata: dict) -> IngestResult:
        exists_before = (
            self.document_repo.has_document_chunk(chunk_id)
            or self.vector_db.has_vector(chunk_id)
        )

        saved = self.ingest_batch([(chunk_id, text, metadata)])
        return IngestResult(
            chunk_id=chunk_id,
            document_store_written=saved,
            chroma_written=saved,
            updated_existing=exists_before,
        )

    def ingest_batch(self, chunks: list[tuple[str, str, dict]], *, reused: dict[str, Embedding] | None = None) -> bool:
        return self.document_repo.save_document_chunks(
            chunks, before_commit=lambda: self.vector_db.add_or_update_vectors(chunks, reused=reused),
        )
