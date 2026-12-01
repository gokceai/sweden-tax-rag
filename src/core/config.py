import os
from dotenv import load_dotenv

load_dotenv()


class Settings:
    # Project metadata
    PROJECT_NAME = "Swedish Tax Law RAG Assistant"
    PROJECT_VERSION = "1.0.0"
    PROJECT_DESCRIPTION = "RAG engine with encryption for Swedish tax laws."

    # Network
    API_HOST = os.getenv("API_HOST", "0.0.0.0")
    API_PORT = int(os.getenv("API_PORT", 7860))

    # ChromaDB
    CHROMA_PERSIST_DIR = os.getenv("CHROMA_PERSIST_DIR", "./docker/chroma_data")
    CHROMA_COLLECTION_NAME = os.getenv("CHROMA_COLLECTION_NAME", "swedish_tax_vectors")
    CHROMA_DISTANCE = os.getenv("CHROMA_DISTANCE", "cosine")

    # SQLite encrypted document store
    SQLITE_DB_PATH = os.getenv("SQLITE_DB_PATH", "./docker/documents.db")

    # Encryption
    MASTER_ENCRYPTION_KEY = os.getenv("MASTER_ENCRYPTION_KEY")

    # LLM & embeddings
    #LLM_MODEL_PATH = os.getenv("LLM_MODEL_PATH", "meta-llama/Llama-3.2-1B-Instruct")
    # config.py'de değiştirin:
    LLM_MODEL_PATH = os.getenv("LLM_MODEL_PATH", "Qwen/Qwen2.5-1.5B-Instruct")

    EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "all-MiniLM-L6-v2")
    EMBEDDING_DEVICE = os.getenv("EMBEDDING_DEVICE", "auto").lower()
    LLM_DEVICE = os.getenv("LLM_DEVICE", "auto").lower()

    # Retrieval / context
    CHUNK_SIZE = int(os.getenv("CHUNK_SIZE", 400))
    CHUNK_OVERLAP = int(os.getenv("CHUNK_OVERLAP", 50))
    RETRIEVAL_TOP_K = int(os.getenv("RETRIEVAL_TOP_K", 3))
    RETRIEVAL_FETCH_K = int(os.getenv("RETRIEVAL_FETCH_K", 8))
    RETRIEVAL_MAX_DISTANCE = float(os.getenv("RETRIEVAL_MAX_DISTANCE", 0.55))
    SFS_HYBRID_SEARCH = os.getenv("SFS_HYBRID_SEARCH", "false").lower() == "true"
    SFS_RELEASE_ID = os.getenv("SFS_RELEASE_ID")
    SFS_CORPUS_PATH = os.getenv("SFS_CORPUS_PATH")
    SFS_RESEARCH_CONCURRENCY = int(os.getenv("SFS_RESEARCH_CONCURRENCY", "4"))
    SFS_TRANSLATION_MODEL = os.getenv("SFS_TRANSLATION_MODEL", "Helsinki-NLP/opus-mt-sv-en")
    SFS_TRANSLATION_REVISION = os.getenv("SFS_TRANSLATION_REVISION", "a66266b25c226b4666d58f8b8c1ee62a74386cfc")
    SFS_TURKISH_MODEL = os.getenv("SFS_TURKISH_MODEL", "Helsinki-NLP/opus-mt_tiny_eng-tur")
    SFS_TURKISH_REVISION = os.getenv("SFS_TURKISH_REVISION", "daadff27d04f77a1f37b43ab4983ee50468ea7d7")
    SFS_OPERATOR_NAME = os.getenv("SFS_OPERATOR_NAME", "").strip()
    SFS_PRIVACY_EMAIL = os.getenv("SFS_PRIVACY_EMAIL", "").strip()
    LEGAL_EMBLEMS_DIR = os.getenv("LEGAL_EMBLEMS_DIR", "").strip()
    MAX_CONTEXT_CHUNKS = int(os.getenv("MAX_CONTEXT_CHUNKS", 3))
    MAX_CONTEXT_CHARS = int(os.getenv("MAX_CONTEXT_CHARS", 3500))
    MIN_ANSWER_CONTEXT_OVERLAP=0.08
    MIN_ANSWER_CHARS = int(os.getenv("MIN_ANSWER_CHARS", 40))
    MIN_ANSWER_CONTEXT_OVERLAP = float(os.getenv("MIN_ANSWER_CONTEXT_OVERLAP", 0.08))
    MIN_QUERY_ANSWER_OVERLAP = float(os.getenv("MIN_QUERY_ANSWER_OVERLAP", 0.10))

    # Generation
    LLM_MAX_NEW_TOKENS = int(os.getenv("LLM_MAX_NEW_TOKENS", 250))
    LLM_TEMPERATURE = float(os.getenv("LLM_TEMPERATURE", 0.1))

    _IS_HF_SPACE = bool(os.getenv("SPACE_ID") or os.getenv("SPACE_HOST"))
    LLM_EAGER_LOAD = os.getenv("LLM_EAGER_LOAD", "false" if _IS_HF_SPACE else "true").lower() == "true"
    LLM_USE_INT8 = os.getenv("LLM_USE_INT8", "true" if _IS_HF_SPACE else "false").lower() == "true"

    @staticmethod
    def resolve_device(preference: str = "auto") -> str:
        if preference in ("cpu", "cuda", "mps"):
            return preference
        try:
            import torch  # noqa: PLC0415
            return "cuda" if torch.cuda.is_available() else "cpu"
        except ImportError:
            return "cpu"

    SYSTEM_PROMPT_CONTENT = """You answer ONLY from the provided context.

Rules:
- If the answer is not clearly supported by the context, say: "Based on the provided documents, I cannot answer this."
- Prefer a short direct answer in 2-5 sentences.
- Use the same language as the question.
- Do not produce generic step-by-step reasoning.
- Do not list headings, box numbers, or section names unless the user explicitly asks for them.
- Do not use outside knowledge.

CONTEXT:
{context}"""

    SFS_SYSTEM_PROMPT = """Answer the question with the value or rule stated in the Swedish legal excerpt. Reply in the language of the question in one sentence. If the excerpt has no answer, say so.

Excerpt:
{context}"""

    WARNING_PROMPT = "I am sorry, but I couldn't find any relevant legal documents to answer your question."


settings = Settings()
