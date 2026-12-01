import logging

from src.core.exceptions import DataIntegrityError
from src.engine.sfs_search import SfsSearch

logger = logging.getLogger(__name__)


class RAGEngine:
    def __init__(self, vector_db, document_repo, settings):
        self.vector_db = vector_db
        self.document_repo = document_repo
        self.settings = settings
        self.sfs_search = (
            SfsSearch(vector_db, getattr(settings, "SFS_CORPUS_PATH", None), settings.RETRIEVAL_MAX_DISTANCE)
            if getattr(settings, "SFS_HYBRID_SEARCH", False) else None
        )

    def _within_retrieval_limit(self, item):
        distance = item.get("distance")
        return item.get("lexical_match") or (distance is not None and distance <= self.settings.RETRIEVAL_MAX_DISTANCE)

    def retrieve_context(self, query: str, top_k: int | None = None) -> list[str]:
        return [item["decrypted_text"] for item in self.retrieve_chunks(query, top_k)]

    def retrieve_provisions(self, query: str) -> list[list[dict]]:
        if not self.sfs_search:
            return [[match] for match in self.retrieve_chunks(query)]

        candidates = self.sfs_search.search(query, self.settings.RETRIEVAL_FETCH_K)
        groups = {
            self.sfs_search.provision_ids(item): item.get("as_of")
            for item in candidates
            if self._within_retrieval_limit(item)
        }
        if not any(item.get("exact_reference") for item in candidates):
            groups = dict(list(groups.items())[:self.settings.RETRIEVAL_TOP_K])
        ids = list(dict.fromkeys(chunk_id for group in groups for chunk_id in group))
        chunks = {chunk["chunk_id"]: chunk for chunk in self.document_repo.get_document_chunks(ids)}
        if len(chunks) != len(ids):
            raise DataIntegrityError("The indexed provision is missing source chunks")
        return [[{**chunks[cid], "as_of": window} for cid in group] for group, window in groups.items()]

    def retrieve_chunks(self, query: str, top_k: int | None = None) -> list[dict]:
        """
        Retrieval flow:
        1. Fetch more candidates than final top_k
        2. Filter by distance threshold
        3. Read only surviving chunk IDs from SQLite
        4. Apply context-count and context-size budget
        """
        top_k = top_k or self.settings.RETRIEVAL_TOP_K

        search = self.sfs_search.search if self.sfs_search else self.vector_db.search_similar
        candidates = search(query, n_results=self.settings.RETRIEVAL_FETCH_K)

        logger.info(
            "retrieval.start fetch_k=%s top_k=%s threshold=%s candidates=%s",
            self.settings.RETRIEVAL_FETCH_K,
            top_k,
            self.settings.RETRIEVAL_MAX_DISTANCE,
            len(candidates),
        )

        if candidates:
            logger.info(
                "retrieval.candidates %s",
                [
                    {
                        "chunk_id": item.get("chunk_id"),
                        "distance": item.get("distance"),
                        "section_heading": (item.get("metadata") or {}).get("section_heading"),
                        "topic": (item.get("metadata") or {}).get("topic"),
                    }
                    for item in candidates
                ],
            )

        if not candidates:
            logger.info("retrieval.empty")
            return []

        filtered = [item for item in candidates if self._within_retrieval_limit(item)]

        logger.info(
            "retrieval.filtered kept=%s dropped=%s kept_ids=%s",
            len(filtered),
            len(candidates) - len(filtered),
            [
                {
                    "chunk_id": item.get("chunk_id"),
                    "distance": item.get("distance"),
                }
                for item in filtered
            ],
        )

        if not filtered:
            logger.info(
                "retrieval.none_passed_threshold threshold=%s",
                self.settings.RETRIEVAL_MAX_DISTANCE,
            )
            return []

        selected = filtered[:top_k]
        chunk_ids = [item["chunk_id"] for item in selected]

        logger.info("retrieval.selected chunk_ids=%s", chunk_ids)

        items = self.document_repo.get_document_chunks(chunk_ids)
        if not items:
            logger.info("retrieval.sqlite_empty chunk_ids=%s", chunk_ids)
            return []

        contexts: list[dict] = []
        total_chars = 0

        for item in items:
            text = item.get("decrypted_text", "").strip()
            if not text:
                continue

            if len(contexts) >= self.settings.MAX_CONTEXT_CHUNKS:
                logger.info(
                    "retrieval.context_limit_reached max_chunks=%s",
                    self.settings.MAX_CONTEXT_CHUNKS,
                )
                break

            if total_chars + len(text) > self.settings.MAX_CONTEXT_CHARS:
                logger.info(
                    "retrieval.char_budget_reached total_chars=%s next_chunk_chars=%s max_chars=%s",
                    total_chars,
                    len(text),
                    self.settings.MAX_CONTEXT_CHARS,
                )
                break

            contexts.append({**item, "decrypted_text": text})
            total_chars += len(text)

        logger.info(
            "retrieval.final contexts=%s total_chars=%s",
            len(contexts),
            total_chars,
        )

        return contexts
