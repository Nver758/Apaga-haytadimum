"""Էլեկտրոնային նամակներ․ Resend HTTPS, SMTP կամ տեղական զարգացման ֆայլեր։"""
import smtplib
import ssl
import uuid
from email.message import EmailMessage
from pathlib import Path

import requests

from ..applications import STATUS_LABELS
from ..db import loads
from ..timeutil import fmt_local


class EmailError(Exception):
    pass


def configuration_error(cfg):
    if cfg.EMAIL_BACKEND == "file":
        if cfg.APP_ENV == "production" or cfg.RUNNING_ON_RENDER:
            return "Ֆայլային նամակները թույլատրված են միայն տեղական զարգացման և փորձարկման համար"
        return None
    if cfg.EMAIL_BACKEND == "smtp":
        return None if cfg.SMTP_HOST else "SMTP_HOST սահմանված չէ"
    if cfg.EMAIL_BACKEND == "resend":
        if not cfg.RESEND_API_KEY:
            return "RESEND_API_KEY սահմանված չէ"
        if not cfg.EMAIL_FROM or "example.invalid" in cfg.EMAIL_FROM:
            return "EMAIL_FROM ուղարկողի հասցեն սահմանված չէ"
        return None
    return "Էլ. նամակների ուղարկման անհայտ ռեժիմ"


def send(cfg, to, subject, body):
    error = configuration_error(cfg)
    if error:
        raise EmailError(error)
    msg = EmailMessage()
    msg["From"] = cfg.EMAIL_FROM
    msg["To"] = to
    msg["Subject"] = subject
    msg["Message-ID"] = f"<{uuid.uuid4()}@apaga>"
    msg.set_content(body)
    if cfg.EMAIL_BACKEND == "file":
        try:
            d = Path(cfg.EMAIL_FILE_DIR)
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{uuid.uuid4().hex}.eml").write_bytes(bytes(msg))
        except OSError as exc:
            raise EmailError(type(exc).__name__) from exc
        return "file"
    if cfg.EMAIL_BACKEND == "resend":
        try:
            response = requests.post(
                "https://api.resend.com/emails",
                headers={"Authorization": f"Bearer {cfg.RESEND_API_KEY}"},
                json={"from": cfg.EMAIL_FROM, "to": [to], "subject": subject, "text": body},
                timeout=20,
            )
            if not response.ok:
                raise EmailError(f"Resend HTTP {response.status_code}")
            result = response.json()
            if not isinstance(result, dict) or not isinstance(result.get("id"), str) or not result["id"]:
                raise EmailError("Resend-ը չի հաստատել նամակի ընդունումը")
        except (requests.RequestException, ValueError) as exc:
            raise EmailError(f"Resend {type(exc).__name__}") from exc
        return "resend"
    if cfg.EMAIL_BACKEND == "smtp":
        try:
            with smtplib.SMTP(cfg.SMTP_HOST, cfg.SMTP_PORT, timeout=20) as s:
                if cfg.SMTP_STARTTLS:
                    s.starttls(context=ssl.create_default_context())
                if cfg.SMTP_USER:
                    s.login(cfg.SMTP_USER, cfg.SMTP_PASSWORD)
                refused = s.send_message(msg)
                if refused:
                    raise EmailError("SMTP-ն մերժել է ստացողին")
        except (smtplib.SMTPException, OSError) as e:
            raise EmailError(type(e).__name__)
        return "smtp"
    raise EmailError(f"Անհայտ EMAIL_BACKEND՝ {cfg.EMAIL_BACKEND}")


def render(db, name, **ctx):
    t = db.get_setting("email_templates", {}).get(name)
    if not t:
        raise EmailError(f"Ձևանմուշ '{name}' չկա")
    f = db.get_setting("foundation", {})
    ctx.setdefault("foundation", f"{f.get('name_hy', '')}\n{f.get('email', '')} | {f.get('phone', '')}")

    class D(dict):
        def __missing__(self, k):
            return ""
    return t["subject"].format_map(D(ctx)), t["body"].format_map(D(ctx))


def deliver(db, cfg, ev):
    """Outbox handler․ վերադարձնում է (status, error)։"""
    app = db.one("SELECT * FROM applications WHERE id=?", (ev["application_id"],))
    if not app or app["anonymized_at"]:
        return "cancelled", "Տվյալները հեռացված են"
    intake = db.one("SELECT * FROM intakes WHERE id=?", (app["intake_id"],))
    link = f"{cfg.PUBLIC_BASE_URL}/me"
    ctx = dict(first_name=app["first_name"] or "", number=app["number"], intake=intake["name"], link=link)
    payload = loads(ev["payload_json"], {})
    if ev["kind"] == "submitted":
        subj, body = render(db, "submitted", **ctx)
    elif ev["kind"] == "info_request":
        ir = db.one("SELECT * FROM info_requests WHERE id=?", (payload.get("request_id"),))
        subj, body = render(db, "info_request", message=ir["message"], due=fmt_local(ir["due_at"]), **ctx)
    elif ev["kind"] == "status":
        subj, body = render(db, "status", status=STATUS_LABELS.get(app["status"], app["status"]), public_text=app["public_status_text"], **ctx)
    else:
        return "failed", f"Անհայտ նամակի տեսակ՝ {ev['kind']}"
    try:
        send(cfg, app["email"], subj, body)
    except EmailError as e:
        return "temp_error", str(e)
    return "done", None
