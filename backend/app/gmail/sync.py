"""Incremental sync and the nightly reconciliation safety net (LLD 4.2, 4.3)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.orm import Session

from ..config import settings
from ..models import Mailbox, Message, SyncRun
from .client import AuthRevoked, GmailClient, HistoryExpired, RateLimited
from .ingest import ingest
from .mime import parse_message

log = logging.getLogger("sync")

# Gmail's own labels for drafts and chats: never tickets.
SKIP_LABELS = {"DRAFT", "CHAT"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _window_queries() -> list[str]:
    days = settings.reconcile_window_days
    return [f"newer_than:{days}d", f"in:spam newer_than:{days}d"]


class UnreadableMail(Exception):
    """This one mail cannot be stored, now or on a retry. It must not hold up the mail after it."""


def _ingest_all(
    db: Session, mailbox: Mailbox, client: GmailClient, run: SyncRun, ids, limit: int | None = None
) -> bool:
    """Ingest every id not stored yet, at most `limit` of them. Returns True if some were left over.

    A mail that cannot be stored is logged, noted on the run and passed over. Temporary failures
    (network, quota, database) still propagate, so the caller retries from the same place.
    """
    fetched, bad = 0, []
    more = False
    for mid in ids:
        run.messages_seen += 1
        if _already(db, mailbox, mid):
            continue
        if limit is not None and fetched >= limit:
            more = True
            break
        fetched += 1
        try:
            new = _ingest_id(db, mailbox, client, mid)
        except UnreadableMail as exc:
            log.exception("mailbox %s: skipped a mail", mailbox.id)
            bad.append(str(exc))
            continue
        if new:
            run.messages_ingested += 1
            if run.kind == "reconcile":
                run.recovered_count += 1
    if bad:
        run.error = f"skipped {len(bad)} mail(s) that could not be stored. First: {bad[0]}"
    return more


def _failed(db: Session, mailbox: Mailbox, run: SyncRun, exc: Exception) -> SyncRun:
    """Record why a run stopped. Rolls back first: after a database error nothing else can be saved."""
    db.rollback()
    if isinstance(exc, AuthRevoked):
        mailbox.status = "error"
        mailbox.last_sync_error = f"access revoked: {exc}"
    elif isinstance(exc, RateLimited):  # temporary: stay active, the next tick retries
        mailbox.last_sync_error = f"rate limited: {exc}"
    else:
        log.error("mailbox %s: %s run failed", mailbox.id, run.kind, exc_info=exc)
        mailbox.last_sync_error = str(exc)
    _finish(db, run, "error", str(exc))
    return run


def _ingest_id(db: Session, mailbox: Mailbox, client: GmailClient, mid: str) -> bool:
    """Fetch, ingest and label one message. Returns True if it was newly ingested."""
    try:
        msg = client.message_get(mid)
    except HistoryExpired:  # any Gmail 404: the mail (often a draft) was deleted before we got to it
        return False
    if SKIP_LABELS & set(msg.get("labelIds", [])):
        return False
    try:
        parsed = parse_message(msg)
        message = ingest(db, mailbox, parsed)
        db.commit()  # commit before labelling, so a label failure can't lose the message
    except (OperationalError, InterfaceError):
        raise  # the database is unavailable, not this mail's fault: stop and retry everything
    except Exception as exc:
        db.rollback()
        raise UnreadableMail(f"mail {mid} could not be stored: {type(exc).__name__}: {str(exc)[:200]}") from exc

    if message.gmail_labelled_at is None and mailbox.desk_label_id:
        try:
            client.message_add_label(mid, mailbox.desk_label_id)
            message.gmail_labelled_at = _now()
            db.commit()
        except Exception:  # noqa: BLE001 - labelling is best-effort; reconcile re-applies it
            db.rollback()
    return True


def sync_mailbox(db: Session, mailbox: Mailbox, client: GmailClient) -> SyncRun:
    """One incremental pass. The cursor only advances after every message is committed."""
    run = SyncRun(mailbox_id=mailbox.id, kind="incremental")
    db.add(run)
    db.commit()
    try:
        # Read the new cursor BEFORE listing: mail that arrives while this pass runs is then listed
        # by the next one. Read afterwards, the cursor would jump over it.
        cursor = str(client.profile_get()["historyId"])
        if mailbox.last_history_id:
            try:
                ids = client.history_list(mailbox.last_history_id)
            except HistoryExpired:  # the cursor is too old for Gmail: go through the whole window
                run.kind = "full"
                ids = _distinct(client, _window_queries())
        else:
            ids = _distinct(client, _window_queries())
        _ingest_all(db, mailbox, client, run, ids)

        mailbox.last_history_id = cursor
        mailbox.last_sync_at = _now()
        mailbox.last_sync_error = None
        mailbox.health_alerted_at = None  # a fresh success re-arms the stale-sync alert
        _finish(db, run, "ok", run.error)
    except Exception as exc:  # noqa: BLE001 - record and let the next tick retry
        _failed(db, mailbox, run, exc)
    return run


# Messages imported per worker tick. Small enough that a tick stays short (the worker syncs fresh
# mail once a minute) and well under Gmail's per-minute quota; a big import just takes more ticks.
# DESK_IMPORT_PER_MINUTE changes it.
BACKFILL_PER_TICK = settings.import_per_minute


def backfill_mailbox(db: Session, mailbox: Mailbox, client: GmailClient, limit: int = BACKFILL_PER_TICK) -> SyncRun:
    """Import the last backfill_days of mail: on first activation (LLD 4.1) or on request.

    Imports at most `limit` new messages per call. backfilled_at is only set once nothing is
    left, so the worker calls this again on later ticks until the import is complete.
    """
    days = mailbox.backfill_days or 15
    run = SyncRun(mailbox_id=mailbox.id, kind="full")
    db.add(run)
    db.commit()
    try:
        ids = _distinct(client, [f"newer_than:{days}d", f"in:spam newer_than:{days}d"])
        if not _ingest_all(db, mailbox, client, run, ids, limit):
            mailbox.backfilled_at = _now()
        _finish(db, run, "ok", run.error)
    except Exception as exc:  # noqa: BLE001
        _failed(db, mailbox, run, exc)
    return run


def reconcile_mailbox(db: Session, mailbox: Mailbox, client: GmailClient) -> SyncRun:
    """The safety net: anything in Gmail's window but not in the database is ingested."""
    run = SyncRun(mailbox_id=mailbox.id, kind="reconcile")
    db.add(run)
    db.commit()
    try:
        _ingest_all(db, mailbox, client, run, _distinct(client, _window_queries()))
        _relabel_unlabelled(db, mailbox, client)
        _finish(db, run, "ok", run.error)
    except Exception as exc:  # noqa: BLE001
        _failed(db, mailbox, run, exc)
    return run


def _relabel_unlabelled(db: Session, mailbox: Mailbox, client: GmailClient) -> None:
    if not mailbox.desk_label_id:
        return
    rows = db.scalars(
        select(Message).where(
            Message.mailbox_id == mailbox.id,
            Message.gmail_message_id.is_not(None),
            Message.gmail_labelled_at.is_(None),
        )
    ).all()
    for m in rows:
        try:
            client.message_add_label(m.gmail_message_id, mailbox.desk_label_id)
            m.gmail_labelled_at = _now()
        except Exception:  # noqa: BLE001
            continue
    db.commit()


def _distinct(client: GmailClient, queries: list[str]) -> list[str]:
    ids: list[str] = []
    for q in queries:
        ids.extend(client.messages_list(q))
    return list(dict.fromkeys(ids))


def _already(db: Session, mailbox: Mailbox, mid: str) -> bool:
    return db.scalar(
        select(Message.id).where(Message.mailbox_id == mailbox.id, Message.gmail_message_id == mid)
    ) is not None


def _finish(db: Session, run: SyncRun, status: str, error: str | None = None) -> None:
    run.status = status
    run.error = error
    run.finished_at = _now()
    db.commit()
