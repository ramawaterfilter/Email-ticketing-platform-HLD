import pytest

from app.db import SessionLocal
from app.gmail.send import send_reply
from app.llm import SuggestionResult, build_prompt, generate_suggestion
from app.models import KbDocument, Message, Store, Suggestion, Ticket
from app.worker import run_suggestions_once

from fakes import FakeGmail, build_message
from test_m2 import do_ingest, make_address, make_exec, make_mailbox, make_store

BOSS = "boss@example.com"


@pytest.fixture
def db():
    with SessionLocal() as session:
        yield session


class FakeSuggester:
    def __init__(self, result=None, raise_exc=None):
        self.result = result
        self.raise_exc = raise_exc
        self.last_system = None
        self.last_user = None

    def suggest(self, *, system, user_text):
        self.last_system = system
        self.last_user = user_text
        if self.raise_exc:
            raise self.raise_exc
        return self.result or SuggestionResult(
            category="order_status", priority="normal", sentiment="neutral", language="en",
            summary="Customer asks where their order is.", suggested_reply="Your order ships tomorrow.",
            missing_info=[],
        )


def seed(db):
    store = make_store(db)
    store.ai_guidance = "Be warm and concise. Offer free replacement within 1 year."
    mailbox = make_mailbox(db)
    make_address(db, mailbox, store, "support@store.com", default=True)
    db.commit()
    return store, mailbox


def seed_ticket(db):
    store, mailbox = seed(db)
    do_ingest(db, mailbox, build_message("m1", thread_id="t1", subject="Where is my order", body_text="No tracking yet"))
    return store, mailbox, db.query(Ticket).one()


def enable_llm(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "anthropic_api_key", "test-key")


# ---- context assembly ----


def test_prompt_includes_store_guidance_and_its_documents_only(db):
    store, mailbox, ticket = seed_ticket(db)
    other = make_store(db, "Other Store")
    db.add_all([
        KbDocument(store_id=store.id, title="Returns", body_text="Returns accepted within 30 days."),
        KbDocument(store_id=None, title="Product manual", body_text="The RO filter installs under the sink."),
        KbDocument(store_id=other.id, title="Other policy", body_text="SECRET OTHER STORE TERMS"),
    ])
    db.commit()

    system, user_text, meta = build_prompt(db, ticket, store)
    blob = "\n".join(b["text"] for b in system)
    assert "Be warm and concise" in blob
    assert "Returns accepted within 30 days" in blob
    assert "installs under the sink" in blob  # shared doc included
    assert "SECRET OTHER STORE" not in blob  # another store's doc never leaks
    assert {d["title"] for d in meta["documents"]} == {"Returns", "Product manual"}
    assert "Where is my order" in user_text


def test_prompt_notes_when_no_documents_on_file(db):
    store, mailbox, ticket = seed_ticket(db)
    system, _, meta = build_prompt(db, ticket, store)
    assert meta["documents"] == []
    assert "No store policy documents" in system[1]["text"]


# ---- suggestion generation ----


def test_generate_suggestion_fills_the_row(db):
    store, mailbox, ticket = seed_ticket(db)
    s = Suggestion(message_id=db.query(Message).one().id, ticket_id=ticket.id, store_id=store.id)
    db.add(s)
    db.commit()

    generate_suggestion(db, s, FakeSuggester())
    db.refresh(s)
    assert s.status == "ready"
    assert s.suggested_reply == "Your order ships tomorrow."
    assert s.category == "order_status" and s.priority == "normal"


def test_ai_priority_sets_ticket_priority(db):
    store, mailbox, ticket = seed_ticket(db)
    assert ticket.priority == "normal"
    s = Suggestion(message_id=db.query(Message).one().id, ticket_id=ticket.id, store_id=store.id)
    db.add(s)
    db.commit()

    result = SuggestionResult(category="leak", priority="urgent", sentiment="negative", language="en",
                              summary="leak", suggested_reply="we'll help", missing_info=[])
    generate_suggestion(db, s, FakeSuggester(result=result))
    db.refresh(ticket)
    assert ticket.priority == "urgent"
    assert any(e.type == "priority_changed" and e.data.get("by_ai") for e in ticket_events(db, ticket.id))


