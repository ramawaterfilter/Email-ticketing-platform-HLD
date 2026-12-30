"""Background worker: timed loops that sync mailboxes and run the nightly safety net.

Phase 1 has no job queue - just loops. SLA/escalation loops arrive in milestone 4.
Run with:  python -m app.worker
"""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time as dtime, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .db import SessionLocal
from .gmail.client import client_for
from .gmail.sync import backfill_mailbox, reconcile_mailbox, sync_mailbox
from .models import Mailbox

log = logging.getLogger("worker")

SYNC_EVERY_SECONDS = 60
# The nightly safety net runs at 02:00 IST (= 20:30 UTC the day before). The container clock is
# UTC, so the time is checked in IST explicitly instead of trusting "server local" time.
RECONCILE_TZ = ZoneInfo("Asia/Kolkata")
RECONCILE_AT = dtime(2, 0)  # 02:00 IST
# A Postgres advisory-lock namespace, so a mailbox is never synced by two workers at once.
LOCK_NAMESPACE = 4711


def reconcile_day(now: datetime) -> date | None:
    """The IST date whose 02:00 IST reconciliation is due at `now`; None before 02:00 IST."""
    local = now.astimezone(RECONCILE_TZ)
    return local.date() if local.time() >= RECONCILE_AT else None


def _active_mailboxes(db: Session) -> list[Mailbox]:
    return list(db.scalars(select(Mailbox).where(Mailbox.status == "active")))


def _with_lock(db: Session, mailbox_id: int, fn):
    """Run fn under a per-mailbox advisory lock. Returns fn()'s result, or None if skipped."""
    locked = db.scalar(text("select pg_try_advisory_lock(:ns, :id)"), {"ns": LOCK_NAMESPACE, "id": mailbox_id})
    if not locked:
        return None  # another worker holds it; skip this tick
    try:
        return fn()
    finally:
        db.execute(text("select pg_advisory_unlock(:ns, :id)"), {"ns": LOCK_NAMESPACE, "id": mailbox_id})


def _sync_or_backfill(db, mailbox, client) -> None:
    # Fresh mail first, every tick. An import of older mail (first activation, or "Import older
    # mail") is worked off in small batches afterwards, so it can never hold today's mail back.
    sync_mailbox(db, mailbox, client)
    if mailbox.backfilled_at is None and mailbox.status == "active":
        backfill_mailbox(db, mailbox, client)


def run_sync_once(factory=client_for) -> None:
    with SessionLocal() as db:
        for mailbox in _active_mailboxes(db):
            try:
                _with_lock(db, mailbox.id, lambda m=mailbox: _sync_or_backfill(db, m, factory(m)))
            except Exception:  # noqa: BLE001 - one bad mailbox must not stop the others
                log.exception("sync failed for mailbox %s", mailbox.id)
                db.rollback()


def run_sla_once() -> None:
    from .tickets.escalation import check_mailbox_health, escalate

    with SessionLocal() as db:
        try:
            escalate(db)
            check_mailbox_health(db)
        except Exception:  # noqa: BLE001
            log.exception("sla/escalation pass failed")
            db.rollback()


SUGGESTIONS_PER_TICK = 8  # small, so that new requests get their turn soon
DRAFTS_AT_ONCE = 3
AI_POLL_SECONDS = 3  # how soon a requested draft is picked up
LIMIT_PAUSE_SECONDS = 300  # how long drafting rests when the provider's usage limit is used up
_drafting_resumes_at = 0.0  # time.monotonic()


def run_suggestions_once(factory=None) -> int:
    """Fill in pending LLM suggestions, several at a time. Returns how many were processed."""
    global _drafting_resumes_at
    from .llm import build_suggester, generate_suggestion
    from .models import Suggestion

    if time.monotonic() < _drafting_resumes_at:
        return 0
    with SessionLocal() as db:
        # Newest first: a draft someone just asked for by opening a ticket must not wait for a backlog.
        ids = db.scalars(
            select(Suggestion.id).where(Suggestion.status == "pending").order_by(Suggestion.id.desc())
            .limit(SUGGESTIONS_PER_TICK)
        ).all()
        if not ids:
            return 0
        try:
            suggester = (factory or (lambda: build_suggester(db)))()  # one client per tick, from saved config
        except Exception:  # noqa: BLE001 - misconfigured key etc.; leave them pending
            log.exception("could not create LLM client")
            return 0
        if suggester is None:  # no provider configured
            return 0

    def draft(suggestion_id: int) -> bool:
        with SessionLocal() as db:  # sessions are not shared between threads
            suggestion = db.get(Suggestion, suggestion_id)
            if suggestion is None:  # its ticket was deleted meanwhile
                return True
            generate_suggestion(db, suggestion, suggester)
            return suggestion.status != "pending"

    with ThreadPoolExecutor(max_workers=DRAFTS_AT_ONCE) as pool:
        written = list(pool.map(draft, ids))
    if not all(written):  # still pending means the limit is used up: asking every few seconds is no use
        _drafting_resumes_at = time.monotonic() + LIMIT_PAUSE_SECONDS
    return sum(written)


def run_kb_embeddings_once() -> int:
    """Embed any knowledge-base chunks that are waiting for a vector."""
    from .kb_index import embed_pending_chunks

    with SessionLocal() as db:
        return embed_pending_chunks(db)


def run_reconcile_once(factory=client_for) -> int:
    recovered = 0
    with SessionLocal() as db:
        for mailbox in _active_mailboxes(db):
            try:
                run = _with_lock(db, mailbox.id, lambda m=mailbox: reconcile_mailbox(db, m, factory(m)))
                if run is not None:
                    recovered += run.recovered_count
            except Exception:  # noqa: BLE001
                log.exception("reconcile failed for mailbox %s", mailbox.id)
                db.rollback()
    return recovered


def _ai_loop() -> None:  # pragma: no cover - the loop itself is not unit-tested
    """Reply drafts and embeddings, in their own thread: one AI call can take minutes, and on the
    main loop that kept new mail waiting."""
    while True:
        for job in (run_suggestions_once, run_kb_embeddings_once):
            try:
                job()
            except Exception:  # noqa: BLE001 - keep the thread alive; the next round retries
                log.exception("%s failed", job.__name__)
        time.sleep(AI_POLL_SECONDS)


def main() -> None:  # pragma: no cover - the loop itself is not unit-tested
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S %Z",  # name the clock's timezone (UTC in the container)
    )
    log.info("worker started")
    threading.Thread(target=_ai_loop, name="ai", daemon=True).start()
    last_reconcile_date = None
    while True:
        run_sync_once()
        run_sla_once()  # SLA warnings/breaches, unassigned alerts, auto-close, sync health
        day = reconcile_day(datetime.now(timezone.utc))
        if day is not None and day != last_reconcile_date:
            log.info("nightly reconciliation (02:00 IST run for %s)", day)
            run_reconcile_once()
            last_reconcile_date = day
        time.sleep(SYNC_EVERY_SECONDS)


if __name__ == "__main__":
    main()
