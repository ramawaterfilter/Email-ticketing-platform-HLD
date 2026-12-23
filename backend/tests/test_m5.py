import pytest
from fastapi.testclient import TestClient

from app.db import SessionLocal
from app.gmail.sync import backfill_mailbox
from app.main import app
from app.models import Mailbox, Message, Ticket
from app.worker import run_sync_once

from fakes import FakeGmail, build_message
from test_m2 import make_address, make_mailbox, make_store

HEADERS = {"X-Requested-With": "desk"}


@pytest.fixture
def db():
    with SessionLocal() as session:
        yield session


def seed(db):
    store = make_store(db)
    mailbox = make_mailbox(db)
    make_address(db, mailbox, store, "support@store.com", default=True)
    return store, mailbox


def test_backfill_imports_recent_mail(db):
    store, mailbox = seed(db)
    gmail = FakeGmail()
    for i in range(3):
        gmail.add(build_message(f"old{i}", thread_id=f"t{i}", subject=f"Older {i}"))

    backfill_mailbox(db, mailbox, gmail)
    db.refresh(mailbox)
    assert mailbox.backfilled_at is not None
    assert db.query(Ticket).count() == 3


def test_worker_backfills_then_syncs_without_duplicates(db):
    store, mailbox = seed(db)
    mailbox.last_history_id = None
    db.commit()
    gmail = FakeGmail()
    for i in range(3):
        gmail.add(build_message(f"m{i}", thread_id=f"t{i}"))

    run_sync_once(factory=lambda m: gmail)
    db.expire_all()
    assert db.get(Mailbox, mailbox.id).backfilled_at is not None
    assert db.query(Message).count() == 3

    run_sync_once(factory=lambda m: gmail)  # second tick must not re-import
    assert db.query(Message).count() == 3


def test_health_sync_reports_stale_mailboxes(db):
    from datetime import datetime, timedelta, timezone

    client = TestClient(app, headers=HEADERS)
    assert client.get("/api/v1/health/sync").json()["ok"] is True  # no mailboxes yet

    store, mailbox = seed(db)
    db.query(Mailbox).update(
        {
            Mailbox.last_sync_at: datetime.now(timezone.utc) - timedelta(minutes=20),
            Mailbox.created_at: datetime.now(timezone.utc) - timedelta(hours=1),
        }
    )
    db.commit()
    assert client.get("/api/v1/health/sync").status_code == 503

    db.query(Mailbox).update({Mailbox.last_sync_at: datetime.now(timezone.utc)})
    db.commit()
    r = client.get("/api/v1/health/sync")
    assert r.status_code == 200 and r.json()["ok"] is True


def test_activating_sets_backfill_days(login, db):
    from test_m2 import make_address as _  # noqa: F401

    store, mailbox = seed(db)
    mailbox.status = "pending"
    db.commit()
    admin = login("boss@example.com")
    r = admin.patch(f"/api/v1/mailboxes/{mailbox.id}", json={"status": "active", "backfill_days": 14})
    assert r.status_code == 200
    db.expire_all()
    fresh = db.get(Mailbox, mailbox.id)
    assert fresh.status == "active" and fresh.backfill_days == 14 and fresh.backfilled_at is None


def test_import_older_mail_requeues_the_backfill_without_duplicates(login, db):
    store, mailbox = seed(db)
    gmail = FakeGmail()
    gmail.add(build_message("recent"))
    run_sync_once(factory=lambda m: gmail)  # first backfill + sync
    db.expire_all()
    assert db.get(Mailbox, mailbox.id).backfilled_at is not None

    gmail.add(build_message("older", thread_id="older"))  # mail the first import did not cover
    db.query(Mailbox).update({Mailbox.last_history_id: "999"})  # so the plain sync would not see it
    db.commit()

    admin = login("boss@example.com")
    r = admin.post(f"/api/v1/mailboxes/{mailbox.id}/import", json={"days": 60})
    assert r.status_code == 200 and r.json()["backfill_days"] == 60 and r.json()["backfilled_at"] is None
    assert admin.post(f"/api/v1/mailboxes/{mailbox.id}/import", json={"days": 366}).status_code == 422

    run_sync_once(factory=lambda m: gmail)  # the worker's next tick runs the queued import
    db.expire_all()
    assert db.get(Mailbox, mailbox.id).backfilled_at is not None
    assert db.query(Message).count() == 2  # "older" came in, "recent" was not duplicated


