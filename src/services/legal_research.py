"""Retrieve and present legal evidence for the public and compatibility endpoints."""

from dataclasses import dataclass
from html import escape
import logging
import re
from urllib.parse import quote, urlsplit

from src.core.config import settings
from src.core.exceptions import SfsReferenceLimit, SfsReferenceNotFound, UncoveredSfsDate
from src.engine.sfs_search import provision_body
from src.legal.catalog import JURISDICTIONS, SWEDEN

logger = logging.getLogger(__name__)

NO_LINKED_SOURCE = "No relevant source with a link was found for this question."


def _markdown_text(text: str) -> str:
    return re.sub(r"([\\`*_\[\]{}()#+\-.!|~:])", r"\\\1", escape(text, quote=False))


def _markdown_paragraphs(text: str) -> str:
    return "\n\n".join(_markdown_text(line.strip()) for line in text.splitlines() if line.strip())


def _official_url(chunk: dict) -> str | None:
    url = chunk.get("url")
    if not isinstance(url, str) or "\\" in url or any(c.isspace() or ord(c) < 32 for c in url):
        return None
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None or port == 0:
        return None

    return quote(url, safe=":/?#[]@!$&'*+,;=%")


def _source_link(chunk: dict) -> str | None:
    target = _official_url(chunk)
    if not target:
        return None
    parsed = urlsplit(target)
    title = chunk.get("title") or chunk.get("source") or parsed.hostname
    label = " · ".join(str(part) for part in (title, chunk.get("provision")) if part)
    label = _markdown_text(" ".join(label.split()))
    return f"- [{label}]({target})"


@dataclass(frozen=True)
class Evidence:
    metadata: dict
    text: str
    url: str
    language: str


def _collect_evidence(provisions, jurisdiction: str | None = None):
    for chunks in provisions:
        if not chunks or (jurisdiction and any(chunk.get("jurisdiction") != jurisdiction for chunk in chunks)):
            continue
        first = chunks[0]
        url = _official_url(first)
        if not url or any(_official_url(chunk) != url for chunk in chunks):
            continue
        is_sfs = first.get("source_type") == "consolidated_sfs" or bool(first.get("sfs_number"))
        text = " ".join(
            provision_body(chunk["decrypted_text"]) if is_sfs else chunk["decrypted_text"].strip()
            for chunk in chunks
        )
        if text:
            yield Evidence(first, text, url, first.get("language") or ("sv" if is_sfs else "en"))


def _bilingual_result(provisions: list[list[dict]]) -> tuple[str, str]:
    from src.core.dependencies import get_swedish_translator

    sources = list(_collect_evidence(provisions))
    if not sources:
        return NO_LINKED_SOURCE, ""

    try:
        translator = get_swedish_translator()
    except Exception:
        logger.exception("Swedish translation model unavailable")
        translator = None

    sections = []
    for evidence in sources:
        source, original = evidence.metadata, evidence.text
        heading = " · ".join(str(source[key]) for key in ("title", "provision") if source.get(key))
        link = _source_link(source)
        english = None
        if translator:
            try:
                english = translator.translate(original)
            except Exception:
                logger.exception("Provision translation failed")
        translation = _markdown_paragraphs(english) if english else "Translation unavailable for this provision."
        dates = []
        if window := source.get("as_of"):
            dates.append(f"Law as of {window[0]}" if window[0] == window[1] else f"Requested period {window[0]} to {window[1]}")
        if start := source.get("valid_from"):
            dates.append(f"Effective from {start}")
        if end := source.get("valid_until"):
            dates.append(f"Effective before {end}")
        if snapshot := source.get("snapshot_date"):
            dates.append(f"Indexed source snapshot {snapshot}")
        source_date = f"\n\n*{_markdown_text(' · '.join(dates))}*" if dates else ""
        sections.append(
            f"### {_markdown_text(heading)}\n\n"
            f"**Original Swedish provision**\n\n{_markdown_paragraphs(original)}\n\n"
            f"**English translation · machine translated**\n\n{translation}\n\n{link}{source_date}"
        )
    return "\n\n---\n\n".join(sections), ""


def ask_question(question: str) -> tuple[str, str]:
    prompt = (question or "").strip()
    if len(prompt) < 5:
        return "", "Question must be at least 5 characters."
    try:
        from src.core.dependencies import get_answer_generator, get_rag_engine

        engine = get_rag_engine()
        if settings.SFS_HYBRID_SEARCH:
            return _bilingual_result(engine.retrieve_provisions(prompt))

        chunks = engine.retrieve_chunks(prompt, top_k=settings.RETRIEVAL_TOP_K)
        contexts = []
        links = {}
        for chunk in chunks:
            if link := _source_link(chunk):
                contexts.append(chunk["decrypted_text"])
                links[link] = None

        logger.info(
            "ask_question retrieved=%d cited_contexts=%d citations=%d",
            len(chunks),
            len(contexts),
            len(links),
        )

        if not contexts:
            return NO_LINKED_SOURCE, ""

        answer = get_answer_generator().generate_answer(prompt, contexts)
        sources = "### Sources\n\n" + "\n".join(links)
        if not answer.strip():
            return sources, "An answer could not be generated. The linked sources are available below."

        answer_text = "\n".join(_markdown_text(line.strip()) for line in answer.splitlines())
        return f"{answer_text}\n\n{sources}", ""
    except (SfsReferenceLimit, SfsReferenceNotFound, UncoveredSfsDate) as exc:
        return "", str(exc)
    except Exception:
        logger.exception("ask_question failed")
        return "", "The question could not be processed. Try again."



def _translated_provision(body, language, locale):
    from src.core.dependencies import get_swedish_translator, get_turkish_translator

    if locale == language:
        return body
    if language not in {"sv", "en"} or locale not in {"en", "tr"}:
        return None
    try:
        english = get_swedish_translator().translate(body) if language == "sv" else body
        if locale == "tr" and english:
            return get_turkish_translator().translate(english)
        return english
    except Exception:
        logger.exception("Provision translation failed")
        return None


def research(question: str, locale: str = "en", jurisdiction: str = SWEDEN.code) -> dict:
    """Return source-linked provisions in the selected display language."""
    locale = locale if locale in ("en", "tr", "sv") else "en"
    scope = JURISDICTIONS.get(jurisdiction)
    if scope is None:
        return {"status": "scope"}
    question = (question or "").strip()
    if len(question) < 5:
        return {"status": "invalid"}
    try:
        from src.core.dependencies import get_rag_engine

        engine = get_rag_engine()
        groups = engine.retrieve_provisions(question)
        results = []
        for evidence in _collect_evidence(groups, scope.code):
            first = evidence.metadata
            title, provision = scope.format_citation(first, locale)
            results.append({
                "title": title, "provision": provision, "url": evidence.url,
                "text": _translated_provision(evidence.text, evidence.language, locale),
                "translated": evidence.language != locale,
                "source_kind": first.get("source_kind", "provision"),
                **{field: first.get(field) for field in ("as_of", "valid_from", "valid_until", "snapshot_date")},
            })
        if not results:
            return {"status": "empty"}
        return {"status": "answered", "jurisdiction": scope.code, "domain": scope.domain, "results": results}
    except UncoveredSfsDate:
        return {"status": "date"}
    except SfsReferenceNotFound:
        return {"status": "reference"}
    except SfsReferenceLimit:
        return {"status": "limit"}
    except Exception:
        logger.exception("Research failed")
        return {"status": "serviceError"}
