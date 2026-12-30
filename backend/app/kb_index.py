"""Semantic (vector) retrieval for the knowledge base.

Documents are split into chunks; each chunk is embedded with an OpenAI-compatible
embeddings model and stored in pgvector. At draft time we embed the incoming email
and fetch the nearest chunks, so only the relevant passages enter the prompt — which
scales to a large document library instead of dumping every document.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from sqlalchemy import and_, delete, not_, select, true
from sqlalchemy.orm import Session

from .models import KbChunk, KbDocument, Setting

log = logging.getLogger("kb_index")

CHUNK_SIZE = 1000  # a paragraph longer than this is cut
CHUNK_OVERLAP = 150
CHUNK_TARGET = 500  # shorter paragraphs are joined up to this
HEADING_CHARS = 100  # a line this short without a full stop is a heading: it stays with the text below it
EMBED_BATCH = 64
RETRIEVE_K = 24  # passages per question unless the admin chose another number


def chunk_text(text: str, size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list[str]:
    """Split at blank lines, so that a passage is about one thing and is not cut in the middle.

    Fixed-size pieces mixed the end of one policy with the start of the next; search then missed the
    right one, and the model answered from its neighbour.
    """
    paragraphs: list[str] = []
    heading = ""
    for part in re.split(r"\n\s*\n", (text or "").strip()):
        part = f"{heading}\n\n{part.strip()}" if heading else part.strip()
        heading = part if len(part) <= HEADING_CHARS and not part.endswith((".", "!", "?")) else ""
        if not heading:
            paragraphs.append(part)
    if heading:
        paragraphs.append(heading)

    chunks: list[str] = []
    current = ""
    for paragraph in paragraphs:
        joined = f"{current}\n\n{paragraph}" if current else paragraph
        if len(joined) <= CHUNK_TARGET:
            current = joined
            continue
        if current:
            chunks.append(current)
        current = paragraph
        if len(paragraph) > size:
            *whole, current = _windows(paragraph, size, overlap)
            chunks.extend(whole)
    return [*chunks, current] if current else chunks


def _windows(text: str, size: int, overlap: int) -> list[str]:
    """Overlapping pieces of a text that has no blank lines to split at."""
    chunks: list[str] = []
    start = 0
    step = max(size - overlap, 1)
    while start < len(text):
        chunk = text[start : start + size].strip()
        if chunk:
            chunks.append(chunk)
        if start + size >= len(text):
            break
        start += step
    return chunks


# ---- embeddings config (reuses the chat LLM's key + base URL) ----


@dataclass
class EmbedConfig:
    base_url: str | None
    api_key: str
    model: str


def get_embed_config(db: Session, value: dict | None = None) -> EmbedConfig | None:
    """Embedding credentials. Embeddings can use their own endpoint/key (e.g. OpenAI)
    while chat uses another provider; if none is set, they reuse the chat provider's.
    Pass `value` to see what settings that are not saved yet would give."""
    row = db.get(Setting, "llm") if value is None else None
    v = value if value is not None else (row.value if row and row.value else {})
    model = (v.get("embedding_model") or "").strip()
    if not model:
        return None
    base_url = (v.get("embedding_base_url") or "").strip() or None
    if v.get("embedding_api_key_enc"):
        from .crypto import decrypt

        return EmbedConfig(base_url, decrypt(v["embedding_api_key_enc"]), model)
    from .llm import get_config  # fall back to the chat provider's key + endpoint

    cfg = get_config(db, value)
    if cfg is None:
        return None
    return EmbedConfig(base_url or cfg.base_url, cfg.api_key, model)


def embeddings_enabled(db: Session) -> bool:
    return get_embed_config(db) is not None


class Embedder:
    def __init__(self, cfg: EmbedConfig, **client_options):
        from openai import OpenAI

        self._client = OpenAI(api_key=cfg.api_key, base_url=cfg.base_url or None, **client_options)
        self.model = cfg.model
        # NVIDIA NIM embedding models require an input_type (query vs passage); OpenAI etc. do not.
        self._nvidia = "nvidia" in (cfg.base_url or "").lower() or cfg.model.lower().startswith("nvidia/")

    def embed(self, texts: list[str], input_type: str = "passage") -> list[list[float]]:
        extra = {"extra_body": {"input_type": input_type, "truncate": "END"}} if self._nvidia else {}
        client = self._client
        if input_type == "query" and "mxbai-embed" in self.model.lower():
            # This model is trained to get questions, and only questions, with this sentence in front.
            texts = [f"Represent this sentence for searching relevant passages: {t}" for t in texts]
        if input_type == "query":  # someone is waiting: give up soon, the caller can do without
            client = client.with_options(timeout=15, max_retries=0)
        resp = client.embeddings.create(model=self.model, input=texts, **extra)
        return [d.embedding for d in resp.data]


def embedded_with(model: str | None):
    """SQL condition: the chunk has a vector the given model can search.

    Vectors from different models cannot be compared, so after a model change the old ones count as
    missing. With no model configured, any vector counts.
    """
    if model is None:
        return KbChunk.embedding.is_not(None)
    return and_(KbChunk.embedding.is_not(None), KbChunk.model.is_not_distinct_from(model))


def get_embedder(db: Session) -> Embedder | None:
    cfg = get_embed_config(db)
    return Embedder(cfg) if cfg else None


def embedding_problem(cfg: EmbedConfig) -> str | None:
    """Try the embedding model once. Returns None when it works, else what is wrong, for the admin."""
    import openai

    where = cfg.base_url or "OpenAI"
    try:
        # A local model may have to be loaded first, hence the patience.
        vectors = Embedder(cfg, timeout=40, max_retries=0).embed(["connection test"])
        return None if vectors and vectors[0] else f"{where} returned no embedding for “{cfg.model}”."
    except openai.NotFoundError:
        return f"{where} has no embedding model called “{cfg.model}”."
    except (openai.AuthenticationError, openai.PermissionDeniedError):
        return f"{where} rejected the API key used for the embedding model “{cfg.model}”."
    except openai.APIConnectionError:  # includes timeouts
        hint = ""
        if "localhost" in where or "127.0.0.1" in where:
            hint = " On the server, reach Ollama at http://host.docker.internal:11434/v1 instead of localhost."
        return f"The embedding endpoint {where} did not answer. Check the address and that it is running.{hint}"
    except Exception as exc:  # noqa: BLE001 - whatever the provider says, the admin should see it
        return f"{where} could not run the embedding model “{cfg.model}”: {str(exc)[:200]}"


# ---- indexing ----


def reindex_document(db: Session, doc: KbDocument, embed_now: bool = False) -> int:
    """Re-chunk a document. Caller commits.

    Zero-downtime: if the text is unchanged and already embedded, the existing
    chunks are kept (only scope/title re-synced) so a no-op refresh never drops
    the embeddings. When the text changed and embed_now is set, the new chunks
    are embedded *before* the old ones are deleted in the same transaction, so
    retrieval keeps serving the old vectors until the new ones are committed.
    """
    new_bodies = chunk_text(doc.body_text or "")
    existing = db.scalars(
        select(KbChunk).where(KbChunk.document_id == doc.id).order_by(KbChunk.ordinal)
    ).all()
    if existing and [c.body for c in existing] == new_bodies and all(c.embedding is not None for c in existing):
        for c in existing:  # content identical: keep vectors, just sync metadata
            c.store_id, c.title = doc.store_id, doc.title
        return len(existing)

    vectors: list[list[float]] | None = None
    model: str | None = None
    if embed_now and new_bodies:
        embedder = get_embedder(db)
        if embedder is not None:
            try:
                vectors = [v for i in range(0, len(new_bodies), EMBED_BATCH)
                           for v in embedder.embed(new_bodies[i : i + EMBED_BATCH])]
                model = embedder.model
            except Exception:  # noqa: BLE001 - provider down; fall back to worker, accept a brief gap
                log.exception("inline embedding failed; leaving chunks for the worker")
                vectors = None

    db.execute(delete(KbChunk).where(KbChunk.document_id == doc.id))
    for i, body in enumerate(new_bodies):
        db.add(KbChunk(
            document_id=doc.id, store_id=doc.store_id, title=doc.title, ordinal=i, body=body,
            embedding=(vectors[i] if vectors else None), model=(model if vectors else None),
        ))
    return len(new_bodies)


def reindex_all(db: Session) -> int:
    docs = db.scalars(select(KbDocument)).all()
    total = 0
    for doc in docs:
        total += reindex_document(db, doc)
    db.commit()
    return total


def embed_pending_chunks(db: Session, limit: int = 200) -> int:
    """Embed chunks that have no vector from the current model: new ones, and all of them after the
    embedding model was changed. Returns how many were embedded this call."""
    embedder = get_embedder(db)
    if embedder is None:
        return 0
    pending = db.scalars(
        select(KbChunk).where(not_(embedded_with(embedder.model))).order_by(KbChunk.id).limit(limit)
    ).all()
    if not pending:
        return 0
    done = 0
    for i in range(0, len(pending), EMBED_BATCH):
        batch = pending[i : i + EMBED_BATCH]
        try:
            vectors = embedder.embed([c.body for c in batch])
            for chunk, vector in zip(batch, vectors):
                chunk.embedding = vector
                chunk.model = embedder.model
            db.commit()
        except Exception:  # noqa: BLE001 - provider down, or chunks re-indexed mid-flight; retry next tick
            log.exception("embedding batch failed")
            db.rollback()
            break
        done += len(batch)
    return done


# ---- retrieval ----


def retrieve(
    db: Session, store_id: int | None, query: str, embedder: Embedder, k: int | None = None
) -> tuple[str, list[dict]]:
    """Return (passages_text, documents_used) for the chunks nearest to the query.

    store_id scopes to that store's docs plus shared ones; pass None to search
    the whole knowledge base (every store + shared), e.g. for the policy helper.
    """
    if k is None:
        row = db.get(Setting, "llm")
        k = (row.value if row and row.value else {}).get("kb_passages") or RETRIEVE_K
    query_vec = embedder.embed([query], input_type="query")[0]
    scope_filter = (
        true() if store_id is None else ((KbChunk.store_id == store_id) | (KbChunk.store_id.is_(None)))
    )
    rows = db.scalars(
        select(KbChunk)
        # Chunks stay stored when a document is switched off (so switching it back on is instant),
        # which means the on/off flag has to be checked here, on the document itself.
        .join(KbDocument, KbDocument.id == KbChunk.document_id)
        .where(scope_filter, embedded_with(embedder.model), KbDocument.is_active.is_(True))
        .order_by(KbChunk.embedding.cosine_distance(query_vec))
        .limit(k)
    ).all()
    parts: list[str] = []
    used: dict[int, str] = {}
    left = k * CHUNK_TARGET  # characters; older, longer chunks fill it with fewer passages
    for chunk in rows:
        if left <= 0:
            break
        body = chunk.body[:left]
        scope = "shared" if chunk.store_id is None else "store"
        parts.append(f"--- {chunk.title} ({scope}) ---\n{body}")
        used.setdefault(chunk.document_id, chunk.title)
        left -= len(body)
    return "\n\n".join(parts), [{"id": did, "title": title} for did, title in used.items()]
