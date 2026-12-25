"""Email notices over SMTP (NotifyPort): AWS SES's SMTP interface, any relay, or the local stack's Mailpit.

TLS: implicit TLS ("ssl", RFC 8314 prefers it for submission, port 465) or STARTTLS ("starttls", 587);
"none" only on a loopback host. Messages are plain text built with `email.message.EmailMessage`, whose
default policy refuses CR/LF in headers (header injection). Templates are fixed here; data fills them
with `string.Template.safe_substitute`, never a format string. The recipient is looked up by user id.
"""

from __future__ import annotations

import smtplib
import ssl
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from email.message import EmailMessage
from string import Template
from typing import Literal
from uuid import UUID

from shasmi.core.problems import ProblemType, ShasmiError

__all__ = ["TEMPLATES", "Notice", "SmtpConfig", "SmtpNotify"]

TlsMode = Literal["ssl", "starttls", "none"]


@dataclass(frozen=True, slots=True)
class Notice:
    """One email template: subject and body with $placeholders."""

    subject: str
    body: str


TEMPLATES: Mapping[str, Notice] = {
    "job.done": Notice("Your $what is ready", "Your $what for $project is ready in Shasmi.\n"),
    "job.failed": Notice("Your $what didn't finish", "Your $what for $project didn't finish: $reason\n"),
}


@dataclass(frozen=True, slots=True)
class SmtpConfig:
    """How to reach the SMTP server. `password` comes from SecretsPort."""

    host: str
    port: int
    sender: str
    tls: TlsMode = "starttls"
    username: str | None = None
    password: str | None = None
    timeout: float = 10.0


class SmtpNotify:
    """NotifyPort: one email per notice, to the address of `to_user` (None means no mail is sent)."""

    def __init__(
        self, cfg: SmtpConfig, recipient: Callable[[UUID, UUID], str | None],
        templates: Mapping[str, Notice] = TEMPLATES, smtp: type[smtplib.SMTP] = smtplib.SMTP,
        smtp_ssl: type[smtplib.SMTP_SSL] = smtplib.SMTP_SSL,
    ) -> None:  # fmt: skip
        self._cfg, self._recipient, self._templates = cfg, recipient, templates
        self._smtp, self._smtp_ssl = smtp, smtp_ssl

    def send(self, org_id: UUID, to_user: UUID, template: str, data: Mapping[str, str]) -> None:
        """Send one notice."""
        notice = self._templates.get(template)
        if notice is None:
            raise ShasmiError(ProblemType.INTERNAL, "Unknown notice template", template)
        to = self._recipient(org_id, to_user)
        if not to:
            return
        msg = EmailMessage()
        msg["From"], msg["To"] = self._cfg.sender, to
        msg["Subject"] = Template(notice.subject).safe_substitute(data)
        msg.set_content(Template(notice.body).safe_substitute(data))
        self._deliver(msg)

    def _deliver(self, msg: EmailMessage) -> None:
        c = self._cfg
        tls = ssl.create_default_context()
        if c.tls == "ssl":
            conn: smtplib.SMTP = self._smtp_ssl(c.host, c.port, timeout=c.timeout, context=tls)
        else:
            conn = self._smtp(c.host, c.port, timeout=c.timeout)
        with conn:
            if c.tls == "starttls":
                conn.starttls(context=tls)
            if c.username:
                conn.login(c.username, c.password or "")
            conn.send_message(msg)
