"""Telegram Bot API․ հաղորդագրություն լիազորված մասնավոր chat/group-ին։
Token-ը և chat ID-ները միայն սերվերային միջավայրի փոփոխականներում են։"""
import html

import requests

from ..applications import STATUS_LABELS
from ..db import loads
from ..rules import FORM_LABELS, display_value, load_fields
from ..timeutil import fmt_short

LIMIT = 3900  # Telegram-ի 4096 նիշի սահմանից ներքև՝ վերնագրի համար պաշարով


class TgResult:
    def __init__(self, status, error=None, retry_after=None, ref=None):
        self.status, self.error, self.retry_after, self.ref = status, error, retry_after, ref or {}


def _e(s):
    return html.escape("" if s is None else str(s), quote=False)


def build_text_blocks(db, app, kind, settings):
    tg = settings.get("telegram", {})
    answers = loads(app["answers_json"], {})
    fields = load_fields(db, app["form_version_id"], include_disabled=True)
    by_key = {f["field_key"]: f for f in fields}
    specs = {r["id"]: r["name"] for r in db.q("SELECT id,name FROM specialties")}
    unis = {r["id"]: r["name"] for r in db.q("SELECT id,name FROM universities")}
    tmpl = db.get_setting("telegram_template", {"header": "Նոր հայտ", "revision_header": "Հայտը թարմացվել է"})
    head = {"submitted": tmpl.get("header", "Նոր հայտ"), "revision": tmpl.get("revision_header", "Հայտը թարմացվել է"),
            "status": "Կարգավիճակի փոփոխություն", "test": "ԹԵՍՏԱՅԻՆ ՀԱՂՈՐԴԱԳՐՈՒԹՅՈՒՆ (հորինված տվյալներ)"}.get(kind, kind)
    sp = answers.get("program_specialty")
    lines = [f"<b>{_e(head)}</b>", f"Համար՝ <b>{_e(app['number'])}</b> (revision {app['revision']})",
             f"Անուն/ազգանուն՝ {_e(app['first_name'])} {_e(app['last_name'])}",
             f"Բուհ՝ {_e(app['university'])}",
             f"Ուղղություն՝ {_e(display_value(by_key.get('program_specialty'), sp, specs) if sp else '')}",
             f"Ուսուցում՝ {_e(FORM_LABELS.get(app['study_form'], app['study_form']))}, {_e(app['course'])} կուրս",
             f"Ստացվել է՝ {_e(fmt_short(app['submitted_at']))} (Երևան)"]
    if kind == "status":
        lines.append(f"Նոր կարգավիճակ՝ {_e(STATUS_LABELS.get(app['status'], app['status']))}")
    if tg.get("include_email"):
        lines.append(f"Էլ. հասցե՝ {_e(app['email'])}")
    if tg.get("include_phone"):
        lines.append(f"Հեռախոս՝ {_e(app['phone'])}")
    if tg.get("include_gpa"):
        lines.append(f"ՄՈԳ՝ {_e(app['gpa_raw'])} / {_e(app['gpa_scale'])}")
    blocks = ["\n".join(lines)]
    mode = tg.get("mode", "summary")
    if mode in ("all_answers", "selected") and kind in ("submitted", "revision", "test"):
        keys = [f["field_key"] for f in fields if f["ftype"] not in ("file",)] if mode == "all_answers" else tg.get("selected_fields", [])
        for k in keys:
            f = by_key.get(k)
            if not f or f["ftype"] == "file":
                continue
            v = display_value(f, answers.get(k), specs, unis)
            if v == "":
                continue
            blocks.append(f"<b>{_e(f['label'])}</b>\n{_e(v)}")
    return blocks


def split_blocks(blocks, limit=LIMIT):
    """Բաժանում է ամբողջական բլոկներով․ չափազանց երկար բլոկը շարունակվում է հաջորդ մասում (առանց կրճատման)։"""
    parts, cur = [], ""
    for b in blocks:
        while len(b) > limit:
            if cur:
                parts.append(cur)
                cur = ""
            cut = b.rfind("\n", 0, limit)
            if cut < limit // 2:
                cut = b.rfind(" ", 0, limit)
            if cut < limit // 2:
                cut = limit
            # HTML entity-ի մեջտեղում չկտրելու համար
            amp = b.rfind("&", 0, cut)
            if amp != -1 and ";" not in b[amp:cut]:
                cut = amp
            parts.append(b[:cut])
            b = b[cut:].lstrip("\n")
        if len(cur) + len(b) + 2 > limit:
            parts.append(cur)
            cur = b
        else:
            cur = (cur + "\n\n" + b) if cur else b
    if cur:
        parts.append(cur)
    n = len(parts)
    return [f"[{i}/{n}]\n{p}" if n > 1 else p for i, p in enumerate(parts, 1)]


def _post(cfg, method, data):
    url = f"{cfg.TELEGRAM_API_BASE}/bot{cfg.TELEGRAM_BOT_TOKEN}/{method}"
    return requests.post(url, json=data, timeout=(5, cfg.TELEGRAM_TIMEOUT))


