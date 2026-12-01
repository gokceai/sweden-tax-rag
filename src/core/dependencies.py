from __future__ import annotations

from functools import lru_cache
from threading import Lock
from typing import TYPE_CHECKING

from src.core.config import settings
from src.core.exceptions import ConfigurationError, InfrastructureError
from src.core.security import EncryptionManager
from src.db.chroma_client import VectorDBManager
from src.db.sqlite_document_repo import SQLiteDocumentRepository
from src.engine.rag_core import RAGEngine
from src.engine.translation import SwedishTranslator

if TYPE_CHECKING:
    from src.engine.llm_engine import AnswerGenerator

_rag_lock = Lock()
_translator_lock = Lock()


@lru_cache
def get_encryption_manager() -> EncryptionManager:
    if not settings.MASTER_ENCRYPTION_KEY:
        raise ConfigurationError("MASTER_ENCRYPTION_KEY is not configured.")
    return EncryptionManager(settings.MASTER_ENCRYPTION_KEY)


@lru_cache
def get_vector_db_manager() -> VectorDBManager:
    try:
        return VectorDBManager()
    except Exception as e:
        raise InfrastructureError(f"Vector DB init failed: {e}") from e


@lru_cache
def get_document_repository() -> SQLiteDocumentRepository:
    try:
        return SQLiteDocumentRepository(
            db_path=settings.SQLITE_DB_PATH,
            encryption_manager=get_encryption_manager(),
            read_only=bool(settings.SFS_RELEASE_ID),
        )
    except Exception as e:
        raise InfrastructureError(f"Document repository init failed: {e}") from e


@lru_cache
def _rag_engine() -> RAGEngine:
    return RAGEngine(
        vector_db=get_vector_db_manager(),
        document_repo=get_document_repository(),
        settings=settings,
    )


def get_rag_engine() -> RAGEngine:
    with _rag_lock:
        return _rag_engine()


@lru_cache
def get_answer_generator() -> AnswerGenerator:
    from src.engine.llm_engine import AnswerGenerator

    return AnswerGenerator(settings=settings)


@lru_cache(maxsize=1)
def _swedish_translator() -> SwedishTranslator:
    return SwedishTranslator(settings.SFS_TRANSLATION_MODEL, settings.SFS_TRANSLATION_REVISION)


def get_swedish_translator() -> SwedishTranslator:
    with _translator_lock:
        return _swedish_translator()


@lru_cache(maxsize=1)
def _turkish_translator() -> SwedishTranslator:
    return SwedishTranslator(settings.SFS_TURKISH_MODEL, settings.SFS_TURKISH_REVISION, source="en", target="tr")


def get_turkish_translator() -> SwedishTranslator:
    with _translator_lock:
        return _turkish_translator()
