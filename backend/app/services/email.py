from __future__ import annotations

import html as html_lib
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


def _branded_link_html(
    *,
    heading: str,
    intro: str,
    button_label: str,
    url: str,
    expiry_note: str,
) -> str:
    safe_heading = html_lib.escape(heading)
    safe_intro = html_lib.escape(intro)
    safe_button = html_lib.escape(button_label)
    safe_url = html_lib.escape(url, quote=True)
    safe_expiry = html_lib.escape(expiry_note)
    return (
        "<!doctype html><html><body style=\"margin:0;padding:24px;background:#f8fafc;"
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#0f172a;\">"
        "<div style=\"max-width:480px;margin:0 auto;background:#ffffff;border:1px solid #e2e8f0;"
        "border-radius:16px;padding:28px 24px;\">"
        "<p style=\"margin:0 0 12px;font-size:13px;font-weight:700;letter-spacing:0.06em;"
        "text-transform:uppercase;color:#4f46e5;\">PDF Chatbot</p>"
        f"<h1 style=\"margin:0 0 12px;font-size:22px;line-height:1.25;color:#0f172a;\">{safe_heading}</h1>"
        f"<p style=\"margin:0 0 22px;font-size:14px;line-height:1.55;color:#334155;\">{safe_intro}</p>"
        f"<p style=\"margin:0 0 22px;\"><a href=\"{safe_url}\" style=\"display:inline-block;"
        "padding:12px 22px;border-radius:999px;background:#0f172a;color:#ffffff;font-size:14px;"
        f"font-weight:600;text-decoration:none;\">{safe_button}</a></p>"
        f"<p style=\"margin:0 0 12px;font-size:12px;line-height:1.5;color:#64748b;\">{safe_expiry}</p>"
        "<p style=\"margin:0;font-size:11.5px;line-height:1.5;color:#94a3b8;word-break:break-all;\">"
        f"Or paste this link into your browser:<br />{safe_url}</p>"
        "</div></body></html>"
    )


def send_password_reset_email(to: str, reset_url: str) -> bool:
    if not (reset_url.startswith("https://") or reset_url.startswith("http://")):
        logger.warning("Refused to send password reset email with invalid link scheme")
        return False
    return send_email(
        to,
        "Change or reset your PDF Chatbot password",
        (
            "Use this link to change or reset your PDF Chatbot password (expires in 30 minutes):\n\n"
            f"{reset_url}\n\n"
            "If you didn't request this, you can safely ignore this email."
        ),
        html=_branded_link_html(
            heading="Change your password",
            intro="Click below to securely choose a new PDF Chatbot password. After updating, all existing sessions and API keys will be signed out.",
            button_label="Set New Password",
            url=reset_url,
            expiry_note="This single-use link expires in 30 minutes. If you didn't request this, ignore this email.",
        ),
    )


def send_password_changed_email(to: str, reset_url: str | None = None) -> bool:
    if reset_url and not (reset_url.startswith("https://") or reset_url.startswith("http://")):
        logger.warning("Refused to send password changed alert with invalid link scheme")
        return False
    if reset_url:
        text = (
            "Your PDF Chatbot password was just changed.\n\n"
            "For your security, existing sessions and API keys were revoked.\n\n"
            f"If this wasn't you, secure your account immediately by resetting your password:\n{reset_url}\n"
        )
        html = _branded_link_html(
            heading="Your password was changed",
            intro="Your PDF Chatbot password was just updated and existing sessions/API keys were revoked for your security. If this was you, no action is needed.",
            button_label="Wasn't You? Reset Password",
            url=reset_url,
            expiry_note="If you did not make this change, click above right away to regain control of your account.",
        )
    else:
        text = (
            "Your PDF Chatbot password was just changed.\n\n"
            "For your security, existing sessions and API keys were revoked.\n"
            "If this wasn't you, reset your password immediately from the sign-in page.\n"
        )
        html = (
            "<!doctype html><html><body style=\"margin:0;padding:24px;background:#f8fafc;"
            "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#0f172a;\">"
            "<div style=\"max-width:480px;margin:0 auto;background:#ffffff;border:1px solid #e2e8f0;"
            "border-radius:16px;padding:28px 24px;\">"
            "<p style=\"margin:0 0 12px;font-size:13px;font-weight:700;letter-spacing:0.06em;"
            "text-transform:uppercase;color:#4f46e5;\">PDF Chatbot</p>"
            "<h1 style=\"margin:0 0 12px;font-size:22px;line-height:1.25;color:#0f172a;\">Your password was changed</h1>"
            "<p style=\"margin:0 0 12px;font-size:14px;line-height:1.55;color:#334155;\">"
            "Your PDF Chatbot password was just updated and existing sessions/API keys were revoked for your security."
            "</p>"
            "<p style=\"margin:0;font-size:12px;line-height:1.5;color:#64748b;\">"
            "If this wasn't you, reset your password immediately from the sign-in page.</p>"
            "</div></body></html>"
        )
    return send_email(to, "Security alert: your PDF Chatbot password was changed", text, html=html)


def send_verification_email(to: str, verify_url: str) -> bool:
    if not (verify_url.startswith("https://") or verify_url.startswith("http://")):
        logger.warning("Refused to send verification email with invalid link scheme")
        return False
    return send_email(
        to,
        "Verify your PDF Chatbot email to sign in",
        (
            "Confirm your email address to activate and sign in to your PDF Chatbot account "
            "(link expires in 24 hours):\n\n"
            f"{verify_url}\n\n"
            "If you didn't create this account, you can safely ignore this email."
        ),
        html=_branded_link_html(
            heading="Verify your email",
            intro="Click the button below to confirm your email address and sign straight into PDF Chatbot.",
            button_label="Verify Email & Sign In",
            url=verify_url,
            expiry_note="This single-use link expires in 24 hours. If you didn't create an account, ignore this email.",
        ),
    )


def send_ingestion_failure_email(*, user_email: str | None, document_title: str, error: str) -> bool:
    if not user_email:
        return False
    return send_email(
        user_email,
        f"PDFChat couldn't index “{document_title}”",
        f"Document: {document_title}\nReason: {error}\n\nOpen your library to retry the upload.",
    )

