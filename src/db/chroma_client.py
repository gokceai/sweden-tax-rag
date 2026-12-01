import logging

import chromadb
from chromadb.api.types import Embedding, Where
from chromadb.utils import embedding_functions

from src.core.config import settings
from src.core.exceptions import InfrastructureError
from src.core.model_runtime import model_runtime_lock

logger = logging.getLogger(__name__)


class VectorDBManager:
    def __init__(self):
        try:
            self.client = chromadb.PersistentClient(path=settings.CHROMA_PERSIST_DIR)
        except Exception as e:
            raise InfrastructureError(f"ChromaDB initialization failed: {e}") from e

        self._external_embeddings = bool(settings.SFS_RELEASE_ID or settings.SFS_CORPUS_PATH)
        self._embedding_fn = None
        self.collection_name = settings.CHROMA_COLLECTION_NAME
        self.collection = self._init_collection()

    @property
    def embedding_fn(self):
        with model_runtime_lock:
            if self._embedding_fn is None:
                device = settings.resolve_device(settings.EMBEDDING_DEVICE)
                self._embedding_fn = embedding_functions.SentenceTransformerEmbeddingFunction(
                    model_name=settings.EMBEDDING_MODEL, device=device,
                )
                logger.info("Embedding model initialized on device=%s", device)
            return self._embedding_fn

    def _init_collection(self):
        """Create or load the target collection."""
        try:
            if settings.SFS_RELEASE_ID:
                return self.client.get_collection(name=self.collection_name, embedding_function=None)
            collection = self.client.get_or_create_collection(
                name=self.collection_name,
                embedding_function=None if self._external_embeddings else self.embedding_fn,
                metadata={"hnsw:space": settings.CHROMA_DISTANCE},
            )
            logger.info("ChromaDB collection '%s' ready.", self.collection_name)
            return collection
        except Exception as e:
            raise InfrastructureError(f"ChromaDB initialization failed: {e}") from e

    def add_or_update_vector(
        self,
        chunk_id: str,
        text_for_embedding: str,
        metadata: dict | None = None,
    ) -> bool:
        """Idempotent write: upsert embedding and metadata without raw text."""
        return self.add_or_update_vectors([(chunk_id, text_for_embedding, metadata or {})])

    def add_or_update_vectors(
        self, chunks: list[tuple[str, str, dict]], *, reused: dict[str, Embedding] | None = None,
    ) -> bool:
        """Embed and upsert a batch without storing its plaintext."""
        try:
            ids, _, metadatas = zip(*chunks)
            vectors = dict(reused or {})
            missing = [(cid, text) for cid, text, _ in chunks if cid not in vectors]
            if missing:
                with model_runtime_lock:
                    generated = self.embedding_fn([text for _, text in missing])
                vectors.update((cid, vector) for (cid, _), vector in zip(missing, generated, strict=True))
            vector_metadata = [
                {
                    "status": "secured_in_sqlite",
                    **{
                        key: value for key, value in metadata.items()
                        if key not in {"text", "encrypted_text", "decrypted_text"}
                        and isinstance(value, (str, int, float, bool))
                    },
                }
                for metadata in metadatas
            ]
            self.collection.upsert(
                ids=list(ids),
                embeddings=[vectors[cid] for cid in ids],
                metadatas=vector_metadata,
            )
            logger.info("Upserted %s vectors.", len(ids))
            return True
        except Exception as e:
            logger.error("Upsert failed for %s vectors: %s", len(chunks), e)
            return False

    def has_vector(self, chunk_id: str) -> bool:
        try:
            result = self.collection.get(ids=[chunk_id], include=[])
            return bool(result.get("ids"))
        except Exception as e:
            logger.error("Vector existence check failed for %s: %s", chunk_id, e)
            return False

    def embed_query(self, query_text: str) -> Embedding:
        with model_runtime_lock:
            return self.embedding_fn([query_text])[0]

    def search_similar(
        self, query_text: str, n_results: int = 3, *, ids: list[str] | None = None,
        query_embedding: Embedding | None = None,
        where: Where | None = None,
    ) -> list[dict]:
        """
        Return retrieval candidates with distances and metadatas.

        Output shape:
        [
            {
                "chunk_id": "...",
                "distance": 0.42,
                "metadata": {...},
            },
            ...
        ]
        """
        try:
            if query_embedding is None and self._external_embeddings:
                query_embedding = self.embed_query(query_text)
            results = self.collection.query(
                query_texts=[query_text] if query_embedding is None else None,
                query_embeddings=[query_embedding] if query_embedding is not None else None,
                ids=ids,
                where=where,
                n_results=n_results,
                include=["distances", "metadatas"],
            )

            ids = results.get("ids", [[]])[0]
            distances = results.get("distances", [[]])[0]
            metadatas = results.get("metadatas", [[]])[0]

            items: list[dict] = []
            for idx, chunk_id in enumerate(ids):
                items.append(
                    {
                        "chunk_id": chunk_id,
                        "distance": distances[idx] if idx < len(distances) else None,
                        "metadata": metadatas[idx] if idx < len(metadatas) else {},
                    }
                )

            logger.info("Vector search returned %s candidates", len(items))
            return items
        except Exception as e:
            raise InfrastructureError("Vector search failed") from e

    def search_similar_ids(self, query_text: str, n_results: int = 2) -> list[str]:
        """
        Compatibility wrapper returning only chunk IDs.
        Keep this so existing callers do not break.
        """
        results = self.search_similar(query_text, n_results=n_results)
        return [item["chunk_id"] for item in results]

    def delete_vector(self, chunk_id: str) -> None:
        try:
            self.collection.delete(ids=[chunk_id])
        except Exception as e:
            raise InfrastructureError(f"Chroma delete failed for {chunk_id}: {e}") from e

    def delete_vectors(self, chunk_ids: list[str]) -> None:
        if not chunk_ids:
            return
        try:
            self.collection.delete(ids=chunk_ids)
        except Exception as e:
            raise InfrastructureError(f"Chroma bulk delete failed: {e}") from e

    def list_ids(self) -> set[str]:
        try:
            result = self.collection.get(include=[])
            return set(result.get("ids", []))
        except Exception as e:
            raise InfrastructureError(f"Chroma list IDs failed: {e}") from e
