from __future__ import annotations

import hashlib
import logging
import re
import threading
from collections import OrderedDict

logger = logging.getLogger("financial_research_agent.rag")

RAG_CHUNK_THRESHOLD = 1500

CHUNK_SIZE = 600
CHUNK_OVERLAP = 80
TOP_K_CHUNKS = 6
TOP_K_CANDIDATES = 12

_STORE_CACHE_SIZE = 16
_store_cache: "OrderedDict[str, object]" = OrderedDict()

_embeddings = None
# One lock for model load and index builds: the startup warm-up thread and a
# first user request must not each load the ~50 s embedding model.
_lock = threading.RLock()


def _get_embeddings():
    global _embeddings
    with _lock:
        return _load_embeddings()


def _load_embeddings():
    global _embeddings
    if _embeddings is None:
        import os

        from langchain_huggingface import HuggingFaceEmbeddings

        previously_set = "HF_HUB_OFFLINE" in os.environ
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        try:
            _embeddings = HuggingFaceEmbeddings(model_name="sentence-transformers/all-MiniLM-L6-v2")
        except Exception:
            if not previously_set:
                os.environ.pop("HF_HUB_OFFLINE", None)
            _embeddings = HuggingFaceEmbeddings(model_name="sentence-transformers/all-MiniLM-L6-v2")
    return _embeddings


_warming = threading.Event()


def warm_up() -> None:
    _warming.set()
    try:
        _get_embeddings()
    except Exception:  # noqa: BLE001
        logger.exception("RAG embeddings warm-up failed - passages are picked by keyword until it loads")
    finally:
        _warming.clear()


def embeddings_ready() -> bool:
    return _embeddings is not None


def _warm_in_background() -> None:
    if not _warming.is_set():
        _warming.set()  # claimed before the thread starts, so only one loads
        threading.Thread(target=warm_up, name="rag-warmup", daemon=True).start()


def retrieve_relevant_text(document_text: str, query: str, max_chars: int) -> str:
    if len(document_text) <= max(RAG_CHUNK_THRESHOLD, max_chars):
        return document_text[:max_chars]

    from app.config import get_settings

    if not get_settings().rag_enabled:
        return document_text[:max_chars]

    try:
        return _rag_select(document_text, query, max_chars)
    except Exception as exc:  # noqa: BLE001
        logger.warning("RAG chunk retrieval failed (%s); falling back to prefix truncation", exc)
        return document_text[:max_chars]


SEPARATOR = "\n[...]\n"
_HEADING_RE = re.compile(r"^#{1,6}\s+(.+)$", re.M)


