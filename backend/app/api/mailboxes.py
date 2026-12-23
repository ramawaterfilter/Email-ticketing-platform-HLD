"""Admin: connect Google mailboxes and map each support address to a store (LLD 6.4)."""

from __future__ import annotations

import secrets

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from ..audit import record as log_audit
from ..auth import require_role
from ..config import settings
from ..db import engine, get_db
from ..errors import ApiError
from ..gmail.client import DESK_LABEL, SCOPES, client_for
from ..models import AppUser, Customer, Mailbox, Message, Store, SupportAddress, SyncRun, Ticket
from ..schemas import (
    MailboxDeleted,
    MailboxDelete,
    MailboxDetail,
    MailboxImport,
    MailboxOut,
    MailboxPatch,
    SupportAddressOut,
    SupportAddressPatch,
)

router = APIRouter(tags=["mailboxes"], dependencies=[Depends(require_role("admin"))])

REDIRECT_PATH = "/api/v1/mailboxes/oauth/callback"

import os as _os

# Google always expands the gmail.modify request with openid/email/profile, so the granted
# scope never matches what we asked for. Relax oauthlib's strict scope check in every mode
# (http and https) — otherwise the mailbox OAuth callback fails with "Scope has changed".
_os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")
# Local development runs over http://localhost; allow oauthlib's non-https callback there only.
if settings.public_url.startswith("http://"):
    _os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")


def _last_run(db: Session, mailbox_id: int, kind: str) -> SyncRun | None:
    q = select(SyncRun).where(SyncRun.mailbox_id == mailbox_id).order_by(SyncRun.id.desc())
    if kind == "sync":
        q = q.where(SyncRun.kind.in_(("incremental", "full")))
    else:
        q = q.where(SyncRun.kind == "reconcile")
    return db.scalar(q.limit(1))


@router.get("/mailboxes", response_model=list[MailboxOut])
def list_mailboxes(db: Session = Depends(get_db)):
    return db.scalars(select(Mailbox).order_by(Mailbox.google_email)).all()


# Static paths must be declared before the dynamic /mailboxes/{mailbox_id} route,
# otherwise "connect" gets matched as a mailbox id.
@router.get("/mailboxes/connect")
def connect(request: Request):
    flow = _flow()
    state = secrets.token_urlsafe(24)
    # select_account: always ask which account. Otherwise Google may silently reuse the one already
    # signed in, and "add a second account" reconnects the first.
    url, _ = flow.authorization_url(
        access_type="offline", prompt="select_account consent", include_granted_scopes="true", state=state
    )
    request.session["mailbox_oauth_state"] = state
    # Carry the PKCE verifier to the callback, which builds a fresh Flow object.
    request.session["mailbox_code_verifier"] = flow.code_verifier
    return RedirectResponse(url)


@router.get("/mailboxes/{mailbox_id}", response_model=MailboxDetail)
def get_mailbox(mailbox_id: int, db: Session = Depends(get_db)):
    mailbox = db.get(Mailbox, mailbox_id)
    if mailbox is None:
        raise ApiError(404, "not_found", "Mailbox not found")
    addresses = db.scalars(
        select(SupportAddress).where(SupportAddress.mailbox_id == mailbox_id).order_by(SupportAddress.address)
    ).all()
    return MailboxDetail(
        **MailboxOut.model_validate(mailbox).model_dump(),
        ticket_count=db.scalar(select(func.count()).select_from(Ticket).where(Ticket.mailbox_id == mailbox_id)),
        addresses=[SupportAddressOut.model_validate(a) for a in addresses],
        last_sync_run=_last_run(db, mailbox_id, "sync"),
        last_reconcile=_last_run(db, mailbox_id, "reconcile"),
    )