def test_import_older_mail_needs_an_active_mailbox(login, db):
    store, mailbox = seed(db)
    mailbox.status = "pending"
    db.commit()
    r = login("boss@example.com").post(f"/api/v1/mailboxes/{mailbox.id}/import", json={"days": 30})
    assert r.status_code == 409


def test_new_mailboxes_default_to_a_15_day_import(db):
    mailbox = Mailbox(google_email="fresh@store.com")
    db.add(mailbox)
    db.commit()
    assert mailbox.backfill_days == 15


def test_removing_an_account_deletes_its_tickets_but_not_another_accounts(login, db):
    from app.models import AuditLog, Customer, SupportAddress

    store, mailbox = seed(db)
    other = make_mailbox(db, "other@store.com")
    make_address(db, other, store, "other@store.com", default=True)
    gmail = FakeGmail()
    gmail.add(build_message("a1", thread_id="a1", from_addr="only-here@buyer.com"))
    gmail.add(build_message("a2", thread_id="a2", from_addr="both@buyer.com"))
    other_gmail = FakeGmail("other@store.com")
    other_gmail.add(build_message("b1", thread_id="b1", from_addr="both@buyer.com", to="other@store.com"))
    mailbox_id, other_id = mailbox.id, other.id
    clients = {mailbox_id: gmail, other_id: other_gmail}
    run_sync_once(factory=lambda m: clients[m.id])
    assert db.query(Ticket).count() == 3

    admin = login("boss@example.com")
    url = f"/api/v1/mailboxes/{mailbox_id}"
    assert admin.get(url).json()["ticket_count"] == 2
    assert admin.request("DELETE", url, json={"confirm_email": "wrong@store.com"}).status_code == 400
    assert db.query(Ticket).count() == 3  # a wrong confirmation deletes nothing

    r = admin.request("DELETE", url, json={"confirm_email": "support@store.com"})
    assert r.status_code == 200 and r.json()["tickets_deleted"] == 2
    db.expire_all()
    assert db.get(Mailbox, mailbox_id) is None and db.get(Mailbox, other_id) is not None
    assert db.query(Ticket).count() == 1 and db.query(Message).count() == 1  # the other account is untouched
    assert db.query(SupportAddress).filter_by(mailbox_id=mailbox_id).count() == 0
    emails = {c.email for c in db.query(Customer)}
    assert emails == {"both@buyer.com"}  # still has a ticket elsewhere; the other customer is gone
    assert db.query(AuditLog).filter_by(action="mailbox.delete").count() == 1


def test_only_an_admin_can_remove_an_account(login, db, add_user):
    store, mailbox = seed(db)
    add_user("exec@example.com", "executive")
    r = login("exec@example.com").request(
        "DELETE", f"/api/v1/mailboxes/{mailbox.id}", json={"confirm_email": "support@store.com"}
    )
    assert r.status_code == 403 and db.get(Mailbox, mailbox.id) is not None


