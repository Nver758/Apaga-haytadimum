"""Հայերեն կառավարման վահանակ։ Բոլոր իրավունքները ստուգվում են սերվերում։"""
import csv
import io
import json
import re
from datetime import timedelta

from flask import (Blueprint, Response, abort, current_app, flash, g, redirect, render_template, request, send_file,
                   url_for)

from . import outbox, security
from .applications import (DEFAULT_PUBLIC_TEXT, STATUS_LABELS, SubmitError, allowed_transitions, anonymize, change_status,
                           create_info_request, staff_correct)
from .db import audit, dumps, loads
from .integrations import email as email_int
from .integrations import excel as excel_int
from .integrations import telegram as tg_int
from .rules import (FORM_LABELS, STATE_LABELS, display_value, intake_state, load_fields, pair_label, parse_decimal,
                    published_rules, sections)
from .seed import DEFAULT_INTAKE_SETTINGS
from .timeutil import iso, local_input_to_utc, now_iso, parse, utcnow

bp = Blueprint("admin", __name__)
FTYPES = {"text": "Տեքստ", "textarea": "Երկար տեքստ", "email": "Էլ. հասցե", "phone": "Հեռախոս", "url": "Հղում",
          "decimal": "Թիվ (տասնորդական)", "number": "Թիվ", "date": "Ամսաթիվ", "select": "Մեկ ընտրություն",
          "multiselect": "Մի քանի ընտրություն", "file": "Ֆայլ", "consent": "Հաստատման վանդակ",
          "university": "Բուհ (ցանկից)", "specialty": "Ծրագրի ուղղություն (ակտիվ ցանկից)"}
COND_OPS = {"eq": "հավասար է", "neq": "հավասար չէ", "in": "ցանկից է (ստորակետով)", "filled": "լրացված է"}
SPEC_STATUS = {"draft": "Չհրապարակված", "published": "Հրապարակված", "disabled": "Ժամանակավորապես անջատված", "archived": "Արխիվ"}
INCOMPLETE_POLICIES = {"": "— որոշված չէ —", "accept_available": "Ընդունվում է մինչև դիմելու պահը հասանելի տեղեկանքը",
                       "allow_later": "Հնարավոր է հետագա լրացում", "require_full": "Պարտադիր է ամբողջական ժամանակահատվածը"}


def _db():
    return current_app.extensions["apaga_db"]


def _st():
    return current_app.extensions["apaga_storage"]


def _cfg():
    return current_app.extensions["apaga_cfg"]


def _audit(action, target="", details=None):
    audit(_db(), "staff", g.staff["id"], action, target, details, security.client_ip())


@bp.app_context_processor
def _ctx():
    return {"STATUS_LABELS": STATUS_LABELS, "STATE_LABELS": STATE_LABELS, "FORM_LABELS": FORM_LABELS,
            "OUTBOX_LABELS": outbox.STATUS_LABELS, "CHANNEL_LABELS": outbox.CHANNEL_LABELS}


# ---------------- մուտք ----------------

@bp.route("/login", methods=["GET", "POST"])
def login():
    db = _db()
    error = None
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        pw = request.form.get("password", "")
        ip = security.client_ip()
        if not security.rate_limit(f"staff-login-ip:{ip}", 30, 900):
            error = "Չափազանց շատ փորձեր։ Փորձիր 15 րոպեից։"
        else:
            s = db.one("SELECT * FROM staff WHERE email=?", (email,))
            if s and s["locked_until"] and parse(s["locked_until"]) > utcnow():
                error = "Հաշիվը ժամանակավորապես արգելափակված է սխալ փորձերի պատճառով։"
            elif not s or not s["active"] or not security.verify_password(s["password_hash"], pw):
                if s:
                    fa = s["failed_attempts"] + 1
                    db.x("UPDATE staff SET failed_attempts=?, locked_until=? WHERE id=?",
                         (fa, iso(utcnow() + timedelta(minutes=15)) if fa >= 5 else None, s["id"]))
                audit(db, "staff", s["id"] if s else None, "login.failed", "", {"email_hash": security.hmac_hash(email)[:12]}, ip)
                error = "Էլ. հասցեն կամ գաղտնաբառը սխալ է։"
            else:
                db.x("UPDATE staff SET failed_attempts=0, locked_until=NULL WHERE id=?", (s["id"],))
                security.destroy_session()
                g.clear_sid = False
                if s["totp_enabled"]:
                    security.create_session("staff_pending2fa", s["id"], 1)
                    return redirect(url_for("admin.login_2fa", next=request.form.get("next", "")))
                security.create_session("staff", s["id"], _cfg().SESSION_HOURS_STAFF)
                audit(db, "staff", s["id"], "login", "", {}, ip)
                nxt = request.form.get("next", "")
                return redirect(nxt if nxt.startswith("/admin") else url_for("admin.index"))
    return render_template("admin/login.html", error=error, next=request.values.get("next", ""))


@bp.route("/login/2fa", methods=["GET", "POST"])
def login_2fa():
    sess = g.get("session")
    if not sess or sess["kind"] != "staff_pending2fa":
        return redirect(url_for("admin.login"))
    error = None
    if request.method == "POST":
        s = _db().one("SELECT * FROM staff WHERE id=?", (sess["subject_id"],))
        if not security.rate_limit(f"2fa:{s['id']}", 10, 900):
            error = "Չափազանց շատ փորձեր։"
        elif security.verify_totp(s["totp_secret"], request.form.get("code")):
            security.destroy_session()
            g.clear_sid = False
            security.create_session("staff", s["id"], _cfg().SESSION_HOURS_STAFF)
            audit(_db(), "staff", s["id"], "login", "", {"2fa": True}, security.client_ip())
            return redirect(url_for("admin.index"))
        else:
            error = "Կոդը սխալ է։"
    return render_template("admin/login_2fa.html", error=error)


@bp.route("/logout", methods=["POST"])
def logout():
    security.destroy_session()
    return redirect(url_for("admin.login"))


@bp.route("/profile", methods=["GET", "POST"])
@security.staff_required()
def profile():
    db = _db()
    s = g.staff
    secret = None
    if request.method == "POST":
        act = request.form.get("action")
        if act == "password":
            if not security.verify_password(s["password_hash"], request.form.get("current", "")):
                flash("Ընթացիկ գաղտնաբառը սխալ է։", "error")
            elif len(request.form.get("new", "")) < 12:
                flash("Նոր գաղտնաբառը պետք է լինի առնվազն 12 նիշ։", "error")
            else:
                db.x("UPDATE staff SET password_hash=? WHERE id=?", (security.hash_password(request.form["new"]), s["id"]))
                _audit("staff.password")
                flash("Գաղտնաբառը փոխված է։", "ok")
        elif act == "2fa_start":
            secret = security.new_totp_secret()
            db.x("UPDATE staff SET totp_secret=?, totp_enabled=0 WHERE id=?", (secret, s["id"]))
        elif act == "2fa_confirm":
            s2 = db.one("SELECT * FROM staff WHERE id=?", (s["id"],))
            if s2["totp_secret"] and security.verify_totp(s2["totp_secret"], request.form.get("code")):
                db.x("UPDATE staff SET totp_enabled=1 WHERE id=?", (s["id"],))
                _audit("staff.2fa_enabled")
                flash("Երկփուլ հաստատումը միացված է։", "ok")
            else:
                secret = s2["totp_secret"]
                flash("Կոդը սխալ է։", "error")
        return render_template("admin/profile.html", secret=secret, email=s["email"]) if secret else redirect(url_for("admin.profile"))
    return render_template("admin/profile.html", secret=None, email=s["email"])


# ---------------- գլխավոր ----------------

def _scope_sql(alias="a"):
    s = g.staff
    scope = loads(s["intake_scope_json"], None) if s["intake_scope_json"] else None
    if scope is None:
        return "1=1", []
    if not scope:
        return "0=1", []
    return f"{alias}.intake_id IN ({','.join('?' * len(scope))})", list(scope)


@bp.route("/")
@security.staff_required()
def index():
    db = _db()
    where, params = _scope_sql()
    counts = db.q(f"SELECT status, COUNT(*) n FROM applications a WHERE {where} GROUP BY status", params)
    intakes = []
    for i in db.q("SELECT * FROM intakes WHERE status<>'archived' ORDER BY year DESC, id DESC"):
        r = published_rules(db, i)
        intakes.append((i, intake_state(i, r), r))
    rows, last_ok = outbox.queue_health(db)
    problems = db.val("SELECT COUNT(*) FROM outbox WHERE status IN ('failed','uncertain','temp_error','not_configured')")
    return render_template("admin/index.html", counts=counts, intakes=intakes, qrows=rows, last_ok=last_ok, problems=problems)


