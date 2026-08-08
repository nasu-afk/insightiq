import os
import csv
import io
import re
import random
import secrets
import threading
from datetime import datetime, timedelta
from collections import defaultdict

from fastapi import FastAPI, Depends, HTTPException, Response, Request
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy.orm import Session
from sqlalchemy import func, text as sql_text

from database import Base, engine, get_db
from models import Tenant, User, ApiKey, Event, SavedFunnel, PasswordResetToken, AuditLog, gen_id
from schemas import (
    SignupRequest, LoginRequest, EventIngest, EventBatchIngest, FunnelCreate,
    TeamMemberCreate, ForgotPasswordRequest, ResetPasswordRequest,
)
from auth import (
    hash_password, verify_password, create_session_token,
    get_current_user, get_tenant_from_api_key, SESSION_COOKIE_NAME
)

Base.metadata.create_all(bind=engine)


def _run_lightweight_migrations():
    """
    Base.metadata.create_all() only creates TABLES that don't exist yet —
    it never adds columns OR indexes to a table that's already there.
    There's no real migration tool (Alembic) wired up for this MVP, so any
    schema change to an existing table needs to be applied by hand here.
    This runs once at startup and every step is a no-op if already applied.
    """
    from sqlalchemy import inspect, text
    inspector = inspect(engine)

    if "saved_funnels" in inspector.get_table_names():
        existing_columns = {col["name"] for col in inspector.get_columns("saved_funnels")}
        if "filters" not in existing_columns:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE saved_funnels ADD COLUMN filters JSON DEFAULT '[]'"))
            print("[InsightIQ] Migrated: added 'filters' column to saved_funnels")

    if "events" in inspector.get_table_names():
        existing_indexes = {idx["name"] for idx in inspector.get_indexes("events")}
        index_statements = {
            "ix_events_tenant_end_user": "CREATE INDEX IF NOT EXISTS ix_events_tenant_end_user ON events (tenant_id, end_user_id)",
            "ix_events_tenant_received": "CREATE INDEX IF NOT EXISTS ix_events_tenant_received ON events (tenant_id, received_at)",
        }
        for index_name, stmt in index_statements.items():
            if index_name not in existing_indexes:
                with engine.begin() as conn:
                    conn.execute(text(stmt))
                print(f"[InsightIQ] Migrated: added index {index_name} on events")


_run_lightweight_migrations()

# Resolve frontend/ relative to the project root (one level up from this
# file), so the server works the same whether launched from backend/ or
# from the project root.
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC_DIR = os.path.join(PROJECT_ROOT, "frontend", "static")
TEMPLATES_DIR = os.path.join(PROJECT_ROOT, "frontend", "templates")

app = FastAPI(title="InsightIQ API", version="0.1.0")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
templates = Jinja2Templates(directory=TEMPLATES_DIR)


# ---------------------------------------------------------------------------
# Ingestion rate limiting
#
# In-memory, fixed-window, per-tenant. This protects against a runaway or
# buggy customer integration flooding the database. It is intentionally
# simple and has real limits worth knowing before relying on it:
#   - State lives in process memory: it resets on restart and does NOT
#     coordinate across multiple worker processes. Running with
#     `uvicorn --workers N` (N>1) or behind multiple app instances means
#     each process enforces its own separate limit — the effective limit
#     becomes (per-process limit × process count), not the number below.
#   - A production deployment should move this to Redis (or similar)
#     shared state once running more than one worker process.
# ---------------------------------------------------------------------------

RATE_LIMIT_MAX_EVENTS = 1000   # events allowed per tenant per window
RATE_LIMIT_WINDOW_SECONDS = 60

LOGIN_MAX_ATTEMPTS = 10        # failed login attempts allowed per email per window
LOGIN_WINDOW_SECONDS = 15 * 60

FORGOT_PASSWORD_MAX_REQUESTS = 5   # reset requests allowed per email per window
FORGOT_PASSWORD_WINDOW_SECONDS = 15 * 60

RETENTION_LOOKBACK_DAYS = 400  # bounds the retention query — see retention() docstring for why

_rate_limit_lock = threading.Lock()
_rate_limit_state: dict[str, tuple[datetime, int]] = {}  # tenant_id -> (window_start, count)
_login_attempt_state: dict[str, tuple[datetime, int]] = {}  # email (lowercased) -> (window_start, count)
_forgot_password_state: dict[str, tuple[datetime, int]] = {}  # email (lowercased) -> (window_start, count)