def test_ai_priority_does_not_override_a_manual_priority(db):
    store, mailbox, ticket = seed_ticket(db)
    ticket.priority = "low"  # an agent set it by hand
    db.commit()
    s = Suggestion(message_id=db.query(Message).one().id, ticket_id=ticket.id, store_id=store.id)
    db.add(s)
    db.commit()

    result = SuggestionResult(category="leak", priority="urgent", sentiment="negative", language="en",
                              summary="leak", suggested_reply="x", missing_info=[])
    generate_suggestion(db, s, FakeSuggester(result=result))
    db.refresh(ticket)
    assert ticket.priority == "low"  # untouched


def test_ai_priority_can_be_turned_off(db):
    from app.models import Setting

    db.merge(Setting(key="llm", value={"apply_priority": False}))
    db.commit()
    store, mailbox, ticket = seed_ticket(db)
    s = Suggestion(message_id=db.query(Message).one().id, ticket_id=ticket.id, store_id=store.id)
    db.add(s)
    db.commit()

    result = SuggestionResult(category="leak", priority="urgent", sentiment="negative", language="en",
                              summary="leak", suggested_reply="x", missing_info=[])
    generate_suggestion(db, s, FakeSuggester(result=result))
    db.refresh(ticket)
    assert ticket.priority == "normal"  # toggle off → not applied


def ticket_events(db, ticket_id):
    from app.models import TicketEvent

    return db.query(TicketEvent).filter_by(ticket_id=ticket_id).all()


def test_generate_suggestion_records_failure_without_raising(db):
    store, mailbox, ticket = seed_ticket(db)
    s = Suggestion(message_id=db.query(Message).one().id, ticket_id=ticket.id, store_id=store.id)
    db.add(s)
    db.commit()

    generate_suggestion(db, s, FakeSuggester(raise_exc=RuntimeError("model down")))
    db.refresh(s)
    assert s.status == "failed" and "model down" in s.error


# ---- enqueue + worker ----


def test_customer_message_enqueues_a_suggestion_when_llm_enabled(db, monkeypatch):
    enable_llm(monkeypatch)
    store, mailbox = seed(db)
    do_ingest(db, mailbox, build_message("m1", thread_id="t1"))
    assert db.query(Suggestion).filter_by(status="pending").count() == 1


def test_no_suggestion_when_llm_disabled(db):
    store, mailbox = seed(db)
    do_ingest(db, mailbox, build_message("m1", thread_id="t1"))
    assert db.query(Suggestion).count() == 0


def test_worker_processes_pending_suggestions(db, monkeypatch):
    enable_llm(monkeypatch)
    store, mailbox = seed(db)
    do_ingest(db, mailbox, build_message("m1", thread_id="t1"))

    processed = run_suggestions_once(factory=lambda: FakeSuggester())
    assert processed == 1
    assert db.query(Suggestion).filter_by(status="ready").count() == 1


# ---- API ----


def test_kb_crud_and_store_scope(login, db):
    store = make_store(db)
    admin = login(BOSS)
    r = admin.post("/api/v1/kb", json={"title": "Warranty", "store_id": store.id, "body_text": "1 year warranty."})
    assert r.status_code == 201 and r.json()["char_count"] == len("1 year warranty.")
    doc_id = r.json()["id"]

    assert admin.post("/api/v1/kb", json={"title": "x", "body_text": ""}).json()["code"] == "empty"
    assert admin.post("/api/v1/kb", json={"title": "x", "store_id": 999, "body_text": "y"}).json()["code"] == "unknown_store"
    assert len(admin.get("/api/v1/kb").json()) == 1
    assert admin.patch(f"/api/v1/kb/{doc_id}", json={"is_active": False}).json()["is_active"] is False
    assert admin.delete(f"/api/v1/kb/{doc_id}").status_code == 204
    assert admin.get("/api/v1/kb").json() == []


def test_executive_can_read_but_not_manage_kb(login, db):
    make_exec(db, "e1@example.com")
    ex = login("e1@example.com")
    assert ex.get("/api/v1/kb").status_code == 200  # staff may view the knowledge base
    assert ex.post("/api/v1/kb", json={"title": "x", "body_text": "y"}).status_code == 403  # but not change it