# ---------------- ընդունելություններ ----------------

def _intake(iid):
    i = _db().one("SELECT * FROM intakes WHERE id=?", (iid,))
    if not i:
        abort(404)
    return i


def _snapshot_specialties(db, iid):
    return [dict(id=r["id"], name=r["name"], description=r["description"], synonyms=r["synonyms"], quota=r["quota"])
            for r in db.q("""SELECT s.*, x.quota FROM intake_specialties x JOIN specialties s ON s.id=x.specialty_id
                             WHERE x.intake_id=? AND x.active=1 AND s.status='published' ORDER BY x.sort, s.sort, s.name""", (iid,))]


def readiness(db, intake):
    s = loads(intake["settings_json"], {})
    ack = s.get("readiness_ack", {})
    cfg = _cfg()
    fv_pub = db.one("SELECT 1 FROM form_versions WHERE intake_id=? AND status='published'", (intake["id"],))
    ret = db.get_setting("retention", {})
    items = [
        ("window", "Բացման և փակման ճշգրիտ ժամանակները", bool(intake["opens_at"] and intake["closes_at"] and intake["opens_at"] < intake["closes_at"]), False),
        ("specialties", "Նոր ընդունելության ակտիվ մասնագիտությունները", bool(_snapshot_specialties(db, intake["id"])), False),
        ("pairs", "Կուրսերի ու ուսուցման ձևերի թույլատրելի համակցությունները", bool(s.get("allowed_pairs")), False),
        ("universities", "Բուհերի/կրթական ծրագրերի պահանջները (հավատարմագրում)", bool(s.get("accreditation_rule")), True),
        ("gpa_period", "ՄՈԳ-ի պահանջվող ժամանակահատվածը", bool(s.get("gpa_period_text")), False),
        ("incomplete", "Չավարտված կուրսի տեղեկանքի ընդունման կարգը", bool(s.get("incomplete_year_policy")), False),
        ("threshold", "ՄՈԳ-ի շեմի առկայությունը կամ բացակայությունը", bool(s.get("gpa_threshold_enabled") and s.get("gpa_threshold_value") is not None and s.get("gpa_threshold_scale") and s.get("gpa_method")), True),
        ("schedule", "Մասնակցության իրական գրաֆիկը", bool(s.get("schedule_text")), False),
        ("funding", "Ֆինանսավորման պայմանները և աջակցության հաշվարկի հիմքը", bool(s.get("funding_terms_text") and s.get("program", {}).get("tuition_support_basis")), False),
        ("stages", "Ընտրության հաջորդ փուլերը", bool(s.get("next_stages_text")), False),
        ("form", "Պարտադիր հարցերի ու փաստաթղթերի վերջնական կազմը (հրապարակված հարցաշար)", bool(fv_pub), False),
        ("storage", "Պահոց և վնասաբեր ֆայլերի ստուգում (clamd)", cfg.SCANNER == "clamd", True),
        ("email", "Էլ. նամակների իրական կապակցում", cfg.EMAIL_BACKEND != "file" and not email_int.configuration_error(cfg), True),
        ("telegram", "Telegram-ի կապակցում և լիազորված ստացողներ", cfg.telegram_configured and cfg.TELEGRAM_SEND_ENABLED, True),
        ("retention", "Տվյալների պահպանման ժամկետներն ու քաղաքականությունը", bool(ret.get("decided")), False),
    ]
    out = []
    for key, label, ok, ackable in items:
        out.append({"key": key, "label": label, "ok": ok, "acked": bool(ack.get(key)), "ackable": True if not ok else ackable,
                    "done": ok or bool(ack.get(key))})
    return out


def _parse_settings(form, s):
    s = dict(s)
    pairs = []
    for raw in form.getlist("pair"):
        m = re.fullmatch(r"(full_time|part_time):(\d)", raw)
        if m:
            pairs.append({"form": m.group(1), "course": int(m.group(2))})
    s["allowed_pairs"] = pairs

    def num(name, cast=float):
        v = form.get(name, "").strip().replace(",", ".")
        if v == "":
            return None
        try:
            return cast(v)
        except ValueError:
            raise SubmitError(f"«{name}» դաշտում թիվ է պահանջվում։")
    for k in ("accreditation_rule", "university_rule_text", "gpa_method", "gpa_period_text", "documents_text", "obligations_text",
              "next_stages_text", "schedule_text", "funding_terms_text"):
        s[k] = form.get(k, "").strip()
    s["incomplete_year_policy"] = form.get("incomplete_year_policy", "") if form.get("incomplete_year_policy", "") in INCOMPLETE_POLICIES else ""
    s["gpa_threshold_enabled"] = bool(form.get("gpa_threshold_enabled"))
    s["gpa_threshold_value"] = num("gpa_threshold_value")
    s["gpa_threshold_scale"] = form.get("gpa_threshold_scale") or None
    if s["gpa_threshold_enabled"] and (s["gpa_threshold_value"] is None or not s["gpa_threshold_scale"] or not s["gpa_method"]):
        raise SubmitError("Շեմը միացնելու համար նշիր թիվը, սանդղակը և հաստատված մեթոդը։")
    s["multi_specialty_enabled"] = bool(form.get("multi_specialty_enabled"))
    s["max_specialties"] = int(num("max_specialties", int) or 1)
    s["quota_enabled"] = bool(form.get("quota_enabled"))
    s["cv_required"] = bool(form.get("cv_required"))
    s["enable_test_status"] = bool(form.get("enable_test_status"))
    s["enable_interview_status"] = bool(form.get("enable_interview_status"))
    s["email_confirmation_enabled"] = bool(form.get("email_confirmation_enabled"))
    fl = {}
    for k, lo, hi in (("max_files", 1, 20), ("max_file_mb", 1, 20), ("max_total_mb", 1, 100), ("max_pdf_pages", 1, 100)):
        v = int(num(f"fl_{k}", int) or DEFAULT_INTAKE_SETTINGS["file_limits"][k])
        if not lo <= v <= hi:
            raise SubmitError(f"Ֆայլերի սահման «{k}»-ը պետք է լինի {lo}–{hi} միջակայքում (ենթակառուցվածքի սահման)։")
        fl[k] = v
    if fl["max_file_mb"] > _cfg().MAX_REQUEST_MB - 1:
        raise SubmitError(f"Մեկ ֆայլի սահմանը չի կարող գերազանցել սերվերի հարցման սահմանը ({_cfg().MAX_REQUEST_MB - 1} MB)։")
    s["file_limits"] = fl
    p = dict(s.get("program", {}))
    p["tuition_support_max_pct"] = num("p_tuition_support_max_pct")
    p["tuition_support_basis"] = form.get("p_tuition_support_basis", "").strip()
    p["course_hours"] = num("p_course_hours")
    p["course_duration"] = form.get("p_course_duration", "").strip()
    p["internship_months"] = num("p_internship_months")
    p["internship_hours_per_week"] = num("p_internship_hours_per_week")
    s["program"] = p
    tg = dict(s.get("telegram", {}))
    tg["mode"] = form.get("tg_mode") if form.get("tg_mode") in ("summary", "all_answers", "selected") else "summary"
    for k in ("include_email", "include_phone", "include_gpa", "notify_on_revision", "notify_on_status"):
        tg[k] = bool(form.get(f"tg_{k}"))
    tg["selected_fields"] = [x.strip() for x in form.get("tg_selected_fields", "").split(",") if x.strip()]
    s["telegram"] = tg
    return s


@bp.route("/intakes")
@security.staff_required("manager")
def intakes():
    db = _db()
    rows = [(i, intake_state(i, published_rules(db, i)), db.val("SELECT COUNT(*) FROM applications WHERE intake_id=? AND status<>'draft'", (i["id"],)))
            for i in db.q("SELECT * FROM intakes ORDER BY year DESC, id DESC")]
    return render_template("admin/intakes.html", rows=rows)


