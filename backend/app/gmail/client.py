"""Thin wrapper over the Gmail API. Sync/ingest depend only on this small surface,
so tests can swap in an in-memory fake (tests/fakes.py) with the same methods.
"""

from __future__ import annotations

import json
from typing import Literal, Protocol

DESK_LABEL = "Desk/Ticketed"
SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]

# Gmail reports a quota hit as 403 with one of these reasons (or as 429). The token is still fine.
# Google has two error formats: the older one lists these under error.errors[].reason, the newer one
# uses error.details[].reason in upper snake case and error.status "RESOURCE_EXHAUSTED".
RATE_LIMIT_REASONS = (
    "rateLimitExceeded",
    "userRateLimitExceeded",
    "dailyLimitExceeded",
    "quotaExceeded",
    "RATE_LIMIT_EXCEEDED",
    "RESOURCE_EXHAUSTED",
)
# Plain-text signs of a quota hit, for messages that carry no machine-readable reason.
RATE_LIMIT_PHRASES = ("quota exceeded", "rate limit")

SyncErrorKind = Literal["rate_limited", "access_revoked", "sync_error"]


class HistoryExpired(Exception):
    """Gmail returned 404 for history.list: the cursor is too old. Caller does a full sync."""


class AuthRevoked(Exception):
    """Gmail returned 401 / invalid_grant: the mailbox's access was revoked."""


class RateLimited(Exception):
    """Gmail is throttling us (quota). Temporary: the mailbox stays active and the next tick retries."""


def is_rate_limit(status: int, content: bytes | str | None) -> bool:
    """True when an HTTP error from Gmail is a quota hit, not an auth failure."""
    if status == 429:
        return True
    if status != 403:
        return False
    try:
        error = json.loads(content or b"")["error"]
        reasons = {error.get("status")}
        reasons |= {e.get("reason") for e in (error.get("errors") or []) + (error.get("details") or [])}
        message = str(error.get("message") or "").lower()
    except (ValueError, KeyError, TypeError, AttributeError):
        return False
    return bool(reasons & set(RATE_LIMIT_REASONS)) or any(p in message for p in RATE_LIMIT_PHRASES)


def sync_error_kind(text: str | None) -> SyncErrorKind | None:
    """Classify a stored mailbox.last_sync_error for the UI tag.

    Checks the Google reason before the prefix, so rows written by the old code
    ("access revoked: ... rateLimitExceeded ...") are still tagged correctly.
    """
    if not text:
        return None
    lowered = text.lower()
    if (
        text.startswith("rate limited")
        or any(reason in text for reason in RATE_LIMIT_REASONS)
        or any(phrase in lowered for phrase in RATE_LIMIT_PHRASES)
    ):
        return "rate_limited"
    if text.startswith("access revoked"):
        return "access_revoked"
    return "sync_error"


class GmailClient(Protocol):
    def history_list(self, start_history_id: str) -> list[str]: ...
    def messages_list(self, query: str) -> list[str]: ...
    def message_get(self, message_id: str) -> dict: ...
    def message_add_label(self, message_id: str, label_id: str) -> None: ...
    def attachment_get(self, message_id: str, attachment_id: str) -> bytes: ...
    def label_ensure(self, name: str) -> str: ...
    def profile_get(self) -> dict: ...
    def send_as_list(self) -> list[dict]: ...
    def message_send(self, raw: str, thread_id: str | None) -> dict: ...


class RealGmailClient:
    """Wraps googleapiclient. Only exercised with real credentials, so it stays thin."""

    def __init__(self, service, user_id: str = "me"):
        self._svc = service
        self._uid = user_id

    @classmethod
    def from_refresh_token(cls, refresh_token: str) -> "RealGmailClient":
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        from ..config import settings

        creds = Credentials(
            token=None,
            refresh_token=refresh_token,
            token_uri="https://oauth2.googleapis.com/token",
            client_id=settings.google_client_id,
            client_secret=settings.google_client_secret,
            scopes=SCOPES,
        )
        service = build("gmail", "v1", credentials=creds, cache_discovery=False)
        return cls(service)

    def _run(self, request):
        from google.auth.exceptions import RefreshError
        from googleapiclient.errors import HttpError

        try:
            # num_retries: the Google client backs off and retries 429/5xx and rate-limit 403s itself.
            return request.execute(num_retries=3)
        except RefreshError as exc:
            raise AuthRevoked(str(exc)) from exc
        except HttpError as exc:
            if exc.resp.status == 404:
                raise HistoryExpired(str(exc)) from exc
            if is_rate_limit(exc.resp.status, exc.content):  # before the 403 check: not an auth failure
                raise RateLimited(str(exc)) from exc
            if exc.resp.status in (401, 403):
                raise AuthRevoked(str(exc)) from exc
            raise

    def history_list(self, start_history_id: str) -> list[str]:
        ids: list[str] = []
        page = None
        while True:
            res = self._run(
                self._svc.users().history().list(
                    userId=self._uid,
                    startHistoryId=start_history_id,
                    historyTypes=["messageAdded"],
                    pageToken=page,
                    maxResults=500,
                )
            )
            for h in res.get("history", []):
                ids.extend(m["message"]["id"] for m in h.get("messagesAdded", []))
            page = res.get("nextPageToken")
            if not page:
                return list(dict.fromkeys(ids))

    def messages_list(self, query: str) -> list[str]:
        ids: list[str] = []
        page = None
        while True:
            res = self._run(
                self._svc.users().messages().list(
                    userId=self._uid, q=query, pageToken=page, includeSpamTrash="in:spam" in query,
                    maxResults=500,  # the most Gmail allows; its default of 100 costs five times the calls
                )
            )
            ids.extend(m["id"] for m in res.get("messages", []))
            page = res.get("nextPageToken")
            if not page:
                return ids

    def message_get(self, message_id: str) -> dict:
        return self._run(
            self._svc.users().messages().get(userId=self._uid, id=message_id, format="full")
        )

    def message_add_label(self, message_id: str, label_id: str) -> None:
        self._run(
            self._svc.users().messages().modify(
                userId=self._uid, id=message_id, body={"addLabelIds": [label_id]}
            )
        )

    def attachment_get(self, message_id: str, attachment_id: str) -> bytes:
        import base64

        res = self._run(
            self._svc.users().messages().attachments().get(
                userId=self._uid, messageId=message_id, id=attachment_id
            )
        )
        return base64.urlsafe_b64decode(res["data"])

    def label_ensure(self, name: str) -> str:
        res = self._run(self._svc.users().labels().list(userId=self._uid))
        for label in res.get("labels", []):
            if label["name"] == name:
                return label["id"]
        created = self._run(
            self._svc.users().labels().create(userId=self._uid, body={"name": name})
        )
        return created["id"]

    def profile_get(self) -> dict:
        return self._run(self._svc.users().getProfile(userId=self._uid))

    def send_as_list(self) -> list[dict]:
        res = self._run(self._svc.users().settings().sendAs().list(userId=self._uid))
        return res.get("sendAs", [])

    def message_send(self, raw: str, thread_id: str | None) -> dict:
        body = {"raw": raw}
        if thread_id:
            body["threadId"] = thread_id
        return self._run(self._svc.users().messages().send(userId=self._uid, body=body))


def client_for(mailbox) -> GmailClient:
    """Production factory. The worker and API call this; tests inject a fake instead."""
    from ..crypto import decrypt

    if not mailbox.refresh_token_enc:
        raise AuthRevoked("mailbox has no stored token")
    return RealGmailClient.from_refresh_token(decrypt(mailbox.refresh_token_enc))