def test_suggestion_endpoint_and_rating(login, db):
    store, mailbox, ticket = seed_ticket(db)
    msg_id = db.query(Message).one().id
    s = Suggestion(message_id=msg_id, ticket_id=ticket.id, store_id=store.id, status="ready",
                   suggested_reply="Hi there", summary="asks about order")
    db.add(s)
    db.commit()

    admin = login(BOSS)
    got = admin.get(f"/api/v1/tickets/{ticket.id}/suggestion").json()
    assert got["suggested_reply"] == "Hi there" and got["status"] == "ready"

    rated = admin.post(f"/api/v1/tickets/{ticket.id}/suggestion/{s.id}/rating", json={"rating": 1})
    assert rated.status_code == 200 and rated.json()["rating"] == 1


def test_reply_records_what_was_sent_against_the_draft(db):
    store, mailbox, ticket = seed_ticket(db)
    msg_id = db.query(Message).one().id
    s = Suggestion(message_id=msg_id, ticket_id=ticket.id, store_id=store.id, status="ready",
                   suggested_reply="draft text")
    db.add(s)
    db.commit()
    agent = make_exec(db, "a@example.com")

    send_reply(db, ticket, agent.id, body_text="Edited final reply", cc=[], client_request_id="req-0001",
               last_seen_message_id=None, resolve=False, client=FakeGmail())
    db.refresh(s)
    assert s.final_sent_text == "Edited final reply"


def test_extract_plain_text():
    from app.llm import extract_text

    assert "hello world" in extract_text("notes.txt", "text/plain", b"hello world")
    assert "a,b,c" in extract_text("data.csv", "text/csv", b"a,b,c\n1,2,3")


def test_llm_provider_config_roundtrip_hides_key(login, db):
    from app.crypto import decrypt
    from app.models import Setting

    admin = login(BOSS)
    r = admin.put("/api/v1/settings/llm", json={"provider": "openai", "model": "gpt-4o",
                                                "base_url": "https://api.openai.com/v1", "api_key": "sk-secret"})
    assert r.status_code == 200
    b = r.json()
    assert b["provider"] == "openai" and b["model"] == "gpt-4o" and b["configured"] is True
    assert "api_key" not in b and "api_key_enc" not in b  # secret never exposed

    db.expire_all()
    assert decrypt(db.get(Setting, "llm").value["api_key_enc"]) == "sk-secret"

    # Saving again without a key keeps the stored one.
    r2 = admin.put("/api/v1/settings/llm", json={"provider": "openai", "model": "gpt-4o-mini"})
    assert r2.json()["configured"] is True and r2.json()["model"] == "gpt-4o-mini"
    # Empty key clears and disables.
    r3 = admin.put("/api/v1/settings/llm", json={"provider": "openai", "api_key": ""})
    assert r3.json()["configured"] is False


def test_build_suggester_selects_provider(db):
    from app.crypto import encrypt
    from app.llm import AnthropicSuggester, OpenAISuggester, build_suggester
    from app.models import Setting

    db.merge(Setting(key="llm", value={"provider": "openai", "model": "gpt-4o",
                                       "base_url": "https://x/v1", "api_key_enc": encrypt("k")}))
    db.commit()
    assert isinstance(build_suggester(db), OpenAISuggester)

    db.merge(Setting(key="llm", value={"provider": "anthropic", "model": "claude-opus-5-5",
                                       "api_key_enc": encrypt("k")}))
    db.commit()
    assert isinstance(build_suggester(db), AnthropicSuggester)


def test_is_enabled_is_off_without_config(db):
    from app.llm import is_enabled

    assert is_enabled(db) is False  # no DB config and no env key in tests


def test_extract_json_handles_fences_and_prose():
    from app.llm import _extract_json

    assert _extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert _extract_json('Sure! {"a": 1, "b": "x"} done') == {"a": 1, "b": "x"}
    assert _extract_json('{"a": 1}') == {"a": 1}


