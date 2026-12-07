"""Ուսանողի մուտք (մեկանգամյա կոդ), քայլային հայտ, սևագրի պահպանում, կցորդներ, ուղարկում, անձնական էջ։"""
import secrets

from flask import (Blueprint, abort, current_app, flash, g, jsonify, redirect, render_template, request, send_file,
                   url_for)

from . import outbox, security
from .applications import (DEFAULT_PUBLIC_TEXT, STATUS_LABELS, SubmitError, attachment_counts, get_or_create_draft,
                           respond_info_request, save_draft, submit)
from .db import audit, dumps, loads
from .files import FileRejected, policy_for, validate_file
from .integrations import email as email_int
from .rules import (FORM_LABELS, EMAIL_RE, display_value, field_visible, intake_state, load_fields, pair_label,
                    public_intake, published_rules, sections, validate)
from .storage import StorageError
from .timeutil import now_iso
from .worker import ensure_preview

bp = Blueprint("applicant", __name__)
MAIL_UNAVAILABLE = "Էլ. նամակների ուղարկման ծառայությունը դեռ միացված չէ։ Խնդրում ենք կապվել հիմնադրամի հետ։"


def _db():
    return current_app.extensions["apaga_db"]


def _st():
    return current_app.extensions["apaga_storage"]


def _cfg():
    return current_app.extensions["apaga_cfg"]


# ---------------- մուտք ----------------

@bp.route("/login", methods=["GET", "POST"])
def login():
    if g.get("applicant"):
        return redirect(url_for("applicant.me"))
    privacy = _db().one("SELECT title FROM page_content WHERE slug='privacy'")
    mail_error = email_int.configuration_error(_cfg())
    error = MAIL_UNAVAILABLE if mail_error else None
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        if not EMAIL_RE.match(email) or len(email) > 200:
            error = "Նշիր ճիշտ էլեկտրոնային հասցե։"
        elif not request.form.get("notice_ack"):
            error = "Շարունակելու համար ծանոթացիր տվյալների մշակման մասին ծանուցմանը։"
        elif mail_error:
            current_app.logger.error("OTP email configuration: %s", mail_error)
            error = MAIL_UNAVAILABLE
        elif not security.rate_limit(f"otp-ip:{security.client_ip()}", security.otp_settings().get("max_sends_per_ip_hour", 200), 3600):
            error = "Չափազանց շատ հարցումներ այս ցանցից։ Փորձիր ավելի ուշ։"
        else:
            code, err = security.issue_otp(email)
            if err:
                error = err
            else:
                s = security.otp_settings()
                subj, body = email_int.render(_db(), "otp", code=code, minutes=s["ttl_minutes"])
                try:
                    email_int.send(_cfg(), email, subj, body)
                except email_int.EmailError as exc:
                    _db().x("DELETE FROM otp_codes WHERE email=? AND code_hash=? AND consumed=0",
                            (email, security.hmac_hash(email + ":" + code)))
                    current_app.logger.error("OTP email delivery: %s", exc)
                    error = "Նամակը հնարավոր չեղավ ուղարկել։ Փորձիր քիչ անց կամ կապվիր հիմնադրամի հետ։"
                if not error:
                    return redirect(url_for("applicant.verify", email=email, next=request.form.get("next", "")))
    return render_template("applicant/login.html", error=error, mail_unavailable=bool(mail_error),
                           privacy=privacy, next=request.values.get("next", ""))