@bp.route("/intakes/new", methods=["POST"])
@security.staff_required("manager")
def intake_new():
    db = _db()
    ts = now_iso()
    year = request.form.get("year", type=int) or utcnow().year + 1
    with db.tx():
        iid = db.x("INSERT INTO intakes(name,year,academic_year,status,settings_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                   (request.form.get("name") or f"{year} ընդունելություն", year, "", "draft", dumps(DEFAULT_INTAKE_SETTINGS), ts, ts)).lastrowid
        from .seed import insert_default_fields
        fv = db.x("INSERT INTO form_versions(intake_id,version,status,note,created_at) VALUES(?,?,?,?,?)", (iid, 1, "draft", "Սկզբնական", ts)).lastrowid
        insert_default_fields(db, fv)
        _audit("intake.create", f"intake:{iid}")
    return redirect(url_for("admin.intake_edit", iid=iid))


@bp.route("/intakes/<int:iid>/duplicate", methods=["POST"])
@security.staff_required("manager")
def intake_duplicate(iid):
    """Կրկնօրինակում հաջորդ տարվա համար․ ժամկետները և ակտիվությունը չեն տեղափոխվում։"""
    db = _db()
    src = _intake(iid)
    ts = now_iso()
    with db.tx():
        s = loads(src["settings_json"], {})
        s["readiness_ack"] = {}
        nid = db.x("INSERT INTO intakes(name,year,academic_year,status,settings_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                   (f"{src['year'] + 1} ընդունելություն (պատճեն)", src["year"] + 1, "", "draft", dumps(s), ts, ts)).lastrowid
        for r in db.q("SELECT * FROM intake_specialties WHERE intake_id=?", (iid,)):
            db.x("INSERT INTO intake_specialties(intake_id,specialty_id,active,quota,sort) VALUES(?,?,0,?,?)", (nid, r["specialty_id"], r["quota"], r["sort"]))
        src_fv = src["current_form_version_id"] or db.val("SELECT id FROM form_versions WHERE intake_id=? ORDER BY version DESC LIMIT 1", (iid,))
        fv = db.x("INSERT INTO form_versions(intake_id,version,status,note,created_at) VALUES(?,?,?,?,?)", (nid, 1, "draft", f"Պատճենված ընդունելություն #{iid}-ից", ts)).lastrowid
        _copy_fields(db, src_fv, fv)
        _audit("intake.duplicate", f"intake:{nid}", {"from": iid})
    flash("Ստեղծվել է պատճեն «Նախագիծ» վիճակում։ Ժամկետները և մասնագիտությունների ակտիվությունը պետք է նոր սահմանել։", "ok")
    return redirect(url_for("admin.intake_edit", iid=nid))


def _copy_fields(db, src_fv, dst_fv):
    cols = "field_key,section,sort,label,question,why,instruction,example,ftype,required,enabled,min_len,max_len,min_val,max_val,options_json,condition_json,error_text,consent_type"
    db.x(f"INSERT INTO fields(form_version_id,{cols}) SELECT ?,{cols} FROM fields WHERE form_version_id=?", (dst_fv, src_fv))


def _rules_diff(db, intake):
    cur = published_rules(db, intake)
    new_s = loads(intake["settings_json"], {})
    new_s.pop("readiness_ack", None)
    new_specs = _snapshot_specialties(db, intake["id"])
    if not cur:
        return {"first": True, "changed": [], "added": [s["name"] for s in new_specs], "removed": [], "window": True}
    old_s = dict(cur["settings"])
    old_s.pop("readiness_ack", None)
    changed = sorted(k for k in set(old_s) | set(new_s) if old_s.get(k) != new_s.get(k))
    oi, ni = {s["id"]: s["name"] for s in cur["specialties"]}, {s["id"]: s["name"] for s in new_specs}
    win = (cur["opens_at"], cur["closes_at"]) != (intake["opens_at"], intake["closes_at"])
    return {"first": False, "changed": changed, "added": [ni[i] for i in ni if i not in oi], "removed": [oi[i] for i in oi if i not in ni],
            "window": win, "renamed": [f"{oi[i]} → {ni[i]}" for i in ni if i in oi and oi[i] != ni[i]]}


@bp.route("/intakes/<int:iid>", methods=["GET", "POST"])
@security.staff_required("manager")
def intake_edit(iid):
    db = _db()
    intake = _intake(iid)
    if request.method == "POST":
        try:
            s = _parse_settings(request.form, loads(intake["settings_json"], {}))
            opens = local_input_to_utc(request.form.get("opens_at"))
            closes = local_input_to_utc(request.form.get("closes_at"))
            if opens and closes and opens >= closes:
                raise SubmitError("Փակման ժամանակը պետք է լինի բացման ժամանակից հետո։")
            with db.tx():
                db.x("UPDATE intakes SET name=?, year=?, academic_year=?, opens_at=?, closes_at=?, settings_json=?, updated_at=? WHERE id=?",
                     (request.form.get("name", intake["name"]).strip(), request.form.get("year", type=int) or intake["year"],
                      request.form.get("academic_year", "").strip(), opens, closes, dumps(s), now_iso(), iid))
                for r in db.q("SELECT specialty_id FROM intake_specialties WHERE intake_id=?", (iid,)):
                    sid = r["specialty_id"]
                    q = request.form.get(f"quota_{sid}", "").strip()
                    db.x("UPDATE intake_specialties SET active=?, quota=? WHERE intake_id=? AND specialty_id=?",
                         (1 if request.form.get(f"spec_{sid}") else 0, int(q) if q.isdigit() else None, iid, sid))
                _audit("intake.update", f"intake:{iid}")
            flash("Պահպանված է (դեռ չհրապարակված)։ Հանրային էջը և հայտը կփոխվեն «Հրապարակել կանոնները» գործողությունից հետո։", "ok")
        except SubmitError as e:
            flash(str(e), "error")
        return redirect(url_for("admin.intake_edit", iid=iid))
    # նոր ստեղծված մասնագիտությունները ավտոմատ ավելացվում են կապերի ցանկում (ոչ ակտիվ)
    for sid, in db.q("SELECT id FROM specialties WHERE status<>'archived' AND id NOT IN (SELECT specialty_id FROM intake_specialties WHERE intake_id=?)", (iid,)):
        db.x("INSERT OR IGNORE INTO intake_specialties(intake_id,specialty_id,active,sort) VALUES(?,?,0,?)", (iid, sid, 1000 + sid))
    specs = db.q("""SELECT s.*, x.active, x.quota FROM intake_specialties x JOIN specialties s ON s.id=x.specialty_id
                    WHERE x.intake_id=? ORDER BY x.active DESC, s.sort, s.name""", (iid,))
    rules = published_rules(db, intake)
    return render_template("admin/intake_edit.html", intake=intake, s=loads(intake["settings_json"], {}), specs=specs, rules=rules,
                           state=intake_state(intake, rules), ready=readiness(db, intake), diff=_rules_diff(db, intake),
                           policies=INCOMPLETE_POLICIES, SPEC_STATUS=SPEC_STATUS, pair_label=pair_label,
                           forms=db.q("SELECT * FROM form_versions WHERE intake_id=? ORDER BY version DESC", (iid,)),
                           impact=db.val("SELECT COUNT(*) FROM applications WHERE intake_id=? AND status='draft'", (iid,)),
                           submitted=db.val("SELECT COUNT(*) FROM applications WHERE intake_id=? AND status<>'draft'", (iid,)))


@bp.route("/intakes/<int:iid>/ack", methods=["POST"])
@security.staff_required("manager")
def intake_ack(iid):
    db = _db()
    intake = _intake(iid)
    s = loads(intake["settings_json"], {})
    ack = s.get("readiness_ack", {})
    key = request.form.get("key")
    ack[key] = bool(request.form.get("value"))
    s["readiness_ack"] = ack
    db.x("UPDATE intakes SET settings_json=? WHERE id=?", (dumps(s), iid))
    _audit("intake.readiness_ack", f"intake:{iid}", {"key": key, "value": ack[key]})
    return redirect(url_for("admin.intake_edit", iid=iid) + "#ready")


@bp.route("/intakes/<int:iid>/publish", methods=["POST"])
@security.staff_required("manager")
def intake_publish(iid):
    """Հրապարակում․ ստեղծվում է կանոնների նոր տարբերակ, որը կարդում են հանրային էջը, հայտը և սերվերային ստուգումները։"""
    db = _db()
    intake = _intake(iid)
    if intake["status"] == "archived":
        abort(400)
    ready = readiness(db, intake)
    missing = [r["label"] for r in ready if not r["done"]]
    if missing:
        flash("Չի կարելի հրապարակել․ լրացրու կամ բացահայտ որոշիր՝ " + "; ".join(missing), "error")
        return redirect(url_for("admin.intake_edit", iid=iid) + "#ready")
    if not intake["current_form_version_id"]:
        flash("Նախ հրապարակիր հարցաշարը։", "error")
        return redirect(url_for("admin.intake_edit", iid=iid))
    with db.tx():
        v = (db.val("SELECT MAX(version) FROM rule_versions WHERE intake_id=?", (iid,)) or 0) + 1
        s = loads(intake["settings_json"], {})
        rv = db.x("INSERT INTO rule_versions(intake_id,version,settings_json,specialties_json,window_json,published_at,published_by) VALUES(?,?,?,?,?,?,?)",
                  (iid, v, dumps(s), dumps(_snapshot_specialties(db, iid)), dumps({"opens_at": intake["opens_at"], "closes_at": intake["closes_at"]}),
                   now_iso(), g.staff["id"])).lastrowid
        status = intake["status"] if intake["status"] in ("scheduled", "open") else "scheduled"
        db.x("UPDATE intakes SET current_rule_version_id=?, status=?, updated_at=? WHERE id=?", (rv, status, now_iso(), iid))
        _audit("intake.publish", f"intake:{iid}", {"rule_version": v, "diff": _rules_diff(db, intake)})
    flash(f"Կանոնների տարբերակ {v}-ը հրապարակված է։", "ok")
    return redirect(url_for("admin.intake_edit", iid=iid))


@bp.route("/intakes/<int:iid>/status", methods=["POST"])
@security.staff_required("manager")
def intake_status(iid):
    db = _db()
    intake = _intake(iid)
    to = request.form.get("to")
    allowed = {"closed": ("scheduled", "open"), "archived": ("closed", "draft"), "draft": ("scheduled",), "scheduled": ("closed",)}
    if to not in allowed or intake["status"] not in allowed[to]:
        flash("Այս փոփոխությունը թույլատրված չէ։", "error")
    elif to == "scheduled" and not intake["current_rule_version_id"]:
        flash("Նախ հրապարակիր կանոնները։", "error")
    else:
        db.x("UPDATE intakes SET status=?, updated_at=? WHERE id=?", (to, now_iso(), iid))
        _audit("intake.status", f"intake:{iid}", {"to": to})
        flash(f"Վիճակը՝ {STATE_LABELS[to]}։", "ok")
    return redirect(url_for("admin.intake_edit", iid=iid))


# ---------------- մասնագիտություններ ----------------

@bp.route("/specialties", methods=["GET", "POST"])
@security.staff_required("manager")
def specialties():
    db = _db()
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        if not name:
            flash("Նշիր անվանումը։", "error")
        else:
            ts = now_iso()
            with db.tx():
                sid = db.x("INSERT INTO specialties(name,description,synonyms,status,sort,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                           (name, request.form.get("description", "").strip(), request.form.get("synonyms", "").strip(),
                            "published" if request.form.get("publish") else "draft",
                            (db.val("SELECT MAX(sort) FROM specialties") or 0) + 1, ts, ts)).lastrowid
                iid = request.form.get("intake_id", type=int)
                if iid:
                    db.x("INSERT INTO intake_specialties(intake_id,specialty_id,active,sort) VALUES(?,?,1,?) ON CONFLICT DO UPDATE SET active=1",
                         (iid, sid, sid))
                _audit("specialty.create", f"specialty:{sid}", {"name": name, "intake": iid})
            flash("Ուղղությունն ավելացված է։" + (" Այն կհայտնվի հանրային էջում և հայտում ընդունելության կանոնները հրապարակելուց հետո։" if iid else ""), "ok")
            if iid:
                return redirect(url_for("admin.intake_edit", iid=iid) + "#publish")
        return redirect(url_for("admin.specialties"))
    q = request.args.get("q", "").strip()
    st = request.args.get("status", "")
    sql, params = "SELECT * FROM specialties WHERE 1=1", []
    if q:
        sql += " AND (name LIKE ? OR synonyms LIKE ?)"
        params += [f"%{q}%", f"%{q}%"]
    if st:
        sql += " AND status=?"
        params.append(st)
    rows = db.q(sql + " ORDER BY sort, name", params)
    used = {r[0]: r[1] for r in db.q("SELECT specialty_id, COUNT(*) FROM applications WHERE specialty_id IS NOT NULL GROUP BY specialty_id")}
    intakes = db.q("SELECT * FROM intakes WHERE status NOT IN ('archived') ORDER BY year DESC")
    return render_template("admin/specialties.html", rows=rows, q=q, st=st, used=used, SPEC_STATUS=SPEC_STATUS, intakes=intakes)


@bp.route("/specialties/<int:sid>", methods=["GET", "POST"])
@security.staff_required("manager")
def specialty_edit(sid):
    db = _db()
    sp = db.one("SELECT * FROM specialties WHERE id=?", (sid,))
    if not sp:
        abort(404)
    if request.method == "POST":
        act = request.form.get("action", "save")
        if act == "save":
            db.x("UPDATE specialties SET name=?, description=?, synonyms=?, sort=?, updated_at=? WHERE id=?",
                 (request.form.get("name", sp["name"]).strip() or sp["name"], request.form.get("description", "").strip(),
                  request.form.get("synonyms", "").strip(), request.form.get("sort", type=int) or sp["sort"], now_iso(), sid))
        elif act in SPEC_STATUS:
            db.x("UPDATE specialties SET status=?, updated_at=? WHERE id=?", (act, now_iso(), sid))
        _audit("specialty.update", f"specialty:{sid}", {"action": act})
        flash("Պահպանված է։ Գործող ընդունելություններում փոփոխությունը կկիրառվի կանոնները վերահրապարակելուց հետո։", "ok")
        return redirect(url_for("admin.specialty_edit", sid=sid))
    links = db.q("SELECT i.*, x.active FROM intake_specialties x JOIN intakes i ON i.id=x.intake_id WHERE x.specialty_id=?", (sid,))
    used = db.val("SELECT COUNT(*) FROM applications WHERE specialty_id=?", (sid,))
    return render_template("admin/specialty_edit.html", sp=sp, links=links, used=used, SPEC_STATUS=SPEC_STATUS)


# ---------------- հարցաշար ----------------

def _fv(fid):
    fv = _db().one("SELECT * FROM form_versions WHERE id=?", (fid,))
    if not fv:
        abort(404)
    return fv


@bp.route("/forms/<int:fid>")
@security.staff_required("manager")
def form_edit(fid):
    db = _db()
    fv = _fv(fid)
    fields = load_fields(db, fid, include_disabled=True)
    intake = _intake(fv["intake_id"])
    return render_template("admin/form_edit.html", fv=fv, fields=fields, intake=intake, FTYPES=FTYPES, COND_OPS=COND_OPS,
                           versions=db.q("SELECT * FROM form_versions WHERE intake_id=? ORDER BY version DESC", (fv["intake_id"],)),
                           impact=_form_impact(db, fv) if fv["status"] == "draft" else None)


def _form_impact(db, fv):
    cur = db.one("SELECT * FROM intakes WHERE id=?", (fv["intake_id"],))["current_form_version_id"]
    new = {f["field_key"]: f for f in load_fields(db, fv["id"])}
    old = {f["field_key"]: f for f in load_fields(db, cur)} if cur else {}
    return {
        "added_required": [f["label"] for k, f in new.items() if f["required"] and (k not in old or not old[k]["required"])],
        "added": [f["label"] for k, f in new.items() if k not in old],
        "removed": [f["label"] for k, f in old.items() if k not in new],
        "relabeled": [f"{old[k]['label']} → {f['label']}" for k, f in new.items() if k in old and old[k]["label"] != f["label"]],
        "drafts": db.val("SELECT COUNT(*) FROM applications WHERE intake_id=? AND status='draft'", (fv["intake_id"],)),
        "submitted": db.val("SELECT COUNT(*) FROM applications WHERE intake_id=? AND status<>'draft'", (fv["intake_id"],)),
    }


@bp.route("/forms/<int:fid>/new-draft", methods=["POST"])
@security.staff_required("manager")
def form_new_draft(fid):
    db = _db()
    src = _fv(fid)
    existing = db.one("SELECT id FROM form_versions WHERE intake_id=? AND status='draft'", (src["intake_id"],))
    if existing:
        return redirect(url_for("admin.form_edit", fid=existing["id"]))
    with db.tx():
        v = db.val("SELECT MAX(version) FROM form_versions WHERE intake_id=?", (src["intake_id"],)) + 1
        nid = db.x("INSERT INTO form_versions(intake_id,version,status,note,created_at) VALUES(?,?,?,?,?)",
                   (src["intake_id"], v, "draft", f"Հիմքը՝ տարբերակ {src['version']}", now_iso())).lastrowid
        _copy_fields(db, fid, nid)
        _audit("form.new_draft", f"form:{nid}")
    return redirect(url_for("admin.form_edit", fid=nid))


@bp.route("/forms/<int:fid>/publish", methods=["POST"])
@security.staff_required("manager")
def form_publish(fid):
    db = _db()
    fv = _fv(fid)
    if fv["status"] != "draft":
        abort(400)
    with db.tx():
        impact = _form_impact(db, fv)
        db.x("UPDATE form_versions SET status='superseded' WHERE intake_id=? AND status='published'", (fv["intake_id"],))
        db.x("UPDATE form_versions SET status='published', published_at=?, published_by=? WHERE id=?", (now_iso(), g.staff["id"], fid))
        db.x("UPDATE intakes SET current_form_version_id=?, updated_at=? WHERE id=?", (fid, now_iso(), fv["intake_id"]))
        _audit("form.publish", f"form:{fid}", impact)
    flash(f"Հարցաշարի տարբերակ {fv['version']}-ը հրապարակված է։ Ուղարկված հայտերը պահպանում են իրենց տարբերակը։", "ok")
    return redirect(url_for("admin.form_edit", fid=fid))


def _parse_options(text):
    out = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        if "|" in line:
            v, l = line.split("|", 1)
        else:
            v = l = line
        out.append({"value": v.strip(), "label": l.strip()})
    return out


@bp.route("/forms/<int:fid>/fields", methods=["POST"])
@bp.route("/forms/<int:fid>/fields/<int:field_id>", methods=["POST"])
@security.staff_required("manager")
def field_save(fid, field_id=None):
    db = _db()
    fv = _fv(fid)
    if fv["status"] != "draft":
        flash("Հրապարակված տարբերակը չի խմբագրվում․ ստեղծիր նոր սևագիր տարբերակ։", "error")
        return redirect(url_for("admin.form_edit", fid=fid))
    f = request.form
    act = f.get("action", "save")
    if field_id and act == "delete":
        row = db.one("SELECT * FROM fields WHERE id=? AND form_version_id=?", (field_id, fid))
        if row and row["field_key"] in ("first_name", "last_name", "email", "gpa_file", "consent_processing", "study_form", "course", "program_specialty"):
            flash("Հիմնական դաշտը չի ջնջվում․ կարող ես այն անջատել։", "error")
        else:
            db.x("DELETE FROM fields WHERE id=? AND form_version_id=?", (field_id, fid))
            _audit("field.delete", f"form:{fid}", {"field": row["field_key"] if row else None})
        return redirect(url_for("admin.form_edit", fid=fid))
    ftype = f.get("ftype", "text")
    if ftype not in FTYPES:
        abort(400)

    def iv(name):
        v = f.get(name, "").strip().replace(",", ".")
        try:
            return float(v) if v else None
        except ValueError:
            return None
    cond = {}
    if f.get("cond_field"):
        cond = {"field": f.get("cond_field"), "op": f.get("cond_op") if f.get("cond_op") in COND_OPS else "eq", "value": f.get("cond_value", "")}
    vals = dict(section=f.get("section", "").strip() or "Այլ", sort=int(iv("sort") or 999), label=f.get("label", "").strip(),
                question=f.get("label", "").strip(), why=f.get("why", "").strip(), instruction=f.get("instruction", "").strip(),
                example=f.get("example", "").strip(), ftype=ftype, required=1 if f.get("required") else 0, enabled=1 if f.get("enabled") else 0,
                min_len=int(iv("min_len")) if iv("min_len") else None, max_len=int(iv("max_len")) if iv("max_len") else None,
                min_val=iv("min_val"), max_val=iv("max_val"), options_json=dumps(_parse_options(f.get("options"))),
                condition_json=dumps(cond), error_text=f.get("error_text", "").strip(), consent_type=f.get("consent_type", "").strip() or None)
    if not vals["label"]:
        flash("Նշիր հարցի վերնագիրը։", "error")
        return redirect(url_for("admin.form_edit", fid=fid))
    if ftype in ("select", "multiselect") and not loads(vals["options_json"], []):
        flash("Ընտրության դաշտի համար նշիր տարբերակները։", "error")
        return redirect(url_for("admin.form_edit", fid=fid))
    if field_id:
        sets = ", ".join(f"{k}=?" for k in vals)
        db.x(f"UPDATE fields SET {sets} WHERE id=? AND form_version_id=?", (*vals.values(), field_id, fid))
        _audit("field.update", f"form:{fid}", {"field_id": field_id})
    else:
        key = f.get("field_key", "").strip().lower()
        if not re.fullmatch(r"[a-z][a-z0-9_]{1,40}", key):
            flash("Տեխնիկական ID-ն պետք է պարունակի լատինատառ փոքրատառեր, թվեր և «_» (օր․ custom_portfolio)։", "error")
            return redirect(url_for("admin.form_edit", fid=fid))
        if db.one("SELECT 1 FROM fields f JOIN form_versions v ON v.id=f.form_version_id WHERE v.intake_id=? AND f.field_key=? AND f.form_version_id=?", (fv["intake_id"], key, fid)):
            flash("Այս ID-ն արդեն օգտագործված է։", "error")
            return redirect(url_for("admin.form_edit", fid=fid))
        cols = ", ".join(vals)
        db.x(f"INSERT INTO fields(form_version_id, field_key, {cols}) VALUES(?,?,{','.join('?' * len(vals))})", (fid, key, *vals.values()))
        _audit("field.create", f"form:{fid}", {"field": key})
    flash("Հարցը պահպանված է սևագիր տարբերակում։", "ok")
    return redirect(url_for("admin.form_edit", fid=fid) + "#f-" + (str(field_id) if field_id else ""))


@bp.route("/forms/<int:fid>/preview")
@security.staff_required("manager")
def form_preview(fid):
    db = _db()
    fv = _fv(fid)
    intake = _intake(fv["intake_id"])
    fields = load_fields(db, fid)
    specs = _snapshot_specialties(db, intake["id"])
    return render_template("admin/form_preview.html", fv=fv, intake=intake, secs=sections(fields), specialties=specs,
                           universities=db.q("SELECT id,name FROM universities WHERE active=1 ORDER BY sort,name"))


# ---------------- հայտեր ----------------

def _app_or_404(app_id):
    a = _db().one("SELECT * FROM applications WHERE id=?", (app_id,))
    if not a or not security.staff_can_see_intake(a["intake_id"]) or a["status"] == "draft" and not security.has_role("manager"):
        abort(404)
    return a


@bp.route("/applications")
@security.staff_required()
def applications():
    db = _db()
    where, params = _scope_sql()
    sql = f"SELECT a.*, s.name specialty_name, i.name intake_name FROM applications a JOIN intakes i ON i.id=a.intake_id LEFT JOIN specialties s ON s.id=a.specialty_id WHERE {where}"
    args = request.args
    if args.get("status"):
        sql += " AND a.status=?"
        params.append(args["status"])
    else:
        sql += " AND a.status<>'draft'"
    for k, col in (("intake", "a.intake_id"), ("specialty", "a.specialty_id"), ("course", "a.course")):
        if args.get(k, type=int):
            sql += f" AND {col}=?"
            params.append(args.get(k, type=int))
    if args.get("form") in FORM_LABELS:
        sql += " AND a.study_form=?"
        params.append(args["form"])
    if args.get("university"):
        sql += " AND a.university LIKE ?"
        params.append(f"%{args['university']}%")
    if args.get("q"):
        sql += " AND (a.number LIKE ? OR a.first_name LIKE ? OR a.last_name LIKE ? OR a.email LIKE ?)"
        params += [f"%{args['q']}%"] * 4
    if args.get("files") == "pending":
        sql += " AND EXISTS (SELECT 1 FROM attachments t WHERE t.application_id=a.id AND t.state='submitted' AND t.scan_status IN ('pending','error'))"
    elif args.get("files") == "infected":
        sql += " AND EXISTS (SELECT 1 FROM attachments t WHERE t.application_id=a.id AND t.scan_status='infected')"
    if args.get("delivery") == "problem":
        sql += " AND EXISTS (SELECT 1 FROM outbox o WHERE o.application_id=a.id AND o.status IN ('failed','uncertain','temp_error','not_configured'))"
    if args.get("gpa_scale"):
        sql += " AND a.gpa_scale=?"
        params.append(args["gpa_scale"])
    total = db.val(f"SELECT COUNT(*) FROM ({sql})", params)
    sort = args.get("sort", "new")
    if sort == "gpa" and args.get("gpa_scale"):
        sql += " ORDER BY CAST(REPLACE(a.gpa_raw, ',', '.') AS REAL) DESC, a.id"
    elif sort == "old":
        sql += " ORDER BY a.submitted_at, a.id"
    else:
        sql += " ORDER BY a.submitted_at DESC, a.id DESC"
    page = max(args.get("page", 1, type=int), 1)
    per = 50
    rows = db.q(sql + f" LIMIT {per} OFFSET {(page - 1) * per}", params)
    return render_template("admin/applications.html", rows=rows, total=total, page=page, per=per, args=args,
                           intakes=db.q("SELECT id,name FROM intakes ORDER BY year DESC"),
                           specialties=db.q("SELECT id,name FROM specialties ORDER BY name"), sort=sort)


def _att_view(att):
    subj = f"s{g.staff['id']}"
    d = dict(att)
    allowed = att["scan_status"] == "clean" or (att["scan_status"] == "dev_unscanned" and _cfg().APP_ENV != "production")
    d["allowed"] = allowed and att["state"] != "deleted"
    if d["allowed"]:
        e1, s1 = security.sign_file_url(att["id"], "preview", subj)
        e2, s2 = security.sign_file_url(att["id"], "original", subj)
        d["preview_url"] = url_for("applicant.file", att_id=att["id"], variant="preview", exp=e1, sig=s1) if att["preview_key"] else None
        d["original_url"] = url_for("applicant.file", att_id=att["id"], variant="original", exp=e2, sig=s2)
    return d


@bp.route("/applications/<int:app_id>")
@security.staff_required()
def application(app_id):
    db = _db()
    a = _app_or_404(app_id)
    intake = _intake(a["intake_id"])
    settings = loads(intake["settings_json"], {})
    fields = load_fields(db, a["form_version_id"], include_disabled=True)
    by_key = {f["field_key"]: f for f in fields}
    specs = {r["id"]: r["name"] for r in db.q("SELECT id,name FROM specialties")}
    unis = {r["id"]: r["name"] for r in db.q("SELECT id,name FROM universities")}
    revs = db.q("SELECT * FROM application_revisions WHERE application_id=? ORDER BY revision", (app_id,))
    cur = loads(a["answers_json"], {})
    orig = loads(revs[0]["answers_json"], {}) if revs else {}
    rows = []
    for f in fields:
        if f["ftype"] == "file":
            continue
        k = f["field_key"]
        if k not in cur and k not in orig:
            continue
        rows.append({"f": f, "cur": display_value(f, cur.get(k), specs, unis), "orig": display_value(f, orig.get(k), specs, unis),
                     "raw": cur.get(k), "changed": cur.get(k) != orig.get(k)})
    atts = [_att_view(x) for x in db.q("SELECT * FROM attachments WHERE application_id=? AND state<>'draft' ORDER BY field_key, revision_added, ordinal", (app_id,))]
    out = db.q("SELECT * FROM outbox WHERE application_id=? ORDER BY id DESC", (app_id,))
    fv = db.one("SELECT * FROM form_versions WHERE id=?", (a["form_version_id"],))
    return render_template(
        "admin/application.html", a=a, intake=intake, rows=rows, atts=atts, by_key=by_key, revs=revs,
        consents=db.q("SELECT * FROM consents WHERE application_id=? ORDER BY id", (app_id,)),
        notes=db.q("SELECT n.*, s.name staff_name FROM review_notes n JOIN staff s ON s.id=n.staff_id WHERE application_id=? ORDER BY n.id DESC", (app_id,)),
        history=db.q("SELECT h.*, s.name staff_name FROM status_history h LEFT JOIN staff s ON s.id=h.staff_id WHERE application_id=? ORDER BY h.id", (app_id,)),
        audit_rows=db.q("SELECT * FROM audit_log WHERE target=? ORDER BY id DESC LIMIT 100", (f"application:{app_id}",)),
        irs=db.q("SELECT * FROM info_requests WHERE application_id=? ORDER BY id DESC", (app_id,)),
        out=out, transitions=allowed_transitions(a, settings), DEFAULT_PUBLIC_TEXT=DEFAULT_PUBLIC_TEXT, fv=fv,
        specialty_name=specs.get(a["specialty_id"]), current_fv=intake["current_form_version_id"], loads=loads,
        editable_fields=[f for f in fields if f["ftype"] not in ("file", "consent", "university", "specialty", "multiselect")])


@bp.route("/applications/<int:app_id>/action", methods=["POST"])
@security.staff_required()
def application_action(app_id):
    db = _db()
    a = _app_or_404(app_id)
    f = request.form
    act = f.get("action")
    try:
        if act == "status":
            change_status(db, app_id, g.staff["id"], f.get("to"), f.get("public_text"), f.get("internal_reason"), bool(f.get("notify_email")))
            flash("Կարգավիճակը փոխված է։", "ok")
        elif act == "note":
            if f.get("body", "").strip():
                db.x("INSERT INTO review_notes(application_id,staff_id,body,created_at) VALUES(?,?,?,?)", (app_id, g.staff["id"], f["body"].strip(), now_iso()))
                _audit("application.note", f"application:{app_id}")
        elif act == "info_request":
            due = local_input_to_utc(f.get("due_at")) if f.get("due_at") else None
            create_info_request(db, app_id, g.staff["id"], f.getlist("fields"), f.get("message", ""), due)
            flash("Լրացման հարցումն ուղարկված է։", "ok")
        elif act == "close_request":
            db.x("UPDATE info_requests SET status='closed' WHERE id=? AND application_id=?", (f.get("rid", type=int), app_id))
            _audit("info_request.close", f"application:{app_id}")
        elif act == "correct":
            changes = {k[4:]: v for k, v in f.items() if k.startswith("fld_")}
            rev = staff_correct(db, app_id, g.staff["id"], changes, f.get("reason", ""))
            flash(f"Ուղղումը պահպանված է որպես revision {rev}։ Սկզբնական տվյալը պահպանված է։" if rev else "Փոփոխություն չկա։", "ok")
        elif act == "equivalence":
            v = f.get("value")
            if v in ("pending", "confirmed", "not_equivalent", "needs_clarification"):
                db.x("UPDATE applications SET equivalence_status=? WHERE id=?", (v, app_id))
                _audit("application.equivalence", f"application:{app_id}", {"value": v})
        elif act == "retry":
            if not security.has_role("manager"):
                abort(403)
            outbox.manual_retry(db, f.get("event_id", type=int))
            _audit("outbox.retry", f"application:{app_id}", {"event": f.get("event_id")})
            flash("Առաքումը նորից հերթագրված է։", "ok")
        elif act == "anonymize":
            if not security.has_role("admin"):
                abort(403)
            if f.get("confirm") != a["number"]:
                flash("Հաստատման համար մուտքագրիր հայտի համարը։", "error")
            else:
                anonymize(db, _st(), app_id, g.staff["id"], f.get("reason", ""))
                flash("Անձնական տվյալները հեռացված են, ակտիվ Excel-ը վերագեներացվում է։ Արդեն ներբեռնված պատճենները և Telegram-ի հաղորդագրությունները ավտոմատ չեն վերանում։", "ok")
        else:
            abort(400)
    except SubmitError as e:
        flash(str(e) + (" " + "; ".join(e.errors.values()) if e.errors else ""), "error")
    return redirect(url_for("admin.application", app_id=app_id))


@bp.route("/attachments/<int:att_id>")
@security.staff_required()
def attachment_link(att_id):
    """Excel-ի պաշտպանված հղումը․ մուտքից հետո բացում է թույլատրելի փաստաթուղթը։"""
    db = _db()
    att = db.one("SELECT t.*, a.intake_id FROM attachments t JOIN applications a ON a.id=t.application_id WHERE t.id=?", (att_id,))
    if not att or not security.staff_can_see_intake(att["intake_id"]):
        abort(404)
    v = _att_view(att)
    if not v["allowed"]:
        abort(403, description="Կցորդի ստուգումը ավարտված չէ, ֆայլը վտանգավոր է կամ հեռացված։")
    return redirect(v["original_url"])


# ---------------- Excel / CSV ----------------

@bp.route("/exports")
@security.staff_required("manager")
def exports():
    db = _db()
    items = []
    for i in db.q("SELECT * FROM intakes ORDER BY year DESC"):
        items.append((i, excel_int.current_artifact(db, i["id"]),
                      db.val("SELECT COUNT(*) FROM outbox WHERE channel='excel' AND intake_id=? AND status IN ('queued','in_progress','temp_error')", (i["id"],))))
    return render_template("admin/exports.html", items=items, all_art=excel_int.current_artifact(db, None))


@bp.route("/exports/<scope>/download")
@security.staff_required("manager")
def export_download(scope):
    db = _db()
    if scope == "all":
        if not security.has_role("admin") and g.staff["intake_scope_json"]:
            abort(403)
        art = excel_int.current_artifact(db, None)
    else:
        iid = int(scope)
        if not security.staff_can_see_intake(iid):
            abort(403)
        art = excel_int.current_artifact(db, iid)
    if not art:
        flash("Excel ֆայլը դեռ ստեղծված չէ։", "error")
        return redirect(url_for("admin.exports"))
    _audit("export.download", f"excel:{art['id']}")
    return send_file(_st().local_path(art["storage_key"]), as_attachment=True,
                     download_name=f"apaga-{scope}-v{art['export_version']}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", max_age=0)


@bp.route("/exports/<int:iid>/regenerate", methods=["POST"])
@security.staff_required("manager")
def export_regenerate(iid):
    db = _db()
    from .applications import bump_data_version
    with db.tx():
        bump_data_version(db, iid, "manual")
    _audit("export.regenerate", f"intake:{iid}")
    flash("Excel-ի թարմացումը հերթագրված է։", "ok")
    return redirect(url_for("admin.exports"))


@bp.route("/exports/<int:iid>/csv")
@security.staff_required("manager")
def export_csv(iid):
    db = _db()
    if not security.staff_can_see_intake(iid):
        abort(403)
    out = io.StringIO()
    out.write("﻿")
    w = csv.writer(out)
    w.writerow(["application_id", "revision", "number", "first_name", "last_name", "email", "phone", "university", "specialty_official", "specialty", "study_form", "course", "gpa", "gpa_scale", "status"])
    specs = {r["id"]: r["name"] for r in db.q("SELECT id,name FROM specialties")}
    for a in db.q("SELECT * FROM applications WHERE intake_id=? AND status<>'draft' ORDER BY id", (iid,)):
        w.writerow([excel_int.safe_text_for_csv(x) for x in (a["id"], a["revision"], a["number"], a["first_name"], a["last_name"], a["email"],
                                                             a["phone"], a["university"], a["specialty_official"], specs.get(a["specialty_id"], ""), a["study_form"],
                                                             a["course"], a["gpa_raw"], a["gpa_scale"], STATUS_LABELS.get(a["status"]))])
    _audit("export.csv", f"intake:{iid}")
    return Response(out.getvalue(), mimetype="text/csv; charset=utf-8", headers={"Content-Disposition": f"attachment; filename=apaga-{iid}.csv"})


# ---------------- ինտեգրումներ ----------------

@bp.route("/integrations", methods=["GET", "POST"])
@security.staff_required("manager")
def integrations():
    db = _db()
    cfg = _cfg()
    if request.method == "POST":
        act = request.form.get("action")
        if act == "retry":
            outbox.manual_retry(db, request.form.get("event_id", type=int))
            _audit("outbox.retry", "", {"event": request.form.get("event_id")})
            flash("Նորից հերթագրված է։", "ok")
        elif act == "retry_all":
            ch = request.form.get("channel")
            n = db.x("UPDATE outbox SET status='queued', next_attempt_at=?, updated_at=? WHERE channel=? AND status IN ('failed','temp_error','not_configured')",
                     (now_iso(), now_iso(), ch)).rowcount
            _audit("outbox.retry_all", "", {"channel": ch, "n": n})
            flash(f"{n} առաջադրանք նորից հերթագրված է (անորոշները՝ միայն առանձին, ձեռքով)։", "ok")
        elif act == "test_telegram":
            r = tg_int.send_test(cfg)
            _audit("telegram.test", "", {"status": r.status})
            flash(f"Թեստային հաղորդագրություն՝ {outbox.STATUS_LABELS.get(r.status, r.status)}" + (f" ({r.error})" if r.error else ""),
                  "ok" if r.status == "done" else "error")
        elif act == "reconcile":
            from .worker import Worker
            rep = Worker(db, _st(), cfg).reconcile()
            _audit("outbox.reconcile", "", rep)
            flash(f"Համեմատություն․ Excel՝ {len(rep['excel_enqueued'])}, Telegram՝ {len(rep['telegram_enqueued'])}, նամակ՝ {len(rep['email_enqueued'])} նոր առաջադրանք։", "ok")
        return redirect(url_for("admin.integrations"))
    status = request.args.get("status", "")
    ch = request.args.get("channel", "")
    sql, p = "SELECT o.*, a.number FROM outbox o LEFT JOIN applications a ON a.id=o.application_id WHERE 1=1", []
    if status:
        sql += " AND o.status=?"
        p.append(status)
    if ch:
        sql += " AND o.channel=?"
        p.append(ch)
    rows = db.q(sql + " ORDER BY o.id DESC LIMIT 200", p)
    qrows, last_ok = outbox.queue_health(db)
    oldest = db.val("SELECT MIN(created_at) FROM outbox WHERE status IN ('queued','temp_error')")
    email_error = email_int.configuration_error(cfg)
    conf = {
        "telegram": "Կապակցված" if cfg.telegram_configured and cfg.TELEGRAM_SEND_ENABLED else ("Բանալին կա, ուղարկումն անջատված է" if cfg.telegram_configured else "Կապակցված չէ"),
        "telegram_chats": len(cfg.TELEGRAM_CHAT_IDS),
        "email": {"smtp": f"SMTP ({cfg.SMTP_HOST or 'հոսթ չկա'})",
                  "resend": "Resend HTTPS" + (f"․ {email_error}" if email_error else "․ կապակցված"),
                  "file": "Ֆայլային (զարգացման)․ նամակները չեն ուղարկվում"}.get(cfg.EMAIL_BACKEND, cfg.EMAIL_BACKEND),
        "scanner": {"clamd": "ClamAV (clamd)", "dev-skip": "Անջատված (միայն զարգացման)", "none": "Կարգավորված չէ․ ֆայլերը մնում են կարանտինում"}.get(cfg.SCANNER, cfg.SCANNER),
        "storage": f"{cfg.STORAGE_BACKEND}",
    }
    return render_template("admin/integrations.html", rows=rows, qrows=qrows, last_ok=last_ok, oldest=oldest, conf=conf, status=status, ch=ch)


# ---------------- բովանդակություն ----------------

PAGE_SLUGS = {"home": "Գլխավոր", "about": "Հիմնադրամի մասին", "program": "Ծրագրի մասին", "eligibility": "Ով կարող է դիմել",
              "how": "Ինչպես դիմել", "faq": "ՀՏՀ", "contact": "Կապ", "privacy": "Տվյալների մշակման քաղաքականություն",
              "terms": "Ծրագրի պայմաններ", "next_intake": "Հաջորդ ընդունելություն"}


@bp.route("/content", methods=["GET", "POST"])
@security.staff_required("manager")
def content():
    db = _db()
    if request.method == "POST":
        act = request.form.get("action")
        if act == "page":
            slug = request.form.get("slug")
            if slug not in PAGE_SLUGS:
                abort(400)
            cur = db.one("SELECT * FROM page_content WHERE slug=?", (slug,))
            with db.tx():
                db.x("INSERT INTO page_content_history(slug,version,title,body,saved_at,saved_by) VALUES(?,?,?,?,?,?)",
                     (slug, cur["version"], cur["title"], cur["body"], now_iso(), g.staff["id"]))
                db.x("UPDATE page_content SET title=?, body=?, version=version+1, updated_at=?, updated_by=? WHERE slug=?",
                     (request.form.get("title", "").strip(), request.form.get("body", ""), now_iso(), g.staff["id"], slug))
                _audit("content.page", f"page:{slug}")
            flash("Էջը պահպանված է։", "ok")
            return redirect(url_for("admin.content", edit=slug))
        if act == "foundation":
            fd = db.get_setting("foundation", {})
            for k in ("name_hy", "name_en", "email", "phone", "address", "website"):
                fd[k] = request.form.get(k, "").strip()
            for k in ("color_primary", "color_accent"):
                v = request.form.get(k, "")
                if re.fullmatch(r"#[0-9a-fA-F]{6}", v):
                    fd[k] = v
            fd["brand_colors_confirmed"] = bool(request.form.get("brand_colors_confirmed"))
            logo = request.files.get("logo")
            if logo and logo.filename:
                from PIL import Image
                try:
                    im = Image.open(logo.stream)
                    im.load()
                    im = im.convert("RGBA")
                    im.thumbnail((600, 300))
                    buf = io.BytesIO()
                    im.save(buf, "PNG")
                    key = _st().new_key("public") + ".png"
                    _st().put_bytes(key, buf.getvalue())
                    fd["logo_key"] = key
                except Exception:
                    flash("Լոգոն հնարավոր չէ բացել (PNG/JPG/WebP)։", "error")
            db.set_setting("foundation", fd, g.staff["id"])
            _audit("content.foundation")
            flash("Պահպանված է։", "ok")
        elif act == "university_add":
            n = request.form.get("name", "").strip()
            if n:
                db.x("INSERT OR IGNORE INTO universities(name,active,sort) VALUES(?,1,?)", (n, (db.val("SELECT MAX(sort) FROM universities") or 0) + 1))
                _audit("university.add", "", {"name": n})
        elif act == "university_toggle":
            db.x("UPDATE universities SET active=1-active WHERE id=?", (request.form.get("id", type=int),))
        elif act == "templates":
            t = db.get_setting("email_templates", {})
            for name in t:
                t[name]["subject"] = request.form.get(f"{name}_subject", t[name]["subject"])
                t[name]["body"] = request.form.get(f"{name}_body", t[name]["body"])
            db.set_setting("email_templates", t, g.staff["id"])
            tt = db.get_setting("telegram_template", {})
            tt["header"] = request.form.get("tg_header", tt.get("header"))
            tt["revision_header"] = request.form.get("tg_revision_header", tt.get("revision_header"))
            db.set_setting("telegram_template", tt, g.staff["id"])
            _audit("content.templates")
            flash("Ձևանմուշները պահպանված են։", "ok")
        elif act == "consents":
            c = db.get_setting("consent_texts", {})
            for k in c:
                nv = request.form.get(f"consent_{k}", "").strip()
                if nv and nv != c[k]["text"]:
                    c[k] = {"version": c[k]["version"] + 1, "text": nv}
            db.set_setting("consent_texts", c, g.staff["id"])
            _audit("content.consents", "", {k: v["version"] for k, v in c.items()})
            flash("Համաձայնության տեքստերը պահպանված են (փոփոխվածները ստացել են նոր տարբերակ)։", "ok")
        elif act == "stats":
            items = []
            for line in request.form.get("items", "").splitlines():
                if "|" in line:
                    v, l = line.split("|", 1)
                    items.append({"value": v.strip(), "label": l.strip()})
            sb = {"enabled": bool(request.form.get("enabled")), "items": items, "period": request.form.get("period", "").strip(),
                  "source": request.form.get("source", "").strip()}
            if sb["enabled"] and not (sb["items"] and sb["period"] and sb["source"]):
                flash("Վիճակագրությունը միացնելու համար նշիր տվյալները, ժամանակահատվածը և աղբյուրը։", "error")
                sb["enabled"] = False
            db.set_setting("stats_block", sb, g.staff["id"])
            _audit("content.stats")
        elif act == "partners":
            ps = []
            for line in request.form.get("partners", "").splitlines():
                parts = [x.strip() for x in line.split("|")]
                if parts and parts[0]:
                    ps.append({"name": parts[0], "url": parts[1] if len(parts) > 1 else "", "approved": True})
            db.set_setting("partners", ps, g.staff["id"])
            _audit("content.partners")
        return redirect(url_for("admin.content"))
    edit = request.args.get("edit")
    pages = db.q("SELECT * FROM page_content ORDER BY slug")
    return render_template("admin/content.html", pages=pages, PAGE_SLUGS=PAGE_SLUGS, edit=db.one("SELECT * FROM page_content WHERE slug=?", (edit,)) if edit else None,
                           fd=db.get_setting("foundation", {}), unis=db.q("SELECT * FROM universities ORDER BY sort, name"),
                           templates=db.get_setting("email_templates", {}), tgt=db.get_setting("telegram_template", {}),
                           consents=db.get_setting("consent_texts", {}), stats=db.get_setting("stats_block", {}),
                           partners=db.get_setting("partners", []))


# ---------------- վիճակագրություն ----------------

@bp.route("/stats")
@security.staff_required("manager")
def stats():
    db = _db()
    iid = request.args.get("intake", type=int)
    w, p = ("a.intake_id=?", [iid]) if iid else ("1=1", [])
    base = f"FROM applications a WHERE a.status<>'draft' AND {w}"
    return render_template("admin/stats.html", intakes=db.q("SELECT id,name FROM intakes ORDER BY year DESC"), iid=iid,
                           by_status=db.q(f"SELECT status k, COUNT(*) n {base} GROUP BY status ORDER BY n DESC", p),
                           by_uni=db.q(f"SELECT COALESCE(university,'—') k, COUNT(*) n {base} GROUP BY university ORDER BY n DESC", p),
                           by_spec=db.q(f"SELECT COALESCE(s.name,'—') k, COUNT(*) n FROM applications a LEFT JOIN specialties s ON s.id=a.specialty_id WHERE a.status<>'draft' AND {w} GROUP BY a.specialty_id ORDER BY n DESC", p),
                           by_day=db.q(f"SELECT substr(submitted_at,1,10) k, COUNT(*) n {base} GROUP BY k ORDER BY k", p),
                           drafts=db.val(f"SELECT COUNT(*) FROM applications a WHERE a.status='draft' AND {w}", p))


# ---------------- օգտատերեր, պահպանում, audit ----------------

@bp.route("/users", methods=["GET", "POST"])
@security.staff_required("admin")
def users():
    db = _db()
    if request.method == "POST":
        act = request.form.get("action")
        if act == "create":
            email = request.form.get("email", "").strip().lower()
            pw = request.form.get("password", "")
            role = request.form.get("role")
            if role not in security.ROLE_RANK or len(pw) < 12 or "@" not in email:
                flash("Ստուգիր էլ. հասցեն, դերը և գաղտնաբառը (առնվազն 12 նիշ)։", "error")
            else:
                scope = request.form.getlist("scope")
                db.x("INSERT INTO staff(email,name,password_hash,role,intake_scope_json,created_at) VALUES(?,?,?,?,?,?)",
                     (email, request.form.get("name", email), security.hash_password(pw), role,
                      dumps([int(x) for x in scope]) if scope else None, now_iso()))
                _audit("staff.create", f"staff:{email}", {"role": role})
        elif act in ("deactivate", "activate", "reset2fa"):
            sid = request.form.get("id", type=int)
            if sid == g.staff["id"] and act == "deactivate":
                flash("Չես կարող անջատել քո հաշիվը։", "error")
            else:
                if act == "reset2fa":
                    db.x("UPDATE staff SET totp_enabled=0, totp_secret=NULL WHERE id=?", (sid,))
                else:
                    db.x("UPDATE staff SET active=? WHERE id=?", (1 if act == "activate" else 0, sid))
                    if act == "deactivate":
                        db.x("DELETE FROM sessions WHERE kind LIKE 'staff%' AND subject_id=?", (sid,))
                _audit(f"staff.{act}", f"staff:{sid}")
        return redirect(url_for("admin.users"))
    return render_template("admin/users.html", rows=db.q("SELECT * FROM staff ORDER BY id"), intakes=db.q("SELECT id,name FROM intakes"), loads=loads)


@bp.route("/retention", methods=["GET", "POST"])
@security.staff_required("admin")
def retention():
    db = _db()
    r = db.get_setting("retention", {})
    candidates = None
    if request.method == "POST":
        act = request.form.get("action")
        if act == "save":
            for k in ("drafts_days", "rejected_days", "accepted_days", "files_days", "backups_days"):
                v = request.form.get(k, "").strip()
                r[k] = int(v) if v.isdigit() else None
            r["decided"] = bool(request.form.get("decided"))
            db.set_setting("retention", r, g.staff["id"])
            _audit("retention.save", "", r)
            flash("Պահպանված է։", "ok")
            return redirect(url_for("admin.retention"))
        from .retention import find_candidates, apply_retention
        candidates = find_candidates(db, r)
        if act == "apply":
            n = apply_retention(db, _st(), r, g.staff["id"])
            flash(f"Անանունացված է {n} հայտ։", "ok")
            return redirect(url_for("admin.retention"))
    return render_template("admin/retention.html", r=r, candidates=candidates)


@bp.route("/audit")
@security.staff_required("admin")
def audit_view():
    rows = _db().q("SELECT * FROM audit_log ORDER BY id DESC LIMIT 300")
    return render_template("admin/audit.html", rows=rows)