def send_parts(cfg, parts, admin_url, ref):
    """ref = {"sent": {"chat:idx": message_id}}․ արդեն ուղարկված մասերը չեն կրկնվում։"""
    sent = dict(ref.get("sent", {}))
    for chat in cfg.TELEGRAM_CHAT_IDS:
        for i, text in enumerate(parts):
            key = f"{chat}:{i}"
            if key in sent:
                continue
            data = {"chat_id": chat, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True,
                    "reply_markup": {"inline_keyboard": [[{"text": "Բացել հայտը", "url": admin_url}]]}}
            try:
                r = _post(cfg, "sendMessage", data)
            except requests.exceptions.ConnectTimeout:
                return TgResult("temp_error", "Telegram-ին միանալու timeout", ref={"sent": sent})
            except requests.exceptions.ReadTimeout:
                return TgResult("uncertain", f"Պատասխանի timeout ({key})․ հաղորդագրությունը կարող է արդեն առաքված լինել", ref={"sent": sent, "uncertain_part": key})
            except requests.exceptions.ConnectionError:
                return TgResult("temp_error", "Telegram-ի հետ կապ չկա", ref={"sent": sent})
            try:
                body = r.json()
            except ValueError:
                body = {}
            if r.status_code == 200 and body.get("ok"):
                sent[key] = body["result"]["message_id"]
                continue
            desc = body.get("description", f"HTTP {r.status_code}")
            if r.status_code == 429:
                ra = int(body.get("parameters", {}).get("retry_after", 30))
                return TgResult("temp_error", f"429 Too Many Requests (retry_after={ra})", retry_after=ra, ref={"sent": sent})
            if r.status_code >= 500:
                return TgResult("temp_error", f"Telegram {r.status_code}", ref={"sent": sent})
            return TgResult("failed", f"Telegram {r.status_code}: {desc[:200]}", ref={"sent": sent})
    return TgResult("done", ref={"sent": sent})


def deliver(db, cfg, ev):
    """Outbox handler։"""
    if not cfg.telegram_configured:
        return TgResult("not_configured", "TELEGRAM_BOT_TOKEN կամ TELEGRAM_CHAT_IDS սահմանված չէ")
    if not cfg.TELEGRAM_SEND_ENABLED:
        return TgResult("not_configured", "Ուղարկումն անջատված է (TELEGRAM_SEND_ENABLED=false)")
    app = db.one("SELECT * FROM applications WHERE id=?", (ev["application_id"],))
    if not app or app["anonymized_at"]:
        return TgResult("cancelled", "Տվյալները հեռացված են")
    intake = db.one("SELECT settings_json FROM intakes WHERE id=?", (app["intake_id"],))
    settings = loads(intake["settings_json"], {})
    # Կրկնության դեպքում ուղարկում ենք նույն revision-ի տեքստը, ինչ առաջին անգամ
    ref = loads(ev["external_ref_json"], {})
    parts = ref.get("parts")
    if not parts:
        parts = split_blocks(build_text_blocks(db, app, ev["kind"], settings))
    res = send_parts(cfg, parts, f"{cfg.PUBLIC_BASE_URL}/admin/applications/{app['id']}", {"sent": ref.get("sent", {})})
    res.ref["parts"] = parts
    return res


def delete_messages(db, cfg, ev):
    if not cfg.telegram_configured or not cfg.TELEGRAM_SEND_ENABLED:
        return TgResult("not_configured", "Telegram կապակցված չէ")
    ids = loads(ev["payload_json"], {}).get("event_ids", [])
    errors = []
    for eid in ids:
        row = db.one("SELECT external_ref_json FROM outbox WHERE id=?", (eid,))
        sent = loads(row["external_ref_json"], {}).get("sent", {}) if row else {}
        for key, mid in sent.items():
            chat = key.rsplit(":", 1)[0]
            try:
                r = _post(cfg, "deleteMessage", {"chat_id": chat, "message_id": mid})
                if r.status_code != 200:
                    errors.append(f"{mid}: HTTP {r.status_code}")
            except requests.RequestException as e:
                errors.append(f"{mid}: {type(e).__name__}")
        if row:
            db.x("UPDATE outbox SET external_ref_json='{}' WHERE id=?", (eid,))
    if errors:
        return TgResult("failed", "Որոշ հաղորդագրություններ հնարավոր չեղավ ջնջել (Telegram-ը թույլ է տալիս միայն 48 ժամվա ընթացքում)՝ " + "; ".join(errors)[:300])
    return TgResult("done")


def send_test(cfg):
    if not cfg.telegram_configured:
        return TgResult("not_configured", "TELEGRAM_BOT_TOKEN կամ TELEGRAM_CHAT_IDS սահմանված չէ")
    text = ("<b>ԹԵՍՏԱՅԻՆ ՀԱՂՈՐԴԱԳՐՈՒԹՅՈՒՆ</b>\nՍա ԱՊԱԳԱ հայտերի համակարգի ստուգում է։\n"
            "Հայտ՝ APAGA-TEST-000000\nԱնուն՝ Թեստ Օրինակյան (հորինված)\nԻրական տվյալներ չեն ուղարկվել։")
    return send_parts(cfg, [text], f"{cfg.PUBLIC_BASE_URL}/admin/", {})