@router.delete("/mailboxes/{mailbox_id}", response_model=MailboxDeleted)
def delete_mailbox(
    mailbox_id: int,
    body: MailboxDelete,
    db: Session = Depends(get_db),
    actor: AppUser = Depends(require_role("admin")),
):
    """Remove an email account together with every ticket that came through it. Cannot be undone.

    Messages, attachments, events and drafts go with their tickets (database cascades), then
    customers left with no ticket at all. The mail itself stays in Gmail.
    """
    from ..worker import LOCK_NAMESPACE

    mailbox = db.get(Mailbox, mailbox_id)
    if mailbox is None:
        raise ApiError(404, "not_found", "Mailbox not found")
    if body.confirm_email.strip().lower() != mailbox.google_email.lower():
        raise ApiError(400, "confirm_mismatch", "Type the account's email address exactly to confirm")
    # The worker holds this lock while it syncs the mailbox; deleting under it would race the sync.
    if not db.scalar(text("select pg_try_advisory_xact_lock(:ns, :id)"), {"ns": LOCK_NAMESPACE, "id": mailbox_id}):
        raise ApiError(409, "sync_running", "This account is syncing right now. Try again in a minute.")

    email = mailbox.google_email
    tickets = db.execute(delete(Ticket).where(Ticket.mailbox_id == mailbox_id)).rowcount
    db.execute(delete(Message).where(Message.mailbox_id == mailbox_id))  # none expected; keeps the FK from blocking
    db.execute(delete(Customer).where(~select(Ticket.id).where(Ticket.customer_id == Customer.id).exists()))
    db.delete(mailbox)  # its addresses and sync history cascade
    log_audit(
        db, actor, "mailbox.delete", target_type="mailbox", target_id=mailbox_id,
        summary=f"Removed email account {email} and its {tickets} tickets", tickets_deleted=tickets,
    )
    db.commit()
    return MailboxDeleted(tickets_deleted=tickets)


@router.patch("/mailboxes/{mailbox_id}", response_model=MailboxOut)
def update_mailbox(mailbox_id: int, body: MailboxPatch, db: Session = Depends(get_db)):
    mailbox = db.get(Mailbox, mailbox_id)
    if mailbox is None:
        raise ApiError(404, "not_found", "Mailbox not found")

    if body.backfill_days is not None:
        mailbox.backfill_days = body.backfill_days
    if body.status == "active":
        default = db.scalar(
            select(SupportAddress).where(
                SupportAddress.mailbox_id == mailbox_id, SupportAddress.is_default.is_(True)
            )
        )
        # Guarantee every future ticket has a store: don't switch on until the fallback is mapped.
        if default is None or default.store_id is None:
            raise ApiError(400, "default_unmapped", "Map the mailbox's default address to a store first")
        mailbox.status = "active"
        # The worker backfills recent mail on the next tick (backfilled_at is still null).
    elif body.status == "disabled":
        mailbox.status = "disabled"
    db.commit()
    return mailbox


@router.post("/mailboxes/{mailbox_id}/reconcile", response_model=MailboxOut)
def reconcile_now(mailbox_id: int, db: Session = Depends(get_db)):
    from ..gmail.client import sync_error_kind
    from ..gmail.sync import reconcile_mailbox
    from ..worker import LOCK_NAMESPACE

    mailbox = db.get(Mailbox, mailbox_id)
    if mailbox is None:
        raise ApiError(404, "not_found", "Mailbox not found")
    # The worker holds this lock while it syncs the mailbox; two passes at once only burn quota.
    # Taken on its own connection, because the pass commits after every mail.
    with engine.connect() as lock:
        key = {"ns": LOCK_NAMESPACE, "id": mailbox_id}
        if not lock.scalar(text("select pg_try_advisory_lock(:ns, :id)"), key):
            raise ApiError(409, "sync_running", "This account is syncing right now. Try again in a minute.")
        try:
            # ponytail: runs inline; for a huge mailbox move this to the worker.
            run = reconcile_mailbox(db, mailbox, client_for(mailbox))
        finally:
            lock.execute(text("select pg_advisory_unlock(:ns, :id)"), key)
    if run.status == "error":  # say so, instead of looking as if the check had worked
        kind = sync_error_kind(mailbox.last_sync_error)
        reason = {
            "rate_limited": "Gmail is limiting requests right now. Try again in a few minutes.",
            "access_revoked": "Google no longer accepts this sign-in. Reconnect the account.",
        }.get(kind, f"The check failed: {(run.error or '')[:200]}")
        raise ApiError(502, "check_failed", reason)
    return mailbox


@router.post("/mailboxes/{mailbox_id}/import", response_model=MailboxOut)
def import_older_mail(mailbox_id: int, body: MailboxImport, db: Session = Depends(get_db)):
    """Queue a re-import of the last N days for a mailbox that is already syncing.

    Clearing backfilled_at makes the worker run the backfill on its next tick (within a minute).
    Mail that is already stored is skipped, so this never creates duplicates.
    """
    mailbox = db.get(Mailbox, mailbox_id)
    if mailbox is None:
        raise ApiError(404, "not_found", "Mailbox not found")
    if mailbox.status != "active":
        raise ApiError(409, "not_active", "Turn on syncing before importing older mail")
    mailbox.backfill_days = body.days
    mailbox.backfilled_at = None
    db.commit()
    return mailbox