def test_openai_result_coercion_is_tolerant():
    import pytest as _pytest

    from app.llm import _coerce_result

    # A model that used "draft" and odd casing still parses.
    r = _coerce_result({"draft": "hello there", "priority": "URGENT", "sentiment": "Negative",
                        "category": "x", "missing_info": "order number"})
    assert r.suggested_reply == "hello there" and r.priority == "urgent" and r.sentiment == "negative"
    assert r.missing_info == ["order number"]
    # An unknown priority falls back to a safe default.
    r2 = _coerce_result({"reply": "hi", "priority": "P1"})
    assert r2.priority == "normal" and r2.language == "en"
    # No reply text at all is an error (the draft is the essential output).
    with _pytest.raises(ValueError):
        _coerce_result({"summary": "x"})


class FakeShopify:
    def __init__(self, orders):
        self.orders = orders
        self.asked = None

    def orders_for_email(self, email):
        self.asked = email
        return self.orders


def test_prompt_includes_shopify_orders(db):
    from app.llm import build_prompt

    store, mailbox, ticket = seed_ticket(db)
    orders = [{
        "name": "#4821", "created_at": "2026-11-18T00:00:00Z", "financial_status": "paid",
        "fulfillment_status": "fulfilled", "total_price": "2499", "currency": "INR",
        "line_items": [{"quantity": 1, "title": "RO Filter"}],
        "fulfillments": [{"tracking_number": "TRK123", "tracking_url": "http://track/TRK123"}],
        "email": "cust@buyer.com",
    }]
    fake = FakeShopify(orders)
    system, user_text, meta = build_prompt(db, ticket, store, fake)
    assert "#4821" in user_text and "TRK123" in user_text and "RO Filter" in user_text
    assert meta["orders"] == 1
    assert fake.asked == "cust@buyer.com"  # looked up by the sender's email only


def test_prompt_includes_similar_past_tickets(db):
    from app.gmail.send import send_reply
    from app.llm import build_prompt

    store, mailbox = seed(db)
    agent = make_exec(db, "a@example.com")
    # A resolved past ticket about a leaking filter, with the team's answer.
    do_ingest(db, mailbox, build_message("old", thread_id="old", subject="Filter leaking from base",
                                         body_text="water leaking"))
    old = db.query(Ticket).one()
    send_reply(db, old, agent.id, body_text="Please send a photo and we'll replace it.", cc=[],
               client_request_id="req-old01", last_seen_message_id=None, resolve=True, client=FakeGmail())

    # A new ticket on the same theme.
    do_ingest(db, mailbox, build_message("new", thread_id="new", subject="Filter leaking again",
                                         body_text="still leaks"))
    new = db.query(Ticket).filter(Ticket.gmail_thread_id == "new").one()
    _, user_text, meta = build_prompt(db, new, store)
    assert meta["past_tickets"] == 1
    assert "Please send a photo" in user_text


def test_generate_suggestion_passes_shopify(db):
    store, mailbox, ticket = seed_ticket(db)
    s = Suggestion(message_id=db.query(Message).one().id, ticket_id=ticket.id, store_id=store.id)
    db.add(s)
    db.commit()
    fake_shop = FakeShopify([{"name": "#99", "line_items": [], "email": "cust@buyer.com"}])
    generate_suggestion(db, s, FakeSuggester(), shopify_factory=lambda store: fake_shop)
    assert fake_shop.asked == "cust@buyer.com" and s.status == "ready"


def test_shopify_connect_roundtrip_hides_token(login, db):
    from app.crypto import decrypt

    store = make_store(db)
    admin = login(BOSS)
    r = admin.patch(f"/api/v1/stores/{store.id}",
                    json={"shopify_domain": "rama.myshopify.com", "shopify_token": "shpat_secret"})
    assert r.status_code == 200
    body = r.json()
    assert body["shopify_domain"] == "rama.myshopify.com" and body["shopify_connected"] is True
    assert "shopify_token" not in body and "shopify_token_enc" not in body  # secret never exposed

    db.expire_all()
    assert decrypt(db.get(Store, store.id).shopify_token_enc) == "shpat_secret"  # stored encrypted

    # Clearing it disconnects.
    cleared = admin.patch(f"/api/v1/stores/{store.id}", json={"shopify_token": ""})
    assert cleared.json()["shopify_connected"] is False