def _merge(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for s, e in sorted(spans):
        if out and s <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


_STOPWORDS = {"the", "a", "an", "of", "to", "in", "on", "for", "and", "or", "is", "are", "was", "were", "be", "been", "what",
              "which", "who", "how", "much", "many", "does", "did", "do", "it", "its", "this", "that", "with", "by", "at",
              "from", "as", "about", "going", "will", "can", "there", "their", "they", "company", "tell", "me", "please"}


def _terms(text: str) -> list[str]:
    """Lower-cased word stems: the first six letters are enough to make
    subscription/subscribed or utilisation/utilised match."""
    return [w[:6] for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _STOPWORDS and len(w) > 1]


def _lexical_rank(document_text: str, spans: list[tuple[int, int]], query: str) -> list[int]:
    import math

    q = set(_terms(query))
    if not q:
        return []
    chunk_terms = [_terms(document_text[s:e]) for s, e in spans]
    n = len(spans)
    df = {t: sum(1 for ts in chunk_terms if t in ts) for t in q}
    scores = []
    for i, ts in enumerate(chunk_terms):
        score = sum(math.log(1 + n / df[t]) * (1 + math.log(ts.count(t))) for t in q if df[t] and t in ts)
        if score > 0:
            scores.append((score, i))
    return [i for _, i in sorted(scores, reverse=True)]


def _cost(spans: list[tuple[int, int]]) -> int:
    return sum(e - s for s, e in spans) + len(SEPARATOR) * max(0, len(spans) - 1)


def _rag_select(document_text: str, query: str, max_chars: int) -> str:
    """Picks the chunks most similar to the query and returns them verbatim,
    in document order. Each hit brings the chunk that follows it, so a
    section heading ("Use of funds") arrives with its body instead of being
    cut off after the heading; overlapping hits merge into one span, and
    candidates keep being added until the character budget is used."""
    if not embeddings_ready():
        # Loading the embedding model takes minutes on a cold machine; a
        # research run must never wait for it. Rank passages by keyword
        # meanwhile and load the model in the background for later calls.
        _warm_in_background()
        spans = _plain_spans(document_text)
        semantic: list[int] = []
    else:
        store, spans = _get_or_build_store(document_text)
        if store is None:
            return document_text[:max_chars]
        semantic = [doc.metadata["chunk"] for doc in store.similarity_search(query, k=min(TOP_K_CANDIDATES, len(spans)))]
    k = min(TOP_K_CANDIDATES, len(spans))
    lexical = _lexical_rank(document_text, spans, query)[:k]
    if not semantic and not lexical:
        return document_text[:max_chars]
    # Reciprocal rank fusion: embeddings catch paraphrase ("money" ~
    # "proceeds"), keywords catch word forms small embedding models miss
    # ("subscription" ~ "subscribed").
    fused: dict[int, float] = {}
    for ranking in (semantic, lexical):
        for rank, i in enumerate(ranking):
            fused[i] = fused.get(i, 0.0) + 1.0 / (60 + rank)
    order = sorted(fused, key=fused.get, reverse=True)

    chosen: list[tuple[int, int]] = []
    for i in order:
        start, end = spans[i]
        with_next = spans[i + 1][1] if i + 1 < len(spans) else end
        for candidate_end in (with_next, end):
            merged = _merge(chosen + [(start, candidate_end)])
            if _cost(merged) <= max_chars:
                chosen = merged
                break
        else:
            room = max_chars - _cost(chosen) - (len(SEPARATOR) if chosen else 0)
            if room >= (1 if not chosen else 200):
                chosen = _merge(chosen + [(start, start + room)])
            break
        if _cost(chosen) >= max_chars:
            break

    selected = SEPARATOR.join(document_text[s:e] for s, e in chosen)
    logger.info(
        "RAG: %d chunks from %d-char document -> %d span(s), %d chars for query=%r",
        len(spans), len(document_text), len(chosen), len(selected), query[:60],
    )
    return selected


def _plain_spans(document_text: str) -> list[tuple[int, int]]:
    """CHUNK_SIZE windows with CHUNK_OVERLAP, ending at a line or sentence
    break where one is near - the keyword path's stand-in for the splitter."""
    spans, start, n = [], 0, len(document_text)
    while start < n:
        end = min(start + CHUNK_SIZE, n)
        if end < n:
            cut = max(document_text.rfind("\n", start + CHUNK_SIZE // 2, end), document_text.rfind(". ", start + CHUNK_SIZE // 2, end))
            if cut > start:
                end = cut + 1
        spans.append((start, end))
        if end >= n:
            break
        start = max(end - CHUNK_OVERLAP, start + 1)
    return spans


def _get_or_build_store(document_text: str):
    """Returns (FAISS store, [(start, end) per chunk]). Each chunk is embedded
    together with the nearest preceding markdown heading, so a chunk deep in
    a section still matches questions about that section; the returned text
    always comes from the original document, never the embedded string."""
    from langchain_community.vectorstores import FAISS
    from langchain_core.documents import Document
    from langchain_text_splitters import RecursiveCharacterTextSplitter

    key = hashlib.sha256(document_text.encode()).hexdigest()
    with _lock:
        cached = _store_cache.get(key)
        if cached is not None:
            _store_cache.move_to_end(key)
            return cached

        splitter = RecursiveCharacterTextSplitter(
            chunk_size=CHUNK_SIZE,
            chunk_overlap=CHUNK_OVERLAP,
            add_start_index=True,
        )
        docs = splitter.create_documents([document_text])
        if not docs:
            return None, []

        headings = [(m.start(), m.group(1).strip()) for m in _HEADING_RE.finditer(document_text)]
        spans: list[tuple[int, int]] = []
        embedded: list[Document] = []
        for i, d in enumerate(docs):
            start = d.metadata.get("start_index", 0)
            spans.append((start, start + len(d.page_content)))
            heading = next((h for pos, h in reversed(headings) if pos <= start), None)
            text = d.page_content if not heading or heading in d.page_content else f"{heading}\n{d.page_content}"
            embedded.append(Document(page_content=text, metadata={"chunk": i}))

        store = FAISS.from_documents(embedded, _get_embeddings())
        result = (store, spans)
        _store_cache[key] = result
        _store_cache.move_to_end(key)
        if len(_store_cache) > _STORE_CACHE_SIZE:
            _store_cache.popitem(last=False)
        return result
