"""
Core data model for the InsightIQ MVP (product/usage analytics wedge).

Multi-tenancy: every row that belongs to a customer carries tenant_id.
For the MVP this isolation is enforced in the application layer (every
query is scoped by tenant_id from the authenticated session/API key).
A production baseline would harden this with database-level Row Level
Security — see ADR-003 in the architecture doc for that decision.
"""
import uuid
import secrets
from datetime import datetime

from sqlalchemy import (
    Column, String, DateTime, ForeignKey, JSON, Index, Boolean
)
from sqlalchemy.orm import relationship

from database import Base


def gen_id() -> str:
    return uuid.uuid4().hex


class Tenant(Base):
    __tablename__ = "tenants"

    id = Column(String, primary_key=True, default=gen_id)
    name = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    users = relationship("User", back_populates="tenant", cascade="all, delete-orphan")
    api_keys = relationship("ApiKey", back_populates="tenant", cascade="all, delete-orphan")
    events = relationship("Event", back_populates="tenant", cascade="all, delete-orphan")
    saved_funnels = relationship("SavedFunnel", back_populates="tenant", cascade="all, delete-orphan")


class User(Base):
    """A dashboard user (analyst/admin) — NOT the same as an end-user event actor."""
    __tablename__ = "users"

    id = Column(String, primary_key=True, default=gen_id)
    tenant_id = Column(String, ForeignKey("tenants.id"), nullable=False, index=True)
    email = Column(String, nullable=False, unique=True, index=True)
    hashed_password = Column(String, nullable=False)
    role = Column(String, default="analyst")  # admin | analyst | viewer — every user-creation path sets this explicitly; this default only guards against a future path that forgets to
    created_at = Column(DateTime, default=datetime.utcnow)

    tenant = relationship("Tenant", back_populates="users")


class ApiKey(Base):
    """Used by customer's backend/SDK to send events in via POST /api/v1/events."""
    __tablename__ = "api_keys"

    id = Column(String, primary_key=True, default=gen_id)
    tenant_id = Column(String, ForeignKey("tenants.id"), nullable=False, index=True)
    key = Column(String, nullable=False, unique=True, index=True, default=lambda: f"iiq_{secrets.token_hex(20)}")
    created_at = Column(DateTime, default=datetime.utcnow)
    revoked = Column(String, default="")  # empty = active; timestamp string when revoked

    tenant = relationship("Tenant", back_populates="api_keys")


class Event(Base):
    """A single product event, e.g. 'signup_completed', 'onboarding_step_2'."""
    __tablename__ = "events"

    id = Column(String, primary_key=True, default=gen_id)
    tenant_id = Column(String, ForeignKey("tenants.id"), nullable=False, index=True)
    event_name = Column(String, nullable=False, index=True)
    end_user_id = Column(String, nullable=False, index=True)  # the tenant's own end-user identifier
    properties = Column(JSON, default=dict)
    occurred_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)
    received_at = Column(DateTime, default=datetime.utcnow)

    tenant = relationship("Tenant", back_populates="events")

    __table_args__ = (
        Index("ix_events_tenant_name_time", "tenant_id", "event_name", "occurred_at"),
        # Covers the Users list/export GROUP BY (tenant_id, end_user_id).
        Index("ix_events_tenant_end_user", "tenant_id", "end_user_id"),
        # Covers the Live view's ORDER BY received_at — the highest-frequency
        # query in the app (polled every 5s per open tab).
        Index("ix_events_tenant_received", "tenant_id", "received_at"),
    )


class SavedFunnel(Base):
    """A user-defined funnel: an ordered list of event names to analyze together."""
    __tablename__ = "saved_funnels"

    id = Column(String, primary_key=True, default=gen_id)
    tenant_id = Column(String, ForeignKey("tenants.id"), nullable=False, index=True)
    name = Column(String, nullable=False)
    steps = Column(JSON, nullable=False)  # ordered list of event_name strings
    # Optional segmentation: list of {"key": str, "value": str} property filters,
    # AND-ed together. Applied to EVERY step's events uniformly (not just the
    # entry step) — see compute_funnel() in main.py for the exact semantics.
    filters = Column(JSON, nullable=False, default=list)
    created_at = Column(DateTime, default=datetime.utcnow)

    tenant = relationship("Tenant", back_populates="saved_funnels")


class PasswordResetToken(Base):
    """
    Self-service password reset token. No email provider is configured in
    this MVP, so the reset link is printed to the server console instead of
    emailed — see auth.py / README for how to wire up a real email provider.
    """
    __tablename__ = "password_reset_tokens"

    id = Column(String, primary_key=True, default=gen_id)
    user_id = Column(String, ForeignKey("users.id"), nullable=False, index=True)
    token = Column(String, nullable=False, unique=True, index=True, default=lambda: secrets.token_urlsafe(32))
    created_at = Column(DateTime, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=False)
    used = Column(Boolean, default=False)


class AuditLog(Base):
    """
    Records admin/mutating actions for a tenant — API key rotation, team
    changes, funnel create/delete. NOT every read/view, and not routine
    logins (that would be noise, not a trust signal). actor_email is
    denormalized (stored as text, not just a foreign key) so the log stays
    readable even if that user is later removed from the team.
    """
    __tablename__ = "audit_logs"

    id = Column(String, primary_key=True, default=gen_id)
    tenant_id = Column(String, ForeignKey("tenants.id"), nullable=False, index=True)
    actor_email = Column(String, nullable=False)
    action = Column(String, nullable=False)  # e.g. "team.add_member", "api_key.regenerate"
    target = Column(String, default="")      # e.g. the affected email or funnel name
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