def test_kb_upload_extracts_file_text(login, db):
    store = make_store(db)
    admin = login(BOSS)
    r = admin.post(
        "/api/v1/kb/upload",
        data={"title": "Shipping policy", "store_id": str(store.id)},
        files={"file": ("shipping.txt", b"We ship within 2 business days.", "text/plain")},
    )
    assert r.status_code == 201
    assert r.json()["filename"] == "shipping.txt" and r.json()["char_count"] > 0
    # empty / unreadable file is rejected
    bad = admin.post("/api/v1/kb/upload", data={"title": "x"}, files={"file": ("e.txt", b"   ", "text/plain")})
    assert bad.status_code == 400 and bad.json()["code"] == "no_text"


def _openai_client(calls, reply, *, rejects, base_url=""):
    """A stand-in OpenAI client whose model refuses the parameters named in `rejects`."""
    from types import SimpleNamespace as NS

    def create(**kw):
        calls.append(kw)
        for name, message in rejects.items():
            if name in kw:
                raise RuntimeError(message)
        if kw.get("stream"):  # in two pieces, with an empty one in front as real providers send
            half = len(reply) // 2
            return iter([NS(choices=[NS(delta=NS(content=c))]) for c in (None, reply[:half], reply[half:])])
        return NS(choices=[NS(message=NS(content=reply))])

    return NS(base_url=base_url, chat=NS(completions=NS(create=create)))


NEEDS_NEW_NAME = "Unsupported parameter: 'max_tokens' is not supported with this model. Use 'max_completion_tokens' instead."


def test_models_that_want_max_completion_tokens_work(monkeypatch):
    import openai

    from app import llm

    calls = []
    reply = '{"suggested_reply": "Hello"}'
    fake = _openai_client(calls, reply, rejects={"max_tokens": NEEDS_NEW_NAME})
    monkeypatch.setattr(openai, "OpenAI", lambda **kw: fake)

    assert llm._chat_text(llm.LlmConfig("openai", "new-model", None, "k"), "system", "question") == reply
    assert "max_tokens" not in calls[-1] and calls[-1]["max_completion_tokens"] == 8000

    result = llm.OpenAISuggester("k", None, "new-model").suggest(system=[{"type": "text", "text": "s"}], user_text="u")
    assert result.suggested_reply == "Hello"
    assert calls[-1]["max_completion_tokens"] == 8000 and "response_format" in calls[-1]


def test_other_providers_keep_max_tokens_and_other_errors_are_not_retried(monkeypatch):
    import openai
    import pytest

    from app import llm

    cfg = llm.LlmConfig("openai", "nvidia/x", "https://example.com/v1", "k")
    calls = []
    monkeypatch.setattr(openai, "OpenAI", lambda **kw: _openai_client(calls, "ok", rejects={}))
    assert llm._chat_text(cfg, "s", "q") == "ok"
    assert len(calls) == 1 and calls[0]["max_tokens"] == 8000

    calls.clear()
    monkeypatch.setattr(openai, "OpenAI", lambda **kw: _openai_client(calls, "ok", rejects={"max_tokens": "Invalid API key"}))
    with pytest.raises(RuntimeError, match="Invalid API key"):
        llm._chat_text(cfg, "s", "q")
    assert len(calls) == 1


def test_hidden_thinking_is_kept_short_where_the_provider_allows_it():
    from app.llm import _openai_chat

    def options(base_url, model, fast=True, rejects=None):
        calls = []
        client = _openai_client(calls, "ok", rejects=rejects or {}, base_url=base_url)
        _openai_chat(client, model, [], 100, fast=fast)
        return calls

    thinking_off = {"chat_template_kwargs": {"enable_thinking": False}}
    assert options("https://integrate.api.nvidia.com/v1/", "a")[0]["extra_body"] == thinking_off
    assert options("https://api.openai.com/v1/", "b")[0]["reasoning_effort"] == "low"
    assert "reasoning_effort" not in options("https://api.openai.com/v1/", "b", fast=False)[0]  # switched off
    unknown = options("https://api.groq.com/openai/v1/", "c")[0]
    assert "reasoning_effort" not in unknown and "extra_body" not in unknown

    # A model that takes neither name: both are sorted out once, and remembered for the next call.
    refuses = {"max_tokens": NEEDS_NEW_NAME, "reasoning_effort": "Unrecognized request argument supplied: reasoning_effort"}
    assert len(options("https://api.openai.com/v1/", "picky", rejects=refuses)) == 3
    again = options("https://api.openai.com/v1/", "picky", rejects=refuses)
    assert len(again) == 1 and again[0]["max_completion_tokens"] == 100


