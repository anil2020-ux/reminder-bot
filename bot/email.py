import os
import smtplib
import ssl
from email.message import EmailMessage

from email_validator import EmailNotValidError, validate_email

from .email_layout import render
from .notifications import LABELS


def address(value):
    try:
        return validate_email(
            value, check_deliverability=False, allow_smtputf8=False
        ).normalized
    except EmailNotValidError as exc:
        raise ValueError(str(exc)) from exc


def message(data):
    msg = EmailMessage()
    msg["From"] = address(os.environ["SMTP_FROM"])
    msg["To"] = ", ".join(data["recipient"])
    label = LABELS[data.get("event", "reminder")]
    msg["Subject"] = f"[{label}] {data['title']} - {data['date']}"
    msg.set_content(
        data["text"]
        + "\n\nReplies do not update the task. All recipients are visible in the To field."
    )
    msg.add_alternative(render(data), subtype="html")
    return msg


def send(data):
    msg = message(data)
    secure = os.getenv("SMTP_SSL", "false").lower() == "true"
    context = ssl.create_default_context()
    client = smtplib.SMTP_SSL if secure else smtplib.SMTP
    with client(
        os.environ["SMTP_HOST"],
        int(os.getenv("SMTP_PORT", "587")),
        timeout=20,
        **({"context": context} if secure else {}),
    ) as smtp:
        if not secure:
            smtp.starttls(context=context)
        if os.getenv("SMTP_USER"):
            smtp.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
        return smtp.send_message(msg, to_addrs=data.get("envelope"))