@router.get("/support-addresses", response_model=list[SupportAddressOut])
def list_addresses(db: Session = Depends(get_db)):
    return db.scalars(select(SupportAddress).order_by(SupportAddress.address)).all()


@router.patch("/support-addresses/{address_id}", response_model=SupportAddressOut)
def update_address(address_id: int, body: SupportAddressPatch, db: Session = Depends(get_db)):
    address = db.get(SupportAddress, address_id)
    if address is None:
        raise ApiError(404, "not_found", "Address not found")
    data = body.model_dump(exclude_unset=True)
    if "store_id" in data and data["store_id"] is not None and db.get(Store, data["store_id"]) is None:
        raise ApiError(400, "unknown_store", "That store does not exist")
    for field, value in data.items():
        setattr(address, field, value)
    db.commit()
    return address


# ---- Google OAuth to connect a mailbox (needs Google credentials configured) ----


def _flow(state: str | None = None):
    from google_auth_oauthlib.flow import Flow

    if not settings.google_client_id:
        raise ApiError(400, "google_not_configured", "Set DESK_GOOGLE_CLIENT_ID / _SECRET to connect mailboxes")
    flow = Flow.from_client_config(
        {
            "web": {
                "client_id": settings.google_client_id,
                "client_secret": settings.google_client_secret,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
            }
        },
        scopes=SCOPES,
        state=state,
    )
    flow.redirect_uri = f"{settings.public_url}{REDIRECT_PATH}"
    return flow



@router.get("/mailboxes/oauth/callback")
def oauth_callback(request: Request, db: Session = Depends(get_db)):
    from ..crypto import encrypt

    if request.query_params.get("state") != request.session.pop("mailbox_oauth_state", None):
        raise ApiError(400, "bad_state", "Sign-in state did not match; please try again")
    flow = _flow(state=request.query_params.get("state"))
    flow.code_verifier = request.session.pop("mailbox_code_verifier", None)
    # Behind a TLS-terminating proxy (Caddy) the callback reaches us over plain http, but
    # oauthlib refuses a non-https authorization_response. Restore the real external scheme.
    auth_response = str(request.url)
    if settings.public_url.startswith("https://") and auth_response.startswith("http://"):
        auth_response = "https://" + auth_response[len("http://") :]
    flow.fetch_token(authorization_response=auth_response)
    client = _client_from_credentials(flow.credentials)

    profile = client.profile_get()
    email = profile["emailAddress"].lower()
    mailbox = db.scalar(select(Mailbox).where(Mailbox.google_email == email))
    is_new = mailbox is None
    if is_new:
        mailbox = Mailbox(google_email=email, status="pending")
    elif mailbox.status == "error":
        # Reconnecting is the cure for "error". An active account just stays active.
        mailbox.status = "active"
        mailbox.last_sync_error = None
    mailbox.refresh_token_enc = encrypt(flow.credentials.refresh_token)
    mailbox.desk_label_id = client.label_ensure(DESK_LABEL)
    if mailbox.last_history_id is None:  # keep an existing cursor, or the mail since it would be jumped over
        mailbox.last_history_id = str(profile["historyId"])
    db.add(mailbox)
    db.flush()
    _sync_addresses(db, mailbox, client)
    db.commit()
    return RedirectResponse(f"/admin/emails?connected={mailbox.id}&new={int(is_new)}")


def _client_from_credentials(credentials):
    from googleapiclient.discovery import build

    from ..gmail.client import RealGmailClient

    return RealGmailClient(build("gmail", "v1", credentials=credentials, cache_discovery=False))


def _sync_addresses(db: Session, mailbox: Mailbox, client) -> None:
    """One support_address per Gmail send-as address, all unmapped until an admin assigns a store."""
    existing = {
        a.address: a
        for a in db.scalars(select(SupportAddress).where(SupportAddress.mailbox_id == mailbox.id))
    }
    for entry in client.send_as_list():
        addr = entry["sendAsEmail"].lower()
        if addr in existing:
            continue
        db.add(
            SupportAddress(
                address=addr,
                mailbox_id=mailbox.id,
                is_default=bool(entry.get("isPrimary")),
                display_name=entry.get("displayName", ""),
            )
        )
