import os
from datetime import datetime, timedelta

from fastapi import Depends, HTTPException, status, Request, Header
from jose import jwt, JWTError
from passlib.context import CryptContext
from sqlalchemy.orm import Session

from database import get_db
from models import User, ApiKey, Tenant

# In production this MUST come from a secrets manager, not an env default.
# See ADR-002 (Secrets Management) in the architecture baseline doc.
SECRET_KEY = os.getenv("SESSION_SECRET", "dev-only-insecure-secret-change-me")
ALGORITHM = "HS256"
SESSION_COOKIE_NAME = "insightiq_session"
TOKEN_EXPIRE_HOURS = 24

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def hash_password(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(plain: str, hashed: str) -> bool:
    return pwd_context.verify(plain, hashed)


def create_session_token(user_id: str, tenant_id: str) -> str:
    expire = datetime.utcnow() + timedelta(hours=TOKEN_EXPIRE_HOURS)
    payload = {"sub": user_id, "tenant_id": tenant_id, "exp": expire}
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def decode_session_token(token: str) -> dict:
    try:
        return jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except JWTError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired session")


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    payload = decode_session_token(token)
    user = db.query(User).filter(User.id == payload.get("sub")).first()
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")
    return user


def get_tenant_from_api_key(
    x_api_key: str = Header(..., alias="X-API-Key"),
    db: Session = Depends(get_db),
) -> Tenant:
    """
    Every event-ingestion request must carry a per-tenant API key.
    This is the tenant-isolation boundary for the ingestion path —
    there is no way to write events into another tenant's data even
    with a valid key, because the tenant_id is derived server-side
    from the key itself, never taken from the request body.
    """
    key_row = db.query(ApiKey).filter(ApiKey.key == x_api_key, ApiKey.revoked == "").first()
    if not key_row:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key")
    return key_row.tenant