@bp.route("/login/verify", methods=["GET", "POST"])
def verify():
    if email_int.configuration_error(_cfg()):
        return redirect(url_for("applicant.login", next=request.values.get("next", "")))
    email = request.values.get("email", "").strip().lower()
    error = None
    if request.method == "POST":
        if not security.rate_limit(f"otp-verify-ip:{security.client_ip()}", 60, 3600):
            error = "Չափազանց շատ փորձեր։ Փորձիր ավելի ուշ։"
        else:
            ok, error = security.verify_otp(email, request.form.get("code", ""))
            if ok:
                db = _db()
                ts = now_iso()
                with db.tx():
                    db.x("INSERT INTO applicants(email,created_at,verified_at,notice_ack_at) VALUES(?,?,?,?) ON CONFLICT(email) DO UPDATE SET verified_at=excluded.verified_at",
                         (email, ts, ts, ts))
                    a = db.one("SELECT * FROM applicants WHERE email=?", (email,))
                    audit(db, "applicant", a["id"], "login", "", {}, security.client_ip())
                security.destroy_session()
                g.clear_sid = False
                security.create_session("applicant", a["id"], _cfg().SESSION_HOURS_APPLICANT)
                nxt = request.form.get("next") or ""
                return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("applicant.me"))
    return render_template("applicant/verify.html", email=email, error=error, next=request.values.get("next", ""))


@bp.route("/logout", methods=["POST"])
def logout():
    security.destroy_session()
    return redirect(url_for("public.home"))


# ---------------- անձնական էջ ----------------

@bp.route("/me")
@security.applicant_required
def me():
    db = _db()
    apps = db.q("""SELECT a.*, i.name intake_name, i.year FROM applications a JOIN intakes i ON i.id=a.intake_id
                   WHERE a.applicant_id=? ORDER BY a.id DESC""", (g.applicant["id"],))
    intake, rules, state = public_intake(db)
    has_current = intake and any(a["intake_id"] == intake["id"] for a in apps)
    return render_template("applicant/me.html", apps=apps, labels=STATUS_LABELS, intake=intake, rules=rules, state=state,
                           has_current=has_current)


def _own_app(app_id):
    a = _db().one("SELECT * FROM applications WHERE id=? AND applicant_id=?", (app_id, g.applicant["id"]))
    if not a:
        abort(404)
    return a


def _att_view(att, subject):
    exp, sig = security.sign_file_url(att["id"], "preview", subject)
    d = dict(att)
    d["preview_url"] = url_for("applicant.file", att_id=att["id"], variant="preview", exp=exp, sig=sig) if att["preview_key"] else None
    return d


@bp.route("/me/applications/<int:app_id>")
@security.applicant_required
def my_application(app_id):
    db = _db()
    a = _own_app(app_id)
    if a["status"] == "draft":
        return redirect(url_for("applicant.apply"))
    fields = load_fields(db, a["form_version_id"], include_disabled=True)
    answers = loads(a["answers_json"], {})
    specs = {r["id"]: r["name"] for r in db.q("SELECT id,name FROM specialties")}
    unis = {r["id"]: r["name"] for r in db.q("SELECT id,name FROM universities")}
    rows = [(f, display_value(f, answers.get(f["field_key"]), specs, unis)) for f in fields if f["ftype"] not in ("file",) and f["field_key"] in answers]
    subj = f"a{g.applicant['id']}"
    atts = [_att_view(x, subj) for x in db.q("SELECT * FROM attachments WHERE application_id=? AND state IN ('submitted','draft') ORDER BY field_key, ordinal", (app_id,))]
    irs = db.q("SELECT * FROM info_requests WHERE application_id=? ORDER BY id DESC", (app_id,))
    by_key = {f["field_key"]: f for f in fields}
    history = db.q("SELECT to_status, public_text, created_at FROM status_history WHERE application_id=? ORDER BY id", (app_id,))
    intake = db.one("SELECT * FROM intakes WHERE id=?", (a["intake_id"],))
    rules = published_rules(db, intake)
    return render_template("applicant/application.html", a=a, rows=rows, atts=atts, irs=irs, by_key=by_key, labels=STATUS_LABELS,
                           history=history, answers=answers, submitted=request.args.get("submitted"), intake=intake,
                           next_stages=(rules or {}).get("settings", {}).get("next_stages_text", ""), loads=loads,
                           limits=(rules or {}).get("settings", {}).get("file_limits", {}), universities=db.q("SELECT * FROM universities WHERE active=1 ORDER BY sort,name"),
                           specialties=(rules or {}).get("specialties", []))