def enforce_rate_limit(tenant_id: str, event_count: int = 1) -> None:
    now = datetime.utcnow()
    with _rate_limit_lock:
        window_start, count = _rate_limit_state.get(tenant_id, (now, 0))
        if (now - window_start).total_seconds() > RATE_LIMIT_WINDOW_SECONDS:
            window_start, count = now, 0
        count += event_count
        _rate_limit_state[tenant_id] = (window_start, count)
        if count > RATE_LIMIT_MAX_EVENTS:
            raise HTTPException(
                status_code=429,
                detail=f"Rate limit exceeded: max {RATE_LIMIT_MAX_EVENTS} events per {RATE_LIMIT_WINDOW_SECONDS}s per workspace.",
            )


def check_login_attempt_limit(email: str) -> None:
    """
    Blocks unlimited password-guessing against a known email. Same
    in-memory/single-process caveats as enforce_rate_limit above. Keyed by
    email rather than IP: this is an MVP running behind no reverse proxy,
    so there's no reliable client IP to key on yet, and per-email is the
    more direct protection against credential stuffing on one account
    regardless of where the attempts come from.
    """
    now = datetime.utcnow()
    key = email.strip().lower()
    with _rate_limit_lock:
        window_start, count = _login_attempt_state.get(key, (now, 0))
        if (now - window_start).total_seconds() > LOGIN_WINDOW_SECONDS:
            window_start, count = now, 0
        count += 1
        _login_attempt_state[key] = (window_start, count)
        if count > LOGIN_MAX_ATTEMPTS:
            raise HTTPException(
                status_code=429,
                detail="Too many login attempts for this account. Try again in a few minutes.",
            )


def reset_login_attempt_limit(email: str) -> None:
    """Called after a successful login so a legitimate user who mistyped
    their password a few times isn't left half-way to being locked out."""
    key = email.strip().lower()
    with _rate_limit_lock:
        _login_attempt_state.pop(key, None)


def check_forgot_password_limit(email: str) -> None:
    """Bounds both spam (many DB rows / console-printed links) and the
    minor timing-based email-enumeration signal from repeated requests
    against the same address."""
    now = datetime.utcnow()
    key = email.strip().lower()
    with _rate_limit_lock:
        window_start, count = _forgot_password_state.get(key, (now, 0))
        if (now - window_start).total_seconds() > FORGOT_PASSWORD_WINDOW_SECONDS:
            window_start, count = now, 0
        count += 1
        _forgot_password_state[key] = (window_start, count)
        if count > FORGOT_PASSWORD_MAX_REQUESTS:
            raise HTTPException(
                status_code=429,
                detail="Too many reset requests for this email. Try again in a few minutes.",
            )


# ---------------------------------------------------------------------------
# Health check — unauthenticated, for uptime/monitoring tools
# ---------------------------------------------------------------------------

