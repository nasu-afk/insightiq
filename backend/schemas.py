from datetime import datetime
from typing import Optional, Any
from pydantic import BaseModel, EmailStr, Field


class SignupRequest(BaseModel):
    company_name: str = Field(min_length=1, max_length=200)
    email: EmailStr
    password: str = Field(min_length=8, max_length=200)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class EventIngest(BaseModel):
    event_name: str = Field(min_length=1, max_length=200)
    end_user_id: str = Field(min_length=1, max_length=200)
    properties: dict[str, Any] = Field(default_factory=dict)
    occurred_at: Optional[datetime] = None


class EventBatchIngest(BaseModel):
    events: list[EventIngest]


class SegmentFilter(BaseModel):
    key: str = Field(min_length=1, max_length=100)
    value: str = Field(min_length=1, max_length=200)


class FunnelCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    steps: list[str] = Field(min_length=1, max_length=10)
    filters: list[SegmentFilter] = Field(default_factory=list, max_length=5)


class TeamMemberCreate(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=200)
    role: str = Field(default="analyst", pattern="^(admin|analyst|viewer)$")


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    token: str
    new_password: str = Field(min_length=8, max_length=200)
