"""Էլեկտրոնային նամակներ․ SMTP կամ ֆայլային backend (զարգացման համար)։"""
import smtplib
import ssl
import uuid
from email.message import EmailMessage
from pathlib import Path

from ..applications import STATUS_LABELS
from ..db import loads
from ..timeutil import fmt_local


class EmailError(Exception):
    pass


def send(cfg, to, subject, body):
    msg = EmailMessage()
    msg["From"] = cfg.EMAIL_FROM
    msg["To"] = to
    msg["Subject"] = subject
    msg["Message-ID"] = f"<{uuid.uuid4()}@apaga>"
    msg.set_content(body)
    if cfg.EMAIL_BACKEND == "file":
        d = Path(cfg.EMAIL_FILE_DIR)
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{uuid.uuid4().hex}.eml").write_bytes(bytes(msg))
        return "file"
    if cfg.EMAIL_BACKEND == "smtp":
        if not cfg.SMTP_HOST:
            raise EmailError("SMTP_HOST սահմանված չէ")
        try:
            with smtplib.SMTP(cfg.SMTP_HOST, cfg.SMTP_PORT, timeout=20) as s:
                if cfg.SMTP_STARTTLS:
                    s.starttls(context=ssl.create_default_context())
                if cfg.SMTP_USER:
                    s.login(cfg.SMTP_USER, cfg.SMTP_PASSWORD)
                s.send_message(msg)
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