def test_chat_answer_is_streamed_with_its_sources(login, monkeypatch):
    import json

    from app import llm

    cfg = llm.LlmConfig("openai", "m", None, "k")
    monkeypatch.setattr(llm, "kb_question_prompt", lambda db, q: (cfg, "system", "prompt", [{"id": 1, "title": "Refunds"}]))

    def pieces(cfg, system, question, **_):
        yield "30 "
        yield "days"
        raise RuntimeError("connection lost")

    monkeypatch.setattr(llm, "_chat_stream", pieces)
    r = login(BOSS).post("/api/v1/kb/ask/stream", json={"question": "How long?"})
    assert r.headers["content-type"].startswith("text/event-stream")
    events = [json.loads(line.removeprefix("data: ")) for line in r.text.split("\n\n") if line]
    assert events[:3] == [{"sources": [{"id": 1, "title": "Refunds"}]}, {"text": "30 "}, {"text": "days"}]
    assert "connection lost" in events[3]["error"]

    def broken(cfg, system, question, **_):
        raise RuntimeError("quota")
        yield

    monkeypatch.setattr(llm, "_chat_stream", broken)
    r = login(BOSS).post("/api/v1/kb/ask/stream", json={"question": "How long?"})
    assert r.status_code == 502 and "quota" in r.json()["detail"]

    # All thinking and no answer: say so instead of showing an empty bubble.
    monkeypatch.setattr(llm, "_chat_stream", lambda *a, **kw: iter(()))
    r = login(BOSS).post("/api/v1/kb/ask/stream", json={"question": "How long?"})
    assert r.status_code == 502 and "no answer" in r.json()["detail"]


def test_quick_answers_do_not_vary_and_a_model_may_refuse_that():
    from app.llm import _openai_chat, _temperature

    def calls_for(model, fast=True, rejects=None, chosen=None):
        calls = []
        client = _openai_client(calls, "ok", rejects=rejects or {})
        _openai_chat(client, model, [], 100, fast=fast, **_temperature(chosen, fast))
        return calls

    assert calls_for("steady")[0]["temperature"] == 0
    assert "temperature" not in calls_for("steady", fast=False)[0]
    assert calls_for("steady", fast=False, chosen=0.7)[0]["temperature"] == 0.7  # the admin decides
    refuses = {"temperature": "Unsupported value: 'temperature' does not support 0 with this model."}
    assert len(calls_for("own-default", rejects=refuses)) == 2
    again = calls_for("own-default", rejects=refuses)
    assert len(again) == 1 and "temperature" not in again[0]


def test_drafts_are_written_several_at_once_newest_first(monkeypatch):
    import threading

    import app.worker as worker

    monkeypatch.setattr(worker, "DRAFTS_AT_ONCE", 2)
    monkeypatch.setattr(worker, "SUGGESTIONS_PER_TICK", 2)
    with SessionLocal() as db:
        _store, _mailbox, ticket = seed_ticket(db)
        db.query(Suggestion).delete()
        for i in range(3):
            m = Message(ticket_id=ticket.id, mailbox_id=ticket.mailbox_id, direction="inbound", body_text=f"mail {i}")
            db.add(m)
            db.flush()
            db.add(Suggestion(message_id=m.id, ticket_id=ticket.id, store_id=ticket.store_id))
        db.commit()

    together = threading.Barrier(2, timeout=10)  # breaks unless two drafts really run side by side

    class Both(FakeSuggester):
        def suggest(self, **kw):
            together.wait()
            return super().suggest(**kw)

    assert worker.run_suggestions_once(factory=lambda: Both()) == 2
    with SessionLocal() as db:
        assert [s.status for s in db.query(Suggestion).order_by(Suggestion.id)] == ["pending", "ready", "ready"]