@app.get("/healthz")
def healthz(db: Session = Depends(get_db)):
    try:
        db.execute(sql_text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False
    status_code = 200 if db_ok else 503
    body = {"status": "ok" if db_ok else "unhealthy", "database": "ok" if db_ok else "unreachable"}
    return JSONResponse(content=body, status_code=status_code)


# ---------------------------------------------------------------------------
# Auth: signup / login / logout
# ---------------------------------------------------------------------------

@app.post("/auth/signup")
def signup(payload: SignupRequest, response: Response, db: Session = Depends(get_db)):
    if db.query(User).filter(User.email == payload.email).first():
        raise HTTPException(status_code=400, detail="An account with that email already exists")

    tenant = Tenant(name=payload.company_name)
    db.add(tenant)
    db.flush()  # get tenant.id before creating dependent rows

    user = User(tenant_id=tenant.id, email=payload.email, hashed_password=hash_password(payload.password), role="admin")
    db.add(user)

    api_key = ApiKey(tenant_id=tenant.id)
    db.add(api_key)

    db.commit()
    db.refresh(user)

    token = create_session_token(user.id, tenant.id)
    response.set_cookie(SESSION_COOKIE_NAME, token, httponly=True, samesite="lax", max_age=86400)
    return {"ok": True, "tenant_id": tenant.id}


@app.post("/auth/login")
def login(payload: LoginRequest, response: Response, db: Session = Depends(get_db)):
    check_login_attempt_limit(payload.email)

    user = db.query(User).filter(User.email == payload.email).first()
    if not user or not verify_password(payload.password, user.hashed_password):
        raise HTTPException(status_code=401, detail="Incorrect email or password")

    reset_login_attempt_limit(payload.email)
    token = create_session_token(user.id, user.tenant_id)
    response.set_cookie(SESSION_COOKIE_NAME, token, httponly=True, samesite="lax", max_age=86400)
    return {"ok": True}


@app.post("/auth/logout")
def logout(response: Response):
    response.delete_cookie(SESSION_COOKIE_NAME)
    return {"ok": True}


@app.post("/auth/forgot-password")
def forgot_password(payload: ForgotPasswordRequest, db: Session = Depends(get_db)):
    """
    Always returns {"ok": True} regardless of whether the email exists —
    revealing which emails have accounts is a real (if minor) info leak.

    No email provider is wired up in this MVP: the reset link is printed
    to the server console instead of sent. To make this actually usable
    for a real user, plug an email provider (SES/SendGrid/Postmark) into
    the block below where the link is printed.
    """
    user = db.query(User).filter(User.email == payload.email).first()
    if user:
        check_forgot_password_limit(payload.email)

        # Invalidate any previous unused tokens for this user before issuing a new one.
        db.query(PasswordResetToken).filter(
            PasswordResetToken.user_id == user.id, PasswordResetToken.used == False  # noqa: E712
        ).update({"used": True})

        reset_token = PasswordResetToken(
            user_id=user.id,
            expires_at=datetime.utcnow() + timedelta(hours=1),
        )
        db.add(reset_token)
        db.commit()
        db.refresh(reset_token)

        reset_link = f"http://localhost:8000/reset-password?token={reset_token.token}"
        print(f"\n[InsightIQ] Password reset requested for {user.email}")
        print(f"[InsightIQ] Reset link (valid 1 hour): {reset_link}\n")

    return {"ok": True}


@app.get("/reset-password", response_class=HTMLResponse)
def reset_password_page(request: Request):
    return templates.TemplateResponse("reset_password.html", {"request": request})


@app.post("/auth/reset-password")
def reset_password(payload: ResetPasswordRequest, db: Session = Depends(get_db)):
    reset_token = db.query(PasswordResetToken).filter(PasswordResetToken.token == payload.token).first()

    if not reset_token or reset_token.used or reset_token.expires_at < datetime.utcnow():
        raise HTTPException(status_code=400, detail="This reset link is invalid or has expired. Request a new one.")

    user = db.query(User).filter(User.id == reset_token.user_id).first()
    if not user:
        raise HTTPException(status_code=400, detail="This reset link is invalid or has expired. Request a new one.")

    user.hashed_password = hash_password(payload.new_password)
    reset_token.used = True
    db.commit()
    return {"ok": True}


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})


@app.get("/dashboard", response_class=HTMLResponse)
def dashboard_page(request: Request, db: Session = Depends(get_db)):
    # Session check happens client-side via API calls; this just serves the shell.
    return templates.TemplateResponse("dashboard.html", {"request": request, "active_page": "overview"})


@app.get("/funnels", response_class=HTMLResponse)
def funnels_page(request: Request):
    return templates.TemplateResponse("funnels.html", {"request": request, "active_page": "funnels"})


@app.get("/retention", response_class=HTMLResponse)
def retention_page(request: Request):
    return templates.TemplateResponse("retention.html", {"request": request, "active_page": "retention"})


@app.get("/users", response_class=HTMLResponse)
def users_page(request: Request):
    return templates.TemplateResponse("users.html", {"request": request, "active_page": "users"})


@app.get("/live", response_class=HTMLResponse)
def live_page(request: Request):
    return templates.TemplateResponse("live.html", {"request": request, "active_page": "live"})


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    return templates.TemplateResponse("settings.html", {"request": request, "active_page": "settings"})


# ---------------------------------------------------------------------------
# Session info (frontend uses this to know who's logged in + get the API key)
# ---------------------------------------------------------------------------