@bp.route("/me/applications/<int:app_id>/requests/<int:rid>", methods=["POST"])
@security.applicant_required
def respond(app_id, rid):
    a = _own_app(app_id)
    data = {k: v for k, v in request.form.items() if k != "csrf_token"}
    for k in request.form:
        if len(request.form.getlist(k)) > 1:
            data[k] = request.form.getlist(k)
    if "university__id" in data or "university__other" in data:
        data["university"] = {"id": data.pop("university__id", None), "other": data.pop("university__other", "")}
    try:
        respond_info_request(_db(), a["id"], g.applicant["id"], rid, data)
        flash("Լրացումը ուղարկված է։ Շնորհակալություն։", "ok")
    except SubmitError as e:
        flash(str(e) + (" " + "; ".join(e.errors.values()) if e.errors else ""), "error")
    return redirect(url_for("applicant.my_application", app_id=app_id))


# ---------------- հայտ ----------------

def _context_for_apply():
    db = _db()
    intake, rules, state = public_intake(db)
    return db, intake, rules, state


@bp.route("/apply")
@security.applicant_required
def apply():
    db, intake, rules, state = _context_for_apply()
    if not intake or state != "open":
        return render_template("applicant/closed.html", intake=intake, rules=rules, state=state)
    app, notice = get_or_create_draft(db, intake, g.applicant)
    if app["status"] != "draft":
        return redirect(url_for("applicant.my_application", app_id=app["id"]))
    fields = load_fields(db, app["form_version_id"])
    draft = loads(app["draft_json"], {})
    universities = db.q("SELECT id,name FROM universities WHERE active=1 ORDER BY sort,name")
    subj = f"a{g.applicant['id']}"
    atts = [_att_view(x, subj) for x in db.q("SELECT * FROM attachments WHERE application_id=? AND state='draft' ORDER BY field_key, ordinal", (app["id"],))]
    fv = db.one("SELECT version FROM form_versions WHERE id=?", (app["form_version_id"],))
    s = rules["settings"]
    client = {
        "fields": [{k: f[k] for k in ("field_key", "ftype", "required", "condition", "options", "label", "min_len", "max_len")} for f in fields],
        "draft": draft, "seq": app["draft_seq"],
        "attachments": [{k: x[k] for k in ("id", "field_key", "orig_name", "size", "kind", "pages", "scan_status", "preview_url", "ordinal")} for x in atts],
        "limits": s.get("file_limits", {}), "maxSpecialties": s.get("max_specialties", 1) if s.get("multi_specialty_enabled") else 1,
        "policies": {f["field_key"]: {"exts": list(policy_for(f["field_key"])["exts"]), "label": policy_for(f["field_key"])["label"]}
                     for f in fields if f["ftype"] == "file"},
    }
    return render_template("applicant/apply.html", intake=intake, rules=rules, app=app, secs=sections(fields), draft=draft,
                           universities=universities, specialties=rules["specialties"], client=client, notice=notice,
                           form_version=fv["version"], pair_label=pair_label, s=s)


def _draft_app():
    db, intake, rules, state = _context_for_apply()
    if not intake:
        abort(409, description="Ընդունելությունը բաց չէ։")
    app = db.one("SELECT * FROM applications WHERE intake_id=? AND applicant_id=?", (intake["id"], g.applicant["id"]))
    if not app:
        abort(404)
    return db, intake, rules, state, app


@bp.route("/apply/api/save", methods=["POST"])
@security.applicant_required
def api_save():
    db, intake, rules, state, app = _draft_app()
    data = request.get_json(silent=True) or {}
    if app["status"] != "draft":
        return jsonify(ok=False, error="Հայտն արդեն ուղարկված է։", submitted=True), 409
    fields = load_fields(db, app["form_version_id"])
    answers = data.get("answers") or {}
    if not isinstance(answers, dict):
        abort(400)
    try:
        saved_at, applied = save_draft(db, app, fields, answers, data.get("seq"))
    except SubmitError as e:
        return jsonify(ok=False, error=str(e)), 409
    cur = loads(db.val("SELECT draft_json FROM applications WHERE id=?", (app["id"],)), {})
    errs = validate(fields, cur, rules, attachment_counts(db, app["id"]), None, require_complete=False)
    return jsonify(ok=True, saved_at=saved_at, applied=applied, errors=errs)


