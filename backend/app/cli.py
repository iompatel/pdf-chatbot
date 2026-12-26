"""Admin bootstrap CLI.

Usage:
    python -m app.cli create-admin --email admin@example.com --name "Admin User" --role super_admin
    python -m app.cli promote-user --email someone@example.com --role admin

Passwords are read from ``PDFCHAT_ADMIN_PASSWORD`` or prompted interactively so they never
appear in shell history or process lists.
"""

from __future__ import annotations

import argparse
import getpass
import os
import re
import sys

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import init_db, session_scope
from app.core.security import hash_password
from app.models import USER_ROLES, AuditLog, User, utcnow
from app.schemas import Preferences, _validate_password

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_ADMIN_PASSWORD_ENV = "PDFCHAT_ADMIN_PASSWORD"


def _normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def create_admin(
    db: Session,
    *,
    email: str,
    full_name: str,
    password: str,
    role: str = "super_admin",
) -> User:
    normalized = _normalize_email(email)
    if not _EMAIL_RE.match(normalized):
        raise ValueError("Please provide a valid email address.")
    if role not in USER_ROLES:
        raise ValueError(f"Role must be one of: {', '.join(USER_ROLES)}.")
    cleaned_name = " ".join((full_name or "").split())
    if len(cleaned_name) < 2:
        raise ValueError("Please provide a full name.")
    try:
        _validate_password(password)
    except ValueError as exc:
        raise ValueError(str(exc)) from exc
    if db.scalar(select(User.id).where(User.email == normalized)) is not None:
        raise ValueError(f"A user with email {normalized} already exists. Use promote-user instead.")
    settings = get_settings()
    now = utcnow()
    user = User(
        email=normalized,
        password_hash=hash_password(password),
        full_name=cleaned_name[:160],
        email_verified=True,
        preferences=Preferences().model_dump(),
        storage_quota_b=settings.default_storage_quota_bytes,
        role=role,
        status="active",
        plan_tier="free",
        force_password_reset=False,
        last_login_at=None,
        created_at=now,
        updated_at=now,
    )
    db.add(user)
    db.flush()
    db.add(
        AuditLog(
            actor_user_id=None,
            actor_email="cli",
            action="cli.create_admin",
            target_type="user",
            target_id=user.id,
            before_json=None,
            after_json={"email": user.email, "role": user.role, "status": user.status},
        )
    )
    db.flush()
    return user


def promote_user(db: Session, *, email: str, role: str) -> User:
    normalized = _normalize_email(email)
    if role not in USER_ROLES:
        raise ValueError(f"Role must be one of: {', '.join(USER_ROLES)}.")
    user = db.scalar(select(User).where(User.email == normalized))
    if user is None:
        raise ValueError(f"No user found with email {normalized}.")
    if (user.status or "active") == "deleted":
        raise ValueError("Cannot change the role of a deleted user.")
    if user.role == "super_admin" and role != "super_admin" and (user.status or "active") == "active":
        others = db.scalars(
            select(User.id).where(
                User.role == "super_admin",
                User.status == "active",
                User.id != user.id,
            )
        ).all()
        if not others:
            raise ValueError("At least one active super admin must remain.")
    before = {"role": user.role, "status": user.status}
    user.role = role
    if (user.status or "active") in {"suspended", "pending_verification"} and role in {"admin", "super_admin"}:
        user.status = "active"
        user.suspended_reason = None
        user.suspended_at = None
    user.updated_at = utcnow()
    db.add(
        AuditLog(
            actor_user_id=None,
            actor_email="cli",
            action="cli.promote_user",
            target_type="user",
            target_id=user.id,
            before_json=before,
            after_json={"role": user.role, "status": user.status},
        )
    )
    db.flush()
    return user


def _resolve_password() -> str:
    env_password = os.environ.get(_ADMIN_PASSWORD_ENV)
    if env_password:
        return env_password
    if not sys.stdin.isatty():
        raise ValueError(
            f"No password provided. Set {_ADMIN_PASSWORD_ENV} or run interactively to be prompted."
        )
    first = getpass.getpass("Admin password: ")
    second = getpass.getpass("Confirm password: ")
    if first != second:
        raise ValueError("Passwords did not match.")
    return first


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="PDF Chatbot admin bootstrap CLI.")
    sub = parser.add_subparsers(dest="command", required=True)

    create = sub.add_parser("create-admin", help="Create a new admin/staff account.")
    create.add_argument("--email", required=True)
    create.add_argument("--name", required=True)
    create.add_argument("--role", default="super_admin", choices=list(USER_ROLES))

    promote = sub.add_parser("promote-user", help="Change an existing user's role.")
    promote.add_argument("--email", required=True)
    promote.add_argument("--role", required=True, choices=list(USER_ROLES))
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    init_db()
    try:
        if args.command == "create-admin":
            password = _resolve_password()
            with session_scope() as db:
                user = create_admin(
                    db,
                    email=args.email,
                    full_name=args.name,
                    password=password,
                    role=args.role,
                )
                print(f"Created {user.role} account for {user.email} ({user.id}).")
        elif args.command == "promote-user":
            with session_scope() as db:
                user = promote_user(db, email=args.email, role=args.role)
                print(f"Updated {user.email} role to {user.role}.")
        else:  # pragma: no cover - argparse rejects unknown commands
            parser.error("Unknown command.")
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
