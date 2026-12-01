"""Idempotent pre-chunked ingest runner for SQLite + ChromaDB.

SQLite changes are staged until Chroma acknowledges the matching batch.
For snapshot publication, build into isolated stores before switching readers.

This runner assumes the dataset is already chunked and provides a canonical
`chunk_id` for each row. Runtime code must not regenerate chunk IDs.
"""

import argparse
from itertools import batched
import logging
import os
from pathlib import Path

import chromadb
import numpy as np

from src.core.dependencies import get_document_repository, get_vector_db_manager
from src.pipelines.vector_ingest.dataset_normalizer import sha256_hex
from src.pipelines.vector_ingest.dataset_validator import SFS_VERSION_FIELDS, read_and_validate_chunks
from src.pipelines.vector_ingest.sfs_release import DIMENSION
from src.services.chunk_ingest_service import ChunkIngestService


logger = logging.getLogger(__name__)


def build_metadata(row: dict) -> dict:
    fields = [
        "doc_id",
        "chunk_index",
        "title",
        "url",
        "source",
        "authority",
        "jurisdiction",
        "language",
        "topic",
        "source_family",
        "source_type",
        "legal_weight",
        "chunk_word_count",
        "chunk_char_count",
        "content_char_count",
        "content_hash",
        "chunk_text_hash",
        "section_heading",
        "sfs_number",
        "amended_through",
        "provision_amendment",
        "snapshot_date",
        *SFS_VERSION_FIELDS,
        "provision",
        "box_range",
    ]
    return {field: row.get(field) for field in fields}


def reusable_embeddings(collection, chunks):
    expected = {cid: sha256_hex(text) for cid, text, _ in chunks}
    result = collection.get(ids=list(expected), include=["metadatas", "embeddings"])
    return {
        cid: vector
        for cid, metadata, vector in zip(result["ids"], result["metadatas"], result["embeddings"], strict=True)
        if metadata and metadata.get("chunk_text_hash") == expected.get(cid)
        and vector.shape == (DIMENSION,) and np.isfinite(vector).all()
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Ingest pre-chunked JSONL into SQLite and ChromaDB.")
    parser.add_argument("--input", required=True, help="Path to chunks JSONL")
    parser.add_argument("--limit", type=int, default=0, help="Optional max row count (0 means all)")
    parser.add_argument("--apply", action="store_true", help="Execute writes. Without this flag, dry-run only.")
    parser.add_argument("--batch-size", type=int, default=1, help="Number of chunks to embed and write together")
    parser.add_argument(
        "--reset-chroma-collection",
        action="store_true",
        help="Delete and recreate target Chroma collection before ingest.",
    )
    parser.add_argument(
        "--reconcile-missing",
        action="store_true",
        help="After a successful ingest, delete chunk IDs that exist in stores but are not present in the input dataset.",
    )
    parser.add_argument(
        "--reset-document-store",
        action="store_true",
        help="Delete all SQLite chunk rows before ingest.",
    )
    args = parser.parse_args()
    if args.batch_size < 1:
        parser.error("--batch-size must be positive")
    if args.limit < 0:
        parser.error("--limit cannot be negative")
    destructive = args.reset_chroma_collection or args.reset_document_store or args.reconcile_missing
    if destructive and not args.apply:
        parser.error("reset and reconcile options require --apply")
    if destructive and args.limit:
        parser.error("--limit cannot be combined with reset or reconcile options")

    input_path = Path(args.input)
    if not input_path.exists():
        print(f"ERROR: input file not found: {input_path}")
        return 1

    try:
        rows, valid, validation_report = read_and_validate_chunks(input_path)
    except (OSError, UnicodeError) as exc:
        parser.error(str(exc))
    if not valid:
        parser.error(f"dataset validation failed: {validation_report}")
    if args.limit and args.limit > 0:
        rows = rows[: args.limit]

    input_chunk_ids = {row["chunk_id"] for row in rows}

    vector_db = get_vector_db_manager()
    document_repo = get_document_repository()
    ingest_service = ChunkIngestService(
        document_repo=document_repo,
        vector_db=vector_db,
    )

    if args.reset_chroma_collection:
        collection_name = vector_db.collection_name
        print(f"resetting_chroma_collection: {collection_name}")
        vector_db.client.delete_collection(name=collection_name)
        vector_db.collection = vector_db._init_collection()

    if args.reset_document_store:
        print(f"resetting_document_store: {document_repo.db_path}")
        document_repo.delete_all_chunks()

    chroma_existing = vector_db.list_ids()
    document_store_existing = document_repo.list_chunk_ids()

    stale_in_chroma = chroma_existing - input_chunk_ids
    stale_in_document_store = document_store_existing - input_chunk_ids
    indexed_ids = chroma_existing | document_store_existing
    would_update = sum(row["chunk_id"] in indexed_ids for row in rows)

    report = {
        "mode": "apply" if args.apply else "dry-run",
        "input_file": str(input_path),
        "input_rows": len(rows),
        "processed": len(rows),
        "would_create": len(rows) - would_update,
        "would_update": would_update,
        "written_document_store": 0,
        "written_chroma": 0,
        "reused_embeddings": 0,
        "failed": 0,
        "failed_chunk_ids": [],
        "stale_in_chroma": len(stale_in_chroma),
        "stale_in_document_store": len(stale_in_document_store),
        "deleted_from_chroma": 0,
        "deleted_from_document_store": 0,
    }

    if args.apply:
        previous = None
        if reuse_dir := os.getenv("SFS_REUSE_CHROMA_DIR"):
            try:
                previous = chromadb.PersistentClient(path=reuse_dir).get_collection(
                    vector_db.collection_name, embedding_function=None,
                )
            except (chromadb.errors.ChromaError, OSError, RuntimeError, ValueError):
                logger.warning("Previous SFS vectors could not be opened for reuse")
        for batch in batched(rows, args.batch_size):
            chunks = [(row["chunk_id"], row.get("text", ""), build_metadata(row)) for row in batch]
            existing = {}
            if previous is not None:
                try:
                    existing = reusable_embeddings(previous, chunks)
                except (chromadb.errors.ChromaError, OSError, RuntimeError, TypeError, ValueError):
                    logger.warning("Previous SFS vector reuse failed. Remaining vectors will be recomputed.")
                    previous = None
            if ingest_service.ingest_batch(chunks, reused=existing):
                report["written_document_store"] += len(chunks)
                report["written_chroma"] += len(chunks)
                report["reused_embeddings"] += len(existing)
            else:
                report["failed"] += len(chunks)
                report["failed_chunk_ids"].extend(chunk_id for chunk_id, _, _ in chunks)

    if args.apply and args.reconcile_missing and report["failed"] == 0:
        if stale_in_chroma:
            vector_db.delete_vectors(sorted(stale_in_chroma))
            report["deleted_from_chroma"] = len(stale_in_chroma)

        if stale_in_document_store:
            document_repo.delete_chunk_ids(sorted(stale_in_document_store))
            report["deleted_from_document_store"] = len(stale_in_document_store)

    print("INGEST REPORT")
    for key in [
        "mode",
        "input_file",
        "input_rows",
        "processed",
        "would_create",
        "would_update",
        "written_document_store",
        "written_chroma",
        "reused_embeddings",
        "failed",
        "stale_in_chroma",
        "stale_in_document_store",
        "deleted_from_chroma",
        "deleted_from_document_store",
    ]:
        print(f"{key}: {report[key]}")
    if report["failed_chunk_ids"]:
        print("failed_chunk_ids_sample:", report["failed_chunk_ids"][:20])

    return 0 if report["failed"] == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