def test_a_quick_answer_with_made_up_numbers_is_written_again_with_care(monkeypatch):
    from app import llm

    asked = []

    def chat(cfg, system, prompt):
        asked.append((cfg.fast, prompt))
        return "• Order 102345 was delivered on 12 March\n• Next: nothing" if cfg.fast else "• Tap is leaking\n• Next: the agent has to reply"

    monkeypatch.setattr(llm, "_chat_text", chat)
    cfg = llm.LlmConfig("openai", "m", None, "k")
    thread = [("CUSTOMER Li", "My tap is leaking since yesterday.")]
    assert llm.summarize_thread(cfg, "Tap", thread) == ["Tap is leaking", "Next: the agent has to reply"]
    assert [fast for fast, _ in asked] == [True, False]
    assert "1 email and nothing else; nobody has replied" in asked[0][1]

    asked.clear()
    assert len(llm.summarize_thread(cfg, "Order 102345", [("AGENT", "Delivered on 12 March")])) == 2
    assert len(asked) == 1  # every number is in the thread, so the quick answer stands

    drafts = {True: "It costs 8.99.", False: "I will check the cost."}
    s = llm.OpenAISuggester("k", None, "m")
    monkeypatch.setattr(s, "_draft", lambda system, user, fast: SuggestionResult(
        category="c", priority="normal", sentiment="neutral", language="en", summary="", missing_info=[],
        suggested_reply=drafts[fast]))
    policy = [{"type": "text", "text": "No price on file."}]
    assert s.suggest(system=policy, user_text="cost?").suggested_reply == "I will check the cost."
    assert s.suggest(system=policy, user_text="Is it 8.99?").suggested_reply == "It costs 8.99."


class LimitReached(Exception):
    status_code = 429


OPENAI_429 = "Error code: 429 - Rate limit reached for gpt in organization org-SECRET on TPM: Used 99332. Please try again in "


def test_a_used_up_limit_is_explained_without_the_raw_error():
    from app.llm import explain

    text = explain(LimitReached(OPENAI_429 + "15h15m37.985s. Visit"))
    assert "about 15 h 15 min" in text and "billing" in text and "org-SECRET" not in text
    assert "about 43 min" in explain(LimitReached(OPENAI_429 + "43m20.637s."))
    assert "frees up" not in explain(LimitReached(OPENAI_429 + "820ms."))
    assert explain(RuntimeError("boom")) == "boom"

    class NotFound(Exception):
        status_code = 404

    assert "model name" in explain(NotFound("Error code: 404")) and "/v1" in explain(NotFound("Error code: 404"))


def test_drafts_wait_for_the_limit_instead_of_failing_for_good(db, monkeypatch):
    import app.worker as worker

    monkeypatch.setattr(worker, "_drafting_resumes_at", 0.0)
    _store, _mailbox, ticket = seed_ticket(db)
    db.query(Suggestion).delete()
    message = db.query(Message).filter_by(ticket_id=ticket.id).first()
    db.add(Suggestion(message_id=message.id, ticket_id=ticket.id, store_id=ticket.store_id))
    db.commit()

    calls = []

    def limited():
        calls.append(1)
        return FakeSuggester(raise_exc=LimitReached(OPENAI_429 + "43m20.637s."))

    assert run_suggestions_once(factory=limited) == 0
    draft = db.query(Suggestion).one()
    assert draft.status == "pending" and "limit is used up" in draft.error
    assert run_suggestions_once(factory=limited) == 0 and len(calls) == 1  # resting, the provider is left alone

    monkeypatch.setattr(worker, "_drafting_resumes_at", 0.0)  # the pause is over and the limit was raised
    assert run_suggestions_once(factory=lambda: FakeSuggester()) == 1
    db.expire_all()
    assert db.query(Suggestion).one().status == "ready" and db.query(Suggestion).one().error is None
