from __future__ import annotations

import logging
import smtplib
import ssl
from email.message import EmailMessage

from app.core.config import get_settings

logger = logging.getLogger(__name__)


def is_email_configured() -> bool:
    return bool(getattr(get_settings(), "smtp_host", ""))


def send_email(to: str, subject: str, body: str, *, html: str | None = None) -> bool:
    """Send transactional email via SMTP. Logs and returns False when unconfigured."""
    settings = get_settings()
    if not to:
        return False
    if not is_email_configured():
        logger.info("Email not configured; skipped '%s' to %s", subject, to)
        return False
    try:
        message = EmailMessage()
        message["Subject"] = subject
        message["From"] = settings.smtp_from
        message["To"] = to
        message.set_content(body)
        if html:
            message.add_alternative(html, subtype="html")
        port = int(settings.smtp_port or 587)
        context = ssl.create_default_context()
        if settings.smtp_tls and port == 465:
            with smtplib.SMTP_SSL(settings.smtp_host, port, timeout=15, context=context) as server:
                if settings.smtp_user:
                    server.login(settings.smtp_user, settings.smtp_password)
                server.send_message(message)
        else:
            with smtplib.SMTP(settings.smtp_host, port, timeout=15) as server:
                if settings.smtp_tls:
                    # Fail closed with verified TLS; never send credentials unverified or in plaintext.
                    server.starttls(context=context)
                if settings.smtp_user:
                    server.login(settings.smtp_user, settings.smtp_password)
                server.send_message(message)
        return True
    except Exception:
        logger.exception("Failed to send email '%s' to %s", subject, to)
        return False


def send_password_reset_email(to: str, reset_url: str) -> bool:
    return send_email(
        to,
        "Reset your PDFChat password",
        f"Use this link to reset your password (expires soon):\n\n{reset_url}\n\nIf you didn't request this, ignore this email.",
    )


def send_verification_email(to: str, verify_url: str) -> bool:
    return send_email(
        to,
        "Verify your PDFChat email",
        f"Confirm your email address by opening this link:\n\n{verify_url}\n",
    )


def send_ingestion_failure_email(*, user_email: str | None, document_title: str, error: str) -> bool:
    if not user_email:
        return False
    return send_email(
        user_email,
        f"PDFChat couldn't index “{document_title}”",
        f"Document: {document_title}\nReason: {error}\n\nOpen your library to retry the upload.",
    )

