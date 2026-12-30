"""Audit log: critical changes are recorded (with the actor) and never store secrets."""

import json


def test_critical_changes_are_logged_without_secrets(login, add_user):
    add_user("admin@example.com", role="admin")
    add_user("exec@example.com", role="executive")
    admin = login("admin@example.com")

    assert admin.post("/api/v1/stores", json={"name": "Audit Store"}).status_code == 201
    r = admin.put(
        "/api/v1/settings/llm",
        json={"provider": "openai", "model": "gpt", "base_url": "https://x/v1", "api_key": "sk-SECRET-123"},
    )
    assert r.status_code == 200, r.text

    rows = admin.get("/api/v1/audit").json()
    actions = {row["action"] for row in rows}
    assert "store.create" in actions
    assert "llm.settings" in actions
    assert any(row["actor_email"] == "admin@example.com" for row in rows)  # attributed to the actor
    # The API key value must never appear in any audit payload.
    assert "sk-SECRET-123" not in json.dumps(rows)
    llm_row = next(row for row in rows if row["action"] == "llm.settings")
    assert llm_row["data"]["api_key_changed"] is True  # only the fact of change is recorded


def test_audit_log_is_admin_only(login, add_user):
    add_user("exec@example.com", role="executive")
    exec_c = login("exec@example.com")
    assert exec_c.get("/api/v1/audit").status_code == 403


# ---- AI settings are only saved when the embedding model still works with them ----


URL = "/api/v1/settings/llm"
OLLAMA = {"embedding_model": "mxbai-embed-large", "embedding_base_url": "http://ollama:11434/v1", "embedding_api_key": "x"}


def _fake_embeddings(monkeypatch, models):
    """`models` maps an endpoint to the embedding models it has. Returns the log of checks made."""
    import httpx2 as httpx
    import openai

    import app.kb_index as kb_index

    checks = []

    def embed(self, texts, input_type="passage"):
        checks.append((self.where, self.model))
        request = httpx.Request("POST", "http://x")
        if self.where not in models:
            raise openai.APIConnectionError(request=request)
        if self.model not in models[self.where]:
            raise openai.NotFoundError("no such model", response=httpx.Response(404, request=request), body=None)
        return [[1.0, 2.0]]

    def init(self, cfg, **options):
        self.where, self.model = cfg.base_url, cfg.model

    monkeypatch.setattr(kb_index.Embedder, "__init__", init)
    monkeypatch.setattr(kb_index.Embedder, "embed", embed)
    return checks


def test_a_chat_provider_without_the_embedding_model_is_not_saved(login, monkeypatch):
    checks = _fake_embeddings(monkeypatch, {"http://nvidia/v1": ["nv-embed"], "http://ollama:11434/v1": ["mxbai-embed-large"]})
    admin = login("boss@example.com")
    nvidia = {"provider": "openai", "model": "nemotron", "base_url": "http://nvidia/v1", "api_key": "k"}
    assert admin.put(URL, json={**nvidia, "embedding_model": "nv-embed"}).status_code == 200

    # The embeddings silently shared the chat endpoint, so switching chat would have broken them.
    r = admin.put(URL, json={"provider": "openai", "model": "gpt", "base_url": "http://openai/v1"})
    assert r.status_code == 400 and r.json()["code"] == "embedding_incompatible"
    assert "did not answer" in r.json()["detail"]
    assert admin.get(URL).json()["model"] == "nemotron"  # nothing changed

    r = admin.put(URL, json={**nvidia, "embedding_model": "mxbai-embed-large"})
    assert r.status_code == 400 and "has no embedding model called" in r.json()["detail"]
    assert admin.get(URL).json()["embedding_model"] == "nv-embed"

    # With its own endpoint the embedding model does not depend on the chat provider any more.
    r = admin.put(URL, json={"provider": "openai", "model": "gpt", "base_url": "http://openai/v1", **OLLAMA})
    assert r.status_code == 200 and checks[-1] == ("http://ollama:11434/v1", "mxbai-embed-large")


