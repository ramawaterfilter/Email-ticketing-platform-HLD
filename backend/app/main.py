from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from prometheus_fastapi_instrumentator import Instrumentator
from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from . import auth
from .api import admin, canned, dashboard, kb, mailboxes, tickets
from .config import settings
from .db import get_db
from .errors import ApiError
from .models import AppUser, Mailbox
from .gmail.client import sync_error_kind
from .schemas import MePatch, SyncStatus, UserOut

DEV = settings.environment == "dev"

# Fail fast on an unsafe production configuration rather than booting insecurely.
if settings.environment == "prod":
    _problems = []
    if not settings.token_key:
        _problems.append("DESK_TOKEN_KEY is required (it encrypts Gmail tokens)")
    if len(settings.session_secret) < 32:
        _problems.append("DESK_SESSION_SECRET must be at least 32 characters")
    if settings.dev_login_enabled:
        _problems.append("DESK_DEV_LOGIN_ENABLED must be false in production")
    if _problems:
        raise RuntimeError("Unsafe production config: " + "; ".join(_problems))

STALE_SYNC = timedelta(minutes=10)

app = FastAPI(
    title="Rama Support Desk",
    version="0.1.0",
    # API docs are a development aid; they are not served in production.
    openapi_url="/api/v1/openapi.json" if DEV else None,
    docs_url="/api/v1/docs" if DEV else None,
    redoc_url=None,
)
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.session_secret,
    session_cookie="desk_session",
    max_age=12 * 3600,
    same_site="lax",
    https_only=not DEV,
)


@app.exception_handler(ApiError)
def api_error(_: Request, exc: ApiError):
    return JSONResponse({"detail": exc.detail, "code": exc.code}, status_code=exc.status)


api = APIRouter(prefix="/api/v1", dependencies=[Depends(auth.require_desk_header)])


@api.get("/healthz", tags=["monitoring"])
def healthz(db: Session = Depends(get_db)):
    db.execute(text("select 1"))
    return {"ok": True}


@api.get("/health/sync", tags=["monitoring"])
def health_sync(db: Session = Depends(get_db)):
    """503 if any active mailbox hasn't synced in 10 minutes. Point an uptime monitor here,
    so an alert fires even if the whole server (and its own alerting) is down."""
    cutoff = datetime.now(timezone.utc) - STALE_SYNC
    stale = db.scalar(
        select(func.count())
        .select_from(Mailbox)
        .where(
            Mailbox.status == "active",
            or_(
                (Mailbox.last_sync_at.is_(None)) & (Mailbox.created_at < cutoff),
                Mailbox.last_sync_at < cutoff,
            ),
        )
    )
    if stale:
        return JSONResponse({"ok": False, "stale_mailboxes": stale}, status_code=503)
    return {"ok": True}


@api.get("/sync-status", response_model=SyncStatus, tags=["monitoring"])
def sync_status(db: Session = Depends(get_db), _: AppUser = Depends(auth.current_user)):
    """How fresh the inbox is, for the header. Reports the worst account: a broken one first,
    then a throttled or stale one. No addresses or error text, so every signed-in user may see it."""
    boxes = db.scalars(select(Mailbox).where(Mailbox.status.in_(("active", "error")))).all()
    active = [m for m in boxes if m.status == "active"]
    synced = [m.last_sync_at for m in active if m.last_sync_at]
    cutoff = datetime.now(timezone.utc) - STALE_SYNC
    if not boxes:
        state = "none"
    elif any(m.status == "error" for m in boxes):
        state = "error"
    elif any(sync_error_kind(m.last_sync_error) == "rate_limited" for m in active):
        state = "rate_limited"
    elif any(m.last_sync_at is None or m.last_sync_at < cutoff for m in active):
        state = "stale"
    elif any(m.backfilled_at is None for m in active):
        state = "importing"
    else:
        state = "ok"
    return SyncStatus(state=state, last_sync_at=min(synced) if synced else None, accounts=len(boxes))


@api.get("/me", response_model=UserOut, tags=["session"])
def me(user: AppUser = Depends(auth.current_user)):
    return user


@api.patch("/me", response_model=UserOut, tags=["session"])
def update_me(body: MePatch, user: AppUser = Depends(auth.current_user), db: Session = Depends(get_db)):
    user.is_available = body.is_available
    db.commit()
    return user


api.include_router(auth.router)
api.include_router(admin.router)
api.include_router(mailboxes.router)
api.include_router(tickets.router)
api.include_router(dashboard.router)
api.include_router(kb.router)
api.include_router(kb.ask_router)
api.include_router(canned.router)
app.include_router(api)

# Prometheus metrics at /metrics. It sits at the app root, outside the /api/v1 auth gate, and
# Caddy only proxies /api/* — so Prometheus scrapes it over the internal Docker network while it
# stays unreachable from the public internet.
Instrumentator().instrument(app).expose(app, endpoint="/metrics", include_in_schema=False)
