from __future__ import annotations

import logging
import os
import re
from typing import Any

from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import init_db, session_scope
from app.core.security import hash_password
from app.models import User

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def seed_admin(
    *,
    email: str,
    full_name: str,
    password: str,
    role: str = "admin",
) -> dict[str, Any]:
    """Dev-only helper to seed a staff account. Never runs when ENVIRONMENT=production."""
    settings = get_settings()
    if settings.is_production:
        return {"created": False, "reason": "Refusing to seed an admin account in production."}
    from app.models import USER_ROLES
    from app.schemas import Preferences, _validate_password

    normalized = (email or "").strip().lower()
    if not _EMAIL_RE.match(normalized):
        raise ValueError("A valid email is required.")
    if role not in USER_ROLES:
        raise ValueError(f"Role must be one of: {', '.join(USER_ROLES)}.")
    _validate_password(password)
    with session_scope() as db:
        existing = db.scalar(select(User).where(User.email == normalized))
        if existing is not None:
            return {"created": False, "reason": "An account with that email already exists.", "id": existing.id}
        user = User(
            email=normalized,
            password_hash=hash_password(password),
            full_name=" ".join(full_name.split())[:160] or "Seed Admin",
            email_verified=True,
            preferences=Preferences().model_dump(),
            storage_quota_b=settings.default_storage_quota_bytes,
            role=role,
            status="active",
            plan_tier="free",
        )
        db.add(user)
        db.flush()
        return {"created": True, "id": user.id, "email": user.email, "role": user.role}


def main() -> None:  # pragma: no cover - CLI helper
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    email = os.environ.get("PDFCHAT_SEED_ADMIN_EMAIL", "")
    password = os.environ.get("PDFCHAT_SEED_ADMIN_PASSWORD", "")
    if not email or not password:
        print("Skipping admin seed: set PDFCHAT_SEED_ADMIN_EMAIL and PDFCHAT_SEED_ADMIN_PASSWORD.")
        return
    init_db()
    admin_result = seed_admin(
        email=email,
        full_name=os.environ.get("PDFCHAT_SEED_ADMIN_NAME", "Seed Admin"),
        password=password,
        role=os.environ.get("PDFCHAT_SEED_ADMIN_ROLE", "admin"),
    )
    print(admin_result)


if __name__ == "__main__":  # pragma: no cover
    main()