def test_embeddings_are_not_checked_when_off_or_when_nothing_relevant_changed(login, monkeypatch):
    models = {"http://ollama:11434/v1": ["mxbai-embed-large"]}
    checks = _fake_embeddings(monkeypatch, models)
    admin = login("boss@example.com")
    chat = {"provider": "openai", "model": "gpt", "base_url": "http://openai/v1"}
    assert admin.put(URL, json={**chat, "api_key": "k"}).status_code == 200
    assert checks == []  # no embedding model set

    assert admin.put(URL, json={**chat, **OLLAMA}).status_code == 200
    models.clear()  # Ollama goes down
    assert admin.put(URL, json={**chat, "apply_priority": False}).status_code == 200
    assert len(checks) == 1  # flipping the priority switch does not depend on Ollama
    assert admin.put(URL, json={**chat, "model": "gpt-2"}).status_code == 400
    assert admin.put(URL, json={**chat, "model": "gpt-2", "embedding_model": ""}).status_code == 200


def test_drafts_can_be_limited_to_tickets_someone_opens(login):
    from app.db import SessionLocal
    from app.models import Suggestion, Ticket

    from fakes import build_message
    from test_m2 import do_ingest, make_address, make_mailbox, make_store

    admin = login("boss@example.com")
    chat = {"provider": "openai", "model": "gpt", "base_url": "http://openai/v1"}
    assert admin.put(URL, json={**chat, "api_key": "k"}).json()["draft_every_mail"] is True
    with SessionLocal() as db:
        store, mailbox = make_store(db), make_mailbox(db)
        make_address(db, mailbox, store, "support@store.com", default=True)
        do_ingest(db, mailbox, build_message("a", thread_id="a"))
        assert db.query(Suggestion).count() == 1  # as before: every mail

        assert admin.put(URL, json={**chat, "draft_every_mail": False}).json()["draft_every_mail"] is False
        db.expire_all()
        assert db.query(Suggestion).count() == 0  # the backlog is dropped
        do_ingest(db, mailbox, build_message("b", thread_id="b"))
        assert db.query(Suggestion).count() == 0
        opened = db.query(Ticket).filter_by(gmail_thread_id="b").one().id

        assert admin.get(f"/api/v1/tickets/{opened}/suggestion").json()["status"] == "pending"
        db.expire_all()
        assert [s.ticket_id for s in db.query(Suggestion)] == [opened]
        # Saving other settings leaves the switch and the queued draft alone.
        assert admin.put(URL, json=chat).json()["draft_every_mail"] is False
        assert db.query(Suggestion).count() == 1


def test_answer_tuning_is_saved_used_and_put_back(login, monkeypatch):
    from app import kb_index
    from app.db import SessionLocal
    from app.llm import get_config
    from app.models import KbDocument

    from test_p5 import FakeEmbedder

    admin = login("boss@example.com")
    chat = {"provider": "openai", "model": "gpt", "base_url": "http://openai/v1"}
    first = admin.put(URL, json={**chat, "api_key": "k"}).json()
    assert (first["temperature"], first["max_tokens"], first["kb_passages"]) == (None, 8000, 24)

    assert admin.put(URL, json={**chat, "temperature": 0, "max_tokens": 1500, "kb_passages": 3}).status_code == 200
    saved = admin.put(URL, json=chat).json()  # left out = kept, and 0 is a real choice, not "blank"
    assert (saved["temperature"], saved["max_tokens"], saved["kb_passages"]) == (0, 1500, 3)
    with SessionLocal() as db:
        cfg = get_config(db)
        assert (cfg.temperature, cfg.max_tokens) == (0, 1500)
        monkeypatch.setattr(kb_index, "get_embedder", lambda _db: FakeEmbedder())
        for i in range(5):
            doc = KbDocument(title=f"Doc {i}", body_text="Refund rules.")
            db.add(doc)
            db.flush()
            kb_index.reindex_document(db, doc)
        db.commit()
        kb_index.embed_pending_chunks(db)
        assert len(kb_index.retrieve(db, None, "refund", FakeEmbedder())[1]) == 3

    back = admin.put(URL, json={**chat, "temperature": None, "max_tokens": None, "kb_passages": None}).json()
    assert (back["temperature"], back["max_tokens"], back["kb_passages"]) == (None, 8000, 24)
    for wrong in ({"temperature": 3}, {"max_tokens": 10}, {"kb_passages": 0}):
        assert admin.put(URL, json={**chat, **wrong}).status_code == 422