@app.get("/api/v1/me")
def me(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    tenant = db.query(Tenant).filter(Tenant.id == user.tenant_id).first()
    api_key = db.query(ApiKey).filter(ApiKey.tenant_id == user.tenant_id, ApiKey.revoked == "").first()
    return {
        "user_id": user.id,
        "email": user.email,
        "role": user.role,
        "tenant_name": tenant.name,
        "api_key": api_key.key if api_key else None,
    }


# ---------------------------------------------------------------------------
# Event ingestion (called by the CUSTOMER's backend/SDK, not the dashboard)
# ---------------------------------------------------------------------------

@app.post("/api/v1/events")
def ingest_event(payload: EventIngest, tenant: Tenant = Depends(get_tenant_from_api_key), db: Session = Depends(get_db)):
    enforce_rate_limit(tenant.id, event_count=1)
    event = Event(
        tenant_id=tenant.id,
        event_name=payload.event_name,
        end_user_id=payload.end_user_id,
        properties=payload.properties,
        occurred_at=payload.occurred_at or datetime.utcnow(),
    )
    db.add(event)
    db.commit()
    return {"ok": True, "event_id": event.id}


@app.post("/api/v1/events/batch")
def ingest_events_batch(payload: EventBatchIngest, tenant: Tenant = Depends(get_tenant_from_api_key), db: Session = Depends(get_db)):
    enforce_rate_limit(tenant.id, event_count=len(payload.events))
    rows = [
        Event(
            id=gen_id(),
            tenant_id=tenant.id,
            event_name=e.event_name,
            end_user_id=e.end_user_id,
            properties=e.properties,
            occurred_at=e.occurred_at or datetime.utcnow(),
        )
        for e in payload.events
    ]
    db.bulk_save_objects(rows)
    db.commit()
    return {"ok": True, "ingested": len(rows)}


# ---------------------------------------------------------------------------
# Analytics queries (called by the dashboard UI, requires logged-in session)
# ---------------------------------------------------------------------------

@app.get("/api/v1/analytics/summary")
def summary(days: int = 30, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    since = datetime.utcnow() - timedelta(days=days)
    tenant_id = user.tenant_id

    total_events = db.query(func.count(Event.id)).filter(
        Event.tenant_id == tenant_id, Event.occurred_at >= since
    ).scalar() or 0

    active_users = db.query(func.count(func.distinct(Event.end_user_id))).filter(
        Event.tenant_id == tenant_id, Event.occurred_at >= since
    ).scalar() or 0

    top_events = db.query(Event.event_name, func.count(Event.id).label("cnt")).filter(
        Event.tenant_id == tenant_id, Event.occurred_at >= since
    ).group_by(Event.event_name).order_by(func.count(Event.id).desc()).limit(5).all()

    return {
        "total_events": total_events,
        "active_users": active_users,
        "top_events": [{"name": n, "count": c} for n, c in top_events],
    }


@app.get("/api/v1/analytics/timeseries")
def timeseries(days: int = 30, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    since = datetime.utcnow() - timedelta(days=days)
    rows = db.query(Event.occurred_at, Event.id).filter(
        Event.tenant_id == user.tenant_id, Event.occurred_at >= since
    ).all()

    daily = defaultdict(int)
    for occurred_at, _ in rows:
        daily[occurred_at.strftime("%Y-%m-%d")] += 1

    # zero-fill missing days so the chart doesn't lie about gaps
    series = []
    for i in range(days, -1, -1):
        day = (datetime.utcnow() - timedelta(days=i)).strftime("%Y-%m-%d")
        series.append({"date": day, "count": daily.get(day, 0)})

    return {"series": series}


@app.get("/api/v1/analytics/retention")
def retention(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """
    Classic Day-N retention: for the cohort of users grouped by the calendar
    date of their FIRST event, what % were active again on exactly day N
    after that first date?

    Bounded to the last RETENTION_LOOKBACK_DAYS of history (not truly
    unbounded) to keep this a single indexed query + one in-memory pass
    instead of a full-table scan that grows without limit as event volume
    grows. This is a real behavior change, not just a performance tweak:
    users whose FIRST event happened more than the lookback window ago are
    excluded from the cohort entirely, not just from "recent" results.
    400 days comfortably covers the widest day-offset this endpoint reports
    (30) with a full year of margin — chosen deliberately, not arbitrarily.
    """
    since = datetime.utcnow() - timedelta(days=RETENTION_LOOKBACK_DAYS)
    rows = db.query(Event.end_user_id, Event.occurred_at).filter(
        Event.tenant_id == user.tenant_id, Event.occurred_at >= since
    ).all()

    if not rows:
        return {"cohort_size": 0, "retention": [], "lookback_days": RETENTION_LOOKBACK_DAYS}

    active_dates_by_user = defaultdict(set)
    for end_user_id, occurred_at in rows:
        active_dates_by_user[end_user_id].add(occurred_at.date())

    first_seen_by_user = {uid: min(dates) for uid, dates in active_dates_by_user.items()}
    cohort_size = len(first_seen_by_user)
    today = datetime.utcnow().date()

    day_offsets = [1, 3, 7, 14, 30]
    results = []
    for offset in day_offsets:
        eligible = [uid for uid, first in first_seen_by_user.items() if (today - first).days >= offset]
        if not eligible:
            results.append({"day": offset, "pct": None, "eligible_users": 0})
            continue
        retained = sum(
            1 for uid in eligible
            if (first_seen_by_user[uid] + timedelta(days=offset)) in active_dates_by_user[uid]
        )
        results.append({
            "day": offset,
            "pct": round((retained / len(eligible)) * 100, 1),
            "eligible_users": len(eligible),
        })

    return {"cohort_size": cohort_size, "retention": results, "lookback_days": RETENTION_LOOKBACK_DAYS}


@app.get("/api/v1/analytics/insights")
def insights(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """
    Rule-based, not ML-based: compares the last 7 days against the 7 days
    before that and flags moves bigger than a fixed threshold. This is a
    deliberate scope decision, not a placeholder for a "real AI" version —
    for launch-stage volume, a threshold rule is more predictable and
    debuggable than a model, and it's honest about what it actually does.
    """
    tenant_id = user.tenant_id
    now = datetime.utcnow()
    THRESHOLD_PCT = 15.0

    def count_events_between(start, end):
        return db.query(func.count(Event.id)).filter(
            Event.tenant_id == tenant_id, Event.occurred_at >= start, Event.occurred_at < end
        ).scalar() or 0

    findings = []

    recent = count_events_between(now - timedelta(days=7), now)
    prior = count_events_between(now - timedelta(days=14), now - timedelta(days=7))
    if prior > 0:
        change_pct = ((recent - prior) / prior) * 100
        if abs(change_pct) >= THRESHOLD_PCT:
            direction = "up" if change_pct > 0 else "down"
            findings.append({
                "severity": "warning" if change_pct < 0 else "info",
                "message": f"Event volume is {direction} {abs(round(change_pct))}% this week vs. the previous week ({recent} vs {prior} events).",
            })
    elif recent > 0:
        findings.append({"severity": "info", "message": f"{recent} events in the last 7 days — no prior week to compare against yet."})

    saved_funnels = db.query(SavedFunnel).filter(SavedFunnel.tenant_id == tenant_id).all()
    for f in saved_funnels:
        if len(f.steps) < 2:
            continue
        recent_funnel = compute_funnel(db, tenant_id, f.steps, days=14, filters=f.filters)
        prior_since = now - timedelta(days=28)
        # Reuse compute_funnel's windowing isn't directly reusable for an
        # offset window, so compute the prior 14-day period explicitly here.
        prior_results = []
        current_set = None
        for step in f.steps:
            step_query = db.query(Event.end_user_id).filter(
                Event.tenant_id == tenant_id,
                Event.event_name == step,
                Event.occurred_at >= prior_since,
                Event.occurred_at < now - timedelta(days=14),
            )
            for flt in (f.filters or []):
                step_query = step_query.filter(Event.properties[flt["key"]].as_string() == flt["value"])
            users_at_step = set(row[0] for row in step_query.distinct().all())
            current_set = users_at_step if current_set is None else (current_set & users_at_step)
            prior_results.append(len(current_set))

        for i in range(1, len(recent_funnel)):
            recent_from = recent_funnel[i - 1]["count"]
            recent_to = recent_funnel[i]["count"]
            prior_from = prior_results[i - 1]
            prior_to = prior_results[i]
            if recent_from == 0 or prior_from == 0:
                continue
            recent_rate = recent_to / recent_from
            prior_rate = prior_to / prior_from
            if prior_rate > 0:
                rate_change_pct = ((recent_rate - prior_rate) / prior_rate) * 100
                if rate_change_pct <= -THRESHOLD_PCT:
                    findings.append({
                        "severity": "warning",
                        "message": f"\"{f.name}\": conversion from {f.steps[i-1]} → {f.steps[i]} dropped {abs(round(rate_change_pct))}% vs. the prior 14 days.",
                    })

    return {"insights": findings}


def compute_funnel(db: Session, tenant_id: str, step_names: list[str], days: int, filters: list[dict] | None = None) -> list[dict]:
    """
    Shared funnel logic used by both the ad-hoc /analytics/funnel endpoint
    (used by the Overview page's hardcoded funnel) and saved funnels.
    Counts distinct end_users who did step[0], then of those who also did
    step[1], etc. This is a simplified ordered-funnel (not strictly
    sequence-ordered by timestamp) — a production version would enforce
    step N happening after step N-1 per user.

    `filters` (optional): a list of {"key": ..., "value": ...} property
    filters, AND-ed together, applied to EVERY step's underlying event
    query — i.e. "only count events where plan=enterprise", not "find
    users who entered as plan=enterprise and follow them regardless of
    later events." The simpler semantics, chosen deliberately for
    correctness and predictability over matching every BI tool's exact
    cohort-entry behavior.
    """
    since = datetime.utcnow() - timedelta(days=days)
    results = []
    current_user_set = None
    for step in step_names:
        query = db.query(Event.end_user_id).filter(
            Event.tenant_id == tenant_id,
            Event.event_name == step,
            Event.occurred_at >= since,
        )
        for f in (filters or []):
            # SQLite (and other backends via SQLAlchemy's JSON comparator)
            # extracts the property value and compares it as text.
            query = query.filter(Event.properties[f["key"]].as_string() == f["value"])
        users_at_step = set(row[0] for row in query.distinct().all())
        current_user_set = users_at_step if current_user_set is None else (current_user_set & users_at_step)
        results.append({"step": step, "count": len(current_user_set)})
    return results


@app.get("/api/v1/analytics/funnel")
def funnel(steps: str, days: int = 30, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """steps: comma-separated event names in order, e.g. 'signup,activated,purchased'."""
    step_names = [s.strip() for s in steps.split(",") if s.strip()]
    if not step_names:
        raise HTTPException(status_code=400, detail="At least one step is required")
    return {"funnel": compute_funnel(db, user.tenant_id, step_names, days)}


@app.get("/api/v1/events/property-keys")
def property_keys(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """
    Distinct property keys seen recently — powers the segment-filter
    autocomplete on the Funnels page. Approximate by design: scans the
    500 most recently received events rather than the full history, since
    SQLite has no efficient "distinct JSON keys across all rows" query.
    Good enough for suggesting keys to autocomplete; not a claim that
    these are the ONLY keys that have ever been sent.
    """
    rows = db.query(Event.properties).filter(
        Event.tenant_id == user.tenant_id, Event.properties.isnot(None)
    ).order_by(Event.received_at.desc()).limit(500).all()
    keys = set()
    for (props,) in rows:
        if props:
            keys.update(props.keys())
    return {"keys": sorted(keys)}


# ---------------------------------------------------------------------------
# Saved funnels (the "Funnels" page — user-defined, persisted funnels)
# ---------------------------------------------------------------------------

@app.get("/api/v1/funnels")
def list_funnels(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = db.query(SavedFunnel).filter(SavedFunnel.tenant_id == user.tenant_id).order_by(SavedFunnel.created_at.desc()).all()
    return {"funnels": [
        {"id": r.id, "name": r.name, "steps": r.steps, "filters": r.filters or [], "created_at": r.created_at.isoformat()}
        for r in rows
    ]}


@app.post("/api/v1/funnels")
def create_funnel(payload: FunnelCreate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    funnel_row = SavedFunnel(
        tenant_id=user.tenant_id,
        name=payload.name,
        steps=payload.steps,
        filters=[f.model_dump() for f in payload.filters],
    )
    db.add(funnel_row)
    log_audit(db, user.tenant_id, user.email, "funnel.create", target=payload.name)
    db.commit()
    db.refresh(funnel_row)
    return {"id": funnel_row.id, "name": funnel_row.name, "steps": funnel_row.steps, "filters": funnel_row.filters}


@app.delete("/api/v1/funnels/{funnel_id}")
def delete_funnel(funnel_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = db.query(SavedFunnel).filter(SavedFunnel.id == funnel_id, SavedFunnel.tenant_id == user.tenant_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Funnel not found")
    db.delete(row)
    log_audit(db, user.tenant_id, user.email, "funnel.delete", target=row.name)
    db.commit()
    return {"ok": True}


@app.get("/api/v1/funnels/{funnel_id}/results")
def funnel_results(funnel_id: str, days: int = 30, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = db.query(SavedFunnel).filter(SavedFunnel.id == funnel_id, SavedFunnel.tenant_id == user.tenant_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Funnel not found")
    return {"id": row.id, "name": row.name, "funnel": compute_funnel(db, user.tenant_id, row.steps, days, row.filters)}


@app.get("/api/v1/funnels/{funnel_id}/export")
def export_funnel_csv(funnel_id: str, days: int = 30, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = db.query(SavedFunnel).filter(SavedFunnel.id == funnel_id, SavedFunnel.tenant_id == user.tenant_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Funnel not found")

    results = compute_funnel(db, user.tenant_id, row.steps, days, row.filters)
    buf = io.StringIO()
    writer = csv.writer(buf)
    if row.filters:
        filter_desc = "; ".join(f"{f['key']}={f['value']}" for f in row.filters)
        writer.writerow([f"# segment: {filter_desc}"])
    writer.writerow(["step", "users", "pct_of_first_step"])
    first_count = results[0]["count"] if results else 0
    for step in results:
        pct = round((step["count"] / first_count) * 100, 1) if first_count else 0
        writer.writerow([step["step"], step["count"], pct])

    safe_name = re.sub(r"[^A-Za-z0-9_-]", "_", row.name)[:100] or "funnel"
    filename = f"funnel-{safe_name}.csv"
    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ---------------------------------------------------------------------------
# Users directory (the "Users" page — browse end-users seen in events)
# ---------------------------------------------------------------------------

def build_end_users_query(db: Session, tenant_id: str, search: str):
    q = db.query(
        Event.end_user_id,
        func.count(Event.id).label("event_count"),
        func.min(Event.occurred_at).label("first_seen"),
        func.max(Event.occurred_at).label("last_seen"),
    ).filter(Event.tenant_id == tenant_id)

    if search.strip():
        q = q.filter(Event.end_user_id.ilike(f"%{search.strip()}%"))

    return q.group_by(Event.end_user_id).order_by(func.max(Event.occurred_at).desc())


@app.get("/api/v1/users")
def list_end_users(
    search: str = "",
    limit: int = 50,
    offset: int = 0,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    q = build_end_users_query(db, user.tenant_id, search)
    total = q.count()
    rows = q.offset(offset).limit(limit).all()

    return {
        "total": total,
        "users": [
            {
                "end_user_id": r.end_user_id,
                "event_count": r.event_count,
                "first_seen": r.first_seen.isoformat() if r.first_seen else None,
                "last_seen": r.last_seen.isoformat() if r.last_seen else None,
            }
            for r in rows
        ],
    }


@app.get("/api/v1/users/export")
def export_users_csv(search: str = "", user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    MAX_EXPORT_ROWS = 10000  # bound memory use; a real product would stream/paginate a larger export
    rows = build_end_users_query(db, user.tenant_id, search).limit(MAX_EXPORT_ROWS).all()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["end_user_id", "event_count", "first_seen", "last_seen"])
    for r in rows:
        writer.writerow([
            r.end_user_id,
            r.event_count,
            r.first_seen.isoformat() if r.first_seen else "",
            r.last_seen.isoformat() if r.last_seen else "",
        ])

    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="insightiq-users.csv"'},
    )


@app.get("/api/v1/users/{end_user_id}/timeline")
def user_timeline(end_user_id: str, limit: int = 50, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = db.query(Event).filter(
        Event.tenant_id == user.tenant_id, Event.end_user_id == end_user_id
    ).order_by(Event.occurred_at.desc()).limit(limit).all()

    if not rows:
        raise HTTPException(status_code=404, detail="No events found for that user")

    return {
        "end_user_id": end_user_id,
        "events": [
            {"event_name": e.event_name, "occurred_at": e.occurred_at.isoformat(), "properties": e.properties}
            for e in rows
        ],
    }


@app.get("/api/v1/events/recent")
def recent_events(limit: int = 25, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """
    Powers the Live view. Ordered by received_at (when InsightIQ got the
    event), not occurred_at (what the client claims happened) — for a
    "what's happening right now" feed, arrival order is what you actually
    want, since occurred_at can be backdated by the sending integration.
    """
    limit = max(1, min(limit, 100))
    rows = db.query(Event).filter(Event.tenant_id == user.tenant_id).order_by(Event.received_at.desc()).limit(limit).all()
    return {
        "events": [
            {
                "event_name": e.event_name,
                "end_user_id": e.end_user_id,
                "occurred_at": e.occurred_at.isoformat(),
                "received_at": e.received_at.isoformat(),
                "properties": e.properties,
            }
            for e in rows
        ]
    }


@app.get("/api/v1/events/event-names")
def event_names(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """
    Distinct event names seen so far for this tenant — powers the
    autocomplete when building a funnel, so people pick a real event name
    instead of guessing and getting a silent zero-result funnel.
    """
    rows = db.query(Event.event_name).filter(Event.tenant_id == user.tenant_id).distinct().order_by(Event.event_name).limit(200).all()
    return {"event_names": [r[0] for r in rows]}


@app.get("/api/v1/onboarding-status")
def onboarding_status(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Powers the Overview getting-started checklist."""
    tenant_id = user.tenant_id
    has_events = db.query(Event.id).filter(Event.tenant_id == tenant_id).first() is not None
    has_funnel = db.query(SavedFunnel.id).filter(SavedFunnel.tenant_id == tenant_id).first() is not None
    team_size = db.query(func.count(User.id)).filter(User.tenant_id == tenant_id).scalar() or 0
    return {
        "has_events": has_events,
        "has_funnel": has_funnel,
        "has_teammate": team_size > 1,
    }


# ---------------------------------------------------------------------------
# Settings: API key rotation + team management (the "Settings" page)
# ---------------------------------------------------------------------------

def require_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Only admins can do this")
    return user


def log_audit(db: Session, tenant_id: str, actor_email: str, action: str, target: str = "") -> None:
    """Fire-and-forget audit entry. Caller is expected to db.commit() afterward
    (this just adds to the session — kept separate so it can share the same
    commit as the action it's logging, avoiding a second round-trip)."""
    db.add(AuditLog(tenant_id=tenant_id, actor_email=actor_email, action=action, target=target))


@app.post("/api/v1/api-key/regenerate")
def regenerate_api_key(user: User = Depends(require_admin), db: Session = Depends(get_db)):
    # Revoke existing active keys, then issue a fresh one. Any integration
    # using the old key will start getting 401s immediately — that's the
    # point of rotation, but it's worth surfacing clearly in the UI.
    active_keys = db.query(ApiKey).filter(ApiKey.tenant_id == user.tenant_id, ApiKey.revoked == "").all()
    for k in active_keys:
        k.revoked = datetime.utcnow().isoformat()

    new_key = ApiKey(tenant_id=user.tenant_id)
    db.add(new_key)
    log_audit(db, user.tenant_id, user.email, "api_key.regenerate")
    db.commit()
    db.refresh(new_key)
    return {"api_key": new_key.key}


@app.get("/api/v1/team")
def list_team(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = db.query(User).filter(User.tenant_id == user.tenant_id).order_by(User.created_at.asc()).all()
    return {
        "members": [
            {"id": u.id, "email": u.email, "role": u.role, "created_at": u.created_at.isoformat()}
            for u in rows
        ]
    }


@app.post("/api/v1/team")
def add_team_member(payload: TeamMemberCreate, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    if db.query(User).filter(User.email == payload.email).first():
        raise HTTPException(status_code=400, detail="An account with that email already exists")

    member = User(
        tenant_id=admin.tenant_id,
        email=payload.email,
        hashed_password=hash_password(payload.password),
        role=payload.role,
    )
    db.add(member)
    log_audit(db, admin.tenant_id, admin.email, "team.add_member", target=payload.email)
    db.commit()
    db.refresh(member)
    return {"id": member.id, "email": member.email, "role": member.role}


@app.delete("/api/v1/team/{member_id}")
def remove_team_member(member_id: str, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    if member_id == admin.id:
        raise HTTPException(status_code=400, detail="You can't remove your own account")

    member = db.query(User).filter(User.id == member_id, User.tenant_id == admin.tenant_id).first()
    if not member:
        raise HTTPException(status_code=404, detail="Team member not found")

    db.delete(member)
    log_audit(db, admin.tenant_id, admin.email, "team.remove_member", target=member.email)
    db.commit()
    return {"ok": True}


@app.post("/api/v1/team/{member_id}/reset-password")
def admin_reset_member_password(member_id: str, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    """
    Admin-issued reset for a teammate. Returns the new temporary password
    in the response ONCE — there's no email provider wired up, so the admin
    is responsible for relaying it to the teammate out-of-band. A real
    production version would email the teammate a reset link instead of
    handing the admin a plaintext password to pass along.
    """
    member = db.query(User).filter(User.id == member_id, User.tenant_id == admin.tenant_id).first()
    if not member:
        raise HTTPException(status_code=404, detail="Team member not found")

    temp_password = secrets.token_urlsafe(9)
    member.hashed_password = hash_password(temp_password)
    log_audit(db, admin.tenant_id, admin.email, "team.reset_password", target=member.email)
    db.commit()
    return {"ok": True, "temporary_password": temp_password}


@app.get("/api/v1/audit-log")
def get_audit_log(limit: int = 50, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    limit = max(1, min(limit, 200))
    rows = db.query(AuditLog).filter(AuditLog.tenant_id == user.tenant_id).order_by(AuditLog.created_at.desc()).limit(limit).all()
    return {
        "entries": [
            {"actor_email": r.actor_email, "action": r.action, "target": r.target, "created_at": r.created_at.isoformat()}
            for r in rows
        ]
    }


# ---------------------------------------------------------------------------
# Demo data seeding (MVP convenience — not part of the real product surface)
# ---------------------------------------------------------------------------

@app.post("/api/v1/demo/seed")
def seed_demo_data(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    tenant_id = user.tenant_id
    event_names = ["signup_completed", "onboarding_step_1", "onboarding_step_2", "activated", "purchased"]
    now = datetime.utcnow()
    rows = []
    for u in range(120):
        end_user_id = f"demo_user_{u}"
        # each simulated user progresses through a random prefix of the funnel
        progress = random.choices([1, 2, 3, 4, 5], weights=[10, 20, 25, 25, 20])[0]
        for step_idx in range(progress):
            rows.append(Event(
                id=gen_id(),
                tenant_id=tenant_id,
                event_name=event_names[step_idx],
                end_user_id=end_user_id,
                properties={},
                occurred_at=now - timedelta(days=random.randint(0, 29), hours=random.randint(0, 23)),
            ))
    db.bulk_save_objects(rows)
    db.commit()
    return {"ok": True, "events_created": len(rows)}