@bp.route("/apply/api/upload", methods=["POST"])
@security.applicant_required
def api_upload():
    db = _db()
    app_id = request.form.get("application_id", type=int)
    field_key = request.form.get("field_key", "")
    rid = request.form.get("info_request_id", type=int)
    app = _own_app(app_id)
    intake = db.one("SELECT * FROM intakes WHERE id=?", (app["intake_id"],))
    rules = published_rules(db, intake)
    fields = {f["field_key"]: f for f in load_fields(db, app["form_version_id"], include_disabled=True)}
    f = fields.get(field_key)
    if not f or f["ftype"] != "file":
        return jsonify(ok=False, error="Անհայտ դաշտ։"), 400
    if app["status"] == "draft":
        if intake_state(intake, rules) != "open":
            return jsonify(ok=False, error="Ընդունելությունը բաց չէ։"), 409
        rid = None
    else:
        ir = db.one("SELECT * FROM info_requests WHERE id=? AND application_id=? AND status='open'", (rid, app_id)) if rid else None
        if not ir or field_key not in loads(ir["field_keys_json"], []):
            return jsonify(ok=False, error="Այս փաստաթուղթը հիմա փոփոխել հնարավոր չէ։"), 409
    if not security.rate_limit(f"upload:{g.applicant['id']}", 60, 3600):
        return jsonify(ok=False, error="Չափազանց շատ վերբեռնումներ։ Փորձիր ավելի ուշ։"), 429
    lim = (rules or {}).get("settings", {}).get("file_limits", {}) or {}
    max_files = policy_for(field_key).get("max_files", lim.get("max_files", 5))
    max_file = int(lim.get("max_file_mb", 10)) * 1024 * 1024
    max_total = int(lim.get("max_total_mb", 30)) * 1024 * 1024
    existing = db.q("SELECT * FROM attachments WHERE application_id=? AND field_key=? AND state='draft' AND info_request_id IS ?",
                    (app_id, field_key, rid))
    if len(existing) >= max_files:
        return jsonify(ok=False, error=f"Այս բաժնում կարող ես կցել առավելագույնը {max_files} ֆայլ։ Հեռացրու ավելորդը։"), 400
    up = request.files.get("file")
    if not up or not up.filename:
        return jsonify(ok=False, error="Ընտրիր ֆայլ։"), 400
    st = _st()
    key = st.new_key("quarantine")
    try:
        size, sha = st.put_stream(key, up.stream, max_bytes=max_file)
    except StorageError:
        return jsonify(ok=False, error=f"Ֆայլը մեծ է {lim.get('max_file_mb', 10)} MB-ից։"), 400
    if size == 0:
        st.delete(key)
        return jsonify(ok=False, error="Ֆայլը դատարկ է։"), 400
    if sum(x["size"] for x in existing) + size > max_total:
        st.delete(key)
        return jsonify(ok=False, error=f"Այս բաժնի ֆայլերի ընդհանուր չափը չի կարող գերազանցել {lim.get('max_total_mb', 30)} MB-ը։"), 400
    try:
        info = validate_file(st.local_path(key), up.filename, field_key, int(lim.get("max_pdf_pages", 20)))
    except FileRejected as e:
        st.delete(key)
        audit(db, "applicant", g.applicant["id"], "attachment.rejected", f"application:{app_id}", {"reason": str(e)[:200]})
        return jsonify(ok=False, error=str(e)), 400
    name = (up.filename or "file").replace("/", "_").replace("\\", "_")[-150:]
    with db.tx():
        ordinal = (db.val("SELECT MAX(ordinal) FROM attachments WHERE application_id=? AND field_key=? AND state IN ('draft','submitted')", (app_id, field_key)) or -1) + 1
        att_id = db.x("""INSERT INTO attachments(application_id,field_key,ordinal,orig_name,storage_key,size,sha256,mime,kind,pages,scan_status,state,info_request_id,created_at)
                         VALUES(?,?,?,?,?,?,?,?,?,?,'pending','draft',?,?)""",
                      (app_id, field_key, ordinal, name, key, size, sha, info["mime"], info["kind"], info["pages"], rid, now_iso())).lastrowid
        outbox.enqueue(db, "scan", "attachment", app_id, app["intake_id"], None, payload={"attachment_id": att_id}, dedupe_key=f"scan:{att_id}")
    ensure_preview(db, st, att_id)
    att = db.one("SELECT * FROM attachments WHERE id=?", (att_id,))
    v = _att_view(att, f"a{g.applicant['id']}")
    return jsonify(ok=True, attachment={k: v[k] for k in ("id", "field_key", "orig_name", "size", "kind", "pages", "scan_status", "preview_url", "ordinal")})


