"""Sends email over SMTP, which every email provider offers."""

from __future__ import annotations

import asyncio
import logging
import smtplib
import ssl
from email.message import EmailMessage

from agenteval.config import Settings

log = logging.getLogger("agenteval.mail")


def _deliver(settings: Settings, message: EmailMessage) -> None:
    assert settings.smtp_host is not None
    tls = ssl.create_default_context()
    if settings.smtp_port == 465:  # encrypted from the first byte, so there is no STARTTLS
        server: smtplib.SMTP = smtplib.SMTP_SSL(settings.smtp_host, 465, timeout=15, context=tls)
    else:
        server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15)
    with server:
        if settings.smtp_starttls and settings.smtp_port != 465:
            server.starttls(context=tls)
        if settings.smtp_user:
            server.login(settings.smtp_user, settings.smtp_password or "")
        server.send_message(message)


async def send(settings: Settings, to: str, subject: str, text: str) -> None:
    """Never raises: it runs after the reply has gone out. A failure is logged for the server's operator."""
    message = EmailMessage()
    try:
        message["From"], message["To"], message["Subject"] = settings.smtp_from, to, subject
        message.set_content(text)
        await asyncio.to_thread(_deliver, settings, message)
    except (OSError, smtplib.SMTPException, ValueError) as exc:
        log.error("email not sent: %s: %s", type(exc).__name__, exc)