def test_import_runs_in_batches_and_fresh_mail_is_synced_first(db):
    store, mailbox = seed(db)
    gmail = FakeGmail()
    for i in range(5):
        gmail.add(build_message(f"old{i}", thread_id=f"old{i}"))
    mailbox.last_history_id = "5"  # connected just now: the plain sync only sees mail after this
    db.commit()

    backfill_mailbox(db, mailbox, gmail, limit=2)
    db.refresh(mailbox)
    assert db.query(Message).count() == 2 and mailbox.backfilled_at is None  # more to do

    # A new mail arrives while the import is still going: the very next tick must bring it in.
    gmail.add(build_message("fresh", thread_id="fresh", subject="Fresh"))
    import app.gmail.sync as sync_module

    old_limit = sync_module.backfill_mailbox.__defaults__
    sync_module.backfill_mailbox.__defaults__ = (1,)
    try:
        run_sync_once(factory=lambda m: gmail)
    finally:
        sync_module.backfill_mailbox.__defaults__ = old_limit
    db.expire_all()
    assert db.query(Ticket).filter_by(subject="Fresh").count() == 1
    assert db.get(Mailbox, mailbox.id).backfilled_at is None  # the import is still not finished

    for _ in range(5):
        run_sync_once(factory=lambda m: gmail)
    db.expire_all()
    assert db.get(Mailbox, mailbox.id).backfilled_at is not None
    assert db.query(Message).count() == 6  # 5 old + 1 fresh, nothing twice


def test_sync_status_reports_the_worst_account(login, db):
    from datetime import datetime, timedelta, timezone

    client = login("boss@example.com")
    assert client.get("/api/v1/sync-status").json()["state"] == "none"

    store, mailbox = seed(db)
    now = datetime.now(timezone.utc)
    mailbox.last_sync_at, mailbox.backfilled_at = now, now
    db.commit()
    body = client.get("/api/v1/sync-status").json()
    assert body["state"] == "ok" and body["accounts"] == 1 and body["last_sync_at"]

    def state(**fields):
        db.query(Mailbox).update(fields)
        db.commit()
        return client.get("/api/v1/sync-status").json()["state"]

    assert state(backfilled_at=None) == "importing"
    assert state(last_sync_at=now - timedelta(minutes=30)) == "stale"
    assert state(last_sync_error="rate limited: Quota exceeded") == "rate_limited"
    assert state(status="error") == "error"


# ---- connecting several accounts ----


@pytest.fixture
def connect(login, monkeypatch):
    """Walk through the Google sign-in for one account, with Google itself faked."""
    from types import SimpleNamespace

    import app.api.mailboxes as api

    admin = login("boss@example.com")

    def run(gmail):
        class Flow:
            code_verifier = "v"
            credentials = SimpleNamespace(refresh_token="token")

            def authorization_url(self, **kw):
                self.asked = kw["prompt"]
                assert "select_account" in kw["prompt"]
                return f"https://accounts.google.com/?state={kw['state']}", kw["state"]

            def fetch_token(self, **kw):
                pass

        monkeypatch.setattr(api, "_flow", lambda state=None: Flow())
        monkeypatch.setattr(api, "_client_from_credentials", lambda c: gmail)
        go = admin.get("/api/v1/mailboxes/connect", follow_redirects=False).headers["location"]
        back = admin.get(f"/api/v1/mailboxes/oauth/callback?state={go.split('state=')[1]}", follow_redirects=False)
        assert back.status_code == 307, back.text
        return back.headers["location"]

    return run


def test_a_second_account_that_shares_an_address_with_the_first_can_be_connected(connect, db):
    alias = {"sendAsEmail": "sales@store.com", "displayName": "Sales"}
    first = FakeGmail("support@store.com")
    first.send_as = [*first.send_as, alias]  # the first account may also send as the second one
    assert connect(first).endswith("new=1")
    assert connect(FakeGmail("sales@store.com")).endswith("new=1")
    assert {m.google_email for m in db.query(Mailbox)} == {"support@store.com", "sales@store.com"}


def test_reconnecting_keeps_syncing_and_the_sync_position(connect, db):
    store, mailbox = seed(db)
    mailbox.last_history_id = "7"
    db.commit()
    assert connect(FakeGmail("support@store.com")).endswith("new=0")
    db.refresh(mailbox)
    assert mailbox.status == "active" and mailbox.last_history_id == "7"

    mailbox.status, mailbox.last_sync_error = "error", "access revoked: x"
    db.commit()
    connect(FakeGmail("support@store.com"))
    db.refresh(mailbox)
    assert mailbox.status == "active" and mailbox.last_sync_error is None