@bp.route("/apply/api/attachments/<int:att_id>/delete", methods=["POST"])
@security.applicant_required
def api_delete_att(att_id):
    db = _db()
    att = db.one("SELECT t.* FROM attachments t JOIN applications a ON a.id=t.application_id WHERE t.id=? AND a.applicant_id=?",
                 (att_id, g.applicant["id"]))
    if not att:
        abort(404)
    if att["state"] != "draft":
        return jsonify(ok=False, error="Ուղարկված փաստաթուղթը հեռացնել հնարավոր չէ։"), 409
    _st().delete(att["storage_key"])
    if att["preview_key"]:
        _st().delete(att["preview_key"])
    db.x("UPDATE attachments SET state='deleted', storage_key='', preview_key=NULL WHERE id=?", (att_id,))
    db.x("UPDATE outbox SET status='cancelled', updated_at=? WHERE dedupe_key=? AND status IN ('queued','temp_error')", (now_iso(), f"scan:{att_id}"))
    return jsonify(ok=True)


@bp.route("/apply/api/attachments/reorder", methods=["POST"])
@security.applicant_required
def api_reorder():
    db = _db()
    ids = (request.get_json(silent=True) or {}).get("ids", [])
    with db.tx():
        for i, aid in enumerate(ids):
            db.x("""UPDATE attachments SET ordinal=? WHERE id=? AND state='draft' AND application_id IN
                    (SELECT id FROM applications WHERE applicant_id=?)""", (i, int(aid), g.applicant["id"]))
    return jsonify(ok=True)


@bp.route("/apply/review")
@security.applicant_required
def review():
    db, intake, rules, state, app = _draft_app()
    if app["status"] != "draft":
        return redirect(url_for("applicant.my_application", app_id=app["id"]))
    fields = load_fields(db, app["form_version_id"])
    draft = loads(app["draft_json"], {})
    counts = attachment_counts(db, app["id"])
    uni_ids = {r[0] for r in db.q("SELECT id FROM universities WHERE active=1")}
    errors = validate(fields, draft, rules, counts, uni_ids)
    specs = {r["id"]: r["name"] for r in db.q("SELECT id,name FROM specialties")}
    unis = {r["id"]: r["name"] for r in db.q("SELECT id,name FROM universities")}
    subj = f"a{g.applicant['id']}"
    atts = [_att_view(x, subj) for x in db.q("SELECT * FROM attachments WHERE application_id=? AND state='draft' ORDER BY field_key, ordinal", (app["id"],))]
    secs = []
    for sec in sections(fields):
        rows = []
        for f in sec["fields"]:
            if not field_visible(f, draft):
                continue
            rows.append((f, display_value(f, draft.get(f["field_key"]), specs, unis), errors.get(f["field_key"]),
                         [x for x in atts if x["field_key"] == f["field_key"]]))
        secs.append((sec["name"], rows))
    return render_template("applicant/review.html", secs=secs, errors=errors, app=app, intake=intake, rules=rules,
                           submit_key=secrets.token_urlsafe(24), sec_index={s["name"]: i for i, s in enumerate(sections(fields))})


@bp.route("/apply/submit", methods=["POST"])
@security.applicant_required
def do_submit():
    db = _db()
    app_id = request.form.get("application_id", type=int)
    key = request.form.get("submit_key", "")[:64]
    wants_json = request.accept_mimetypes.best == "application/json"
    if not key:
        abort(400)
    if not request.form.get("final_confirm"):
        if wants_json:
            return jsonify(ok=False, error="Հաստատիր, որ ստուգել ես հայտը։"), 400
        flash("Հաստատիր, որ ստուգել ես հայտը։", "error")
        return redirect(url_for("applicant.review"))
    try:
        app, created = submit(db, app_id, g.applicant["id"], key)
    except SubmitError as e:
        if wants_json:
            return jsonify(ok=False, error=str(e), errors=e.errors), 400
        flash(str(e), "error")
        return redirect(url_for("applicant.review"))
    if wants_json:
        return jsonify(ok=True, number=app["number"], created=created, url=url_for("applicant.my_application", app_id=app["id"], submitted=1))
    return redirect(url_for("applicant.my_application", app_id=app["id"], submitted=1))


@bp.route("/apply/api/submit-status")
@security.applicant_required
def submit_status():
    """Պատասխան չստանալու դեպքում՝ նախկին գործողության վիճակի հարցում։"""
    key = request.args.get("key", "")
    app_id = request.args.get("application_id", type=int)
    db = _db()
    a = db.one("SELECT * FROM applications WHERE id=? AND applicant_id=?", (app_id, g.applicant["id"]))
    if not a:
        return jsonify(ok=False, state="unknown")
    if a["status"] != "draft":
        return jsonify(ok=True, state="submitted", number=a["number"], same_key=(a["submit_key"] == key),
                       url=url_for("applicant.my_application", app_id=a["id"], submitted=1))
    return jsonify(ok=True, state="draft")


# ---------------- ֆայլերի տրամադրում ----------------

@bp.route("/files/<int:att_id>/<variant>")
def file(att_id, variant):
    """Յուրաքանչյուր հարցման ժամանակ ստուգվում է մուտքը և սեփականությունը/իրավունքը, ապա՝ կարճաժամկետ ստորագրությունը։"""
    if variant not in ("preview", "original"):
        abort(404)
    db = _db()
    att = db.one("SELECT t.*, a.applicant_id, a.intake_id FROM attachments t JOIN applications a ON a.id=t.application_id WHERE t.id=?", (att_id,))
    if not att or att["state"] == "deleted":
        abort(404)
    if g.get("applicant") and att["applicant_id"] == g.applicant["id"]:
        subject = f"a{g.applicant['id']}"
    elif g.get("staff") and security.staff_can_see_intake(att["intake_id"]):
        subject = f"s{g.staff['id']}"
        if att["scan_status"] not in ("clean",) and not (att["scan_status"] == "dev_unscanned" and _cfg().APP_ENV != "production"):
            abort(403, description="Կցորդի ստուգումը ավարտված չէ կամ ֆայլը վտանգավոր է․ այն հասանելի չէ։")
    else:
        abort(404)
    if not security.check_file_sig(att_id, variant, subject, request.args.get("exp"), request.args.get("sig")):
        abort(403, description="Հղման ժամկետը լրացել է։ Թարմացրու էջը։")
    st = _st()
    if variant == "preview":
        if not att["preview_key"]:
            abort(404)
        return send_file(st.local_path(att["preview_key"]), mimetype="image/png", max_age=0)
    if att["scan_status"] in ("pending", "infected", "error") and subject.startswith("a"):
        abort(403, description="Բնօրինակը հասանելի կլինի ստուգումից հետո։")
    if g.get("staff"):
        audit(db, "staff", g.staff["id"], "attachment.download", f"attachment:{att_id}", {}, security.client_ip())
    return send_file(st.local_path(att["storage_key"]), mimetype=att["mime"], as_attachment=True, download_name=att["orig_name"], max_age=0)
