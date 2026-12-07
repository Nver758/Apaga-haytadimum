"""Հայտի կյանքի ցիկլը․ սևագիր, ուղարկում (մեկ transaction + outbox), revision-ներ,
կարգավիճակներ, լրացումների հարցումներ, անանունացում։"""
from . import outbox
from .db import audit, dumps, loads
from .rules import intake_state, load_fields, parse_decimal, published_rules, validate
from .timeutil import now_iso

STATUS_LABELS = {
    "draft": "Սևագիր", "received": "Ստացված", "docs_review": "Փաստաթղթերը ստուգվում են", "needs_info": "Լրացման կարիք կա",
    "prelim_passed": "Նախնական փուլն անցած", "invited_next": "Հաջորդ փուլ հրավիրված", "test_stage": "Թեստային փուլ",
    "interview_stage": "Հարցազրույցի փուլ", "reserve": "Պահուստային", "accepted": "Ընդունված", "rejected": "Չընդունված",
    "withdrawn": "Հետ վերցված",
}
DEFAULT_PUBLIC_TEXT = {
    "received": "Հայտը ստացվել է և սպասում է դիտարկման։",
    "docs_review": "Հայտի փաստաթղթերը ստուգվում են։",
    "needs_info": "Անհրաժեշտ է լրացնել տեղեկություններ․ տես ստորև ներկայացված հարցումը։",
    "prelim_passed": "Հայտը անցել է նախնական փուլը։ Հաջորդ քայլի մասին կտեղեկացնենք էլեկտրոնային նամակով։",
    "invited_next": "Դու հրավիրված ես ընտրության հաջորդ փուլ։ Մանրամասները կստանաս էլեկտրոնային նամակով։",
    "test_stage": "Ընթանում է թեստային փուլը։",
    "interview_stage": "Ընթանում է հարցազրույցի փուլը։",
    "reserve": "Հայտը ներառված է պահուստային ցանկում։",
    "accepted": "Շնորհավորում ենք․ դու ընդունված ես ծրագրին։ Հաջորդ քայլերը կստանաս էլեկտրոնային նամակով։",
    "rejected": "Այս ընդունելության շրջանակում հայտը չի ընդունվել։ Շնորհակալություն հետաքրքրության համար։",
    "withdrawn": "Հայտը հետ է վերցված։",
}
TRANSITIONS = {
    "received": ["docs_review", "needs_info", "rejected", "withdrawn"],
    "docs_review": ["needs_info", "prelim_passed", "reserve", "rejected", "withdrawn"],
    "needs_info": ["docs_review", "rejected", "withdrawn"],
    "prelim_passed": ["invited_next", "reserve", "rejected", "withdrawn"],
    "invited_next": ["test_stage", "interview_stage", "reserve", "accepted", "rejected", "withdrawn"],
    "test_stage": ["interview_stage", "reserve", "accepted", "rejected", "withdrawn"],
    "interview_stage": ["reserve", "accepted", "rejected", "withdrawn"],
    "reserve": ["accepted", "rejected", "withdrawn"],
    "accepted": ["withdrawn"],
    "rejected": [],
    "withdrawn": [],
}
EDITABLE_INFO_STATES = ("needs_info",)
PII_PLACEHOLDER = "[հեռացված]"


class SubmitError(Exception):
    def __init__(self, message, errors=None):
        super().__init__(message)
        self.errors = errors or {}


def allowed_transitions(app, settings):
    out = []
    for t in TRANSITIONS.get(app["status"], []):
        if t == "test_stage" and not settings.get("enable_test_status"):
            continue
        if t == "interview_stage" and not settings.get("enable_interview_status"):
            continue
        out.append(t)
    return out


# ---------------- սևագիր ----------------

def get_or_create_draft(db, intake, applicant):
    app = db.one("SELECT * FROM applications WHERE intake_id=? AND applicant_id=?", (intake["id"], applicant["id"]))
    notice = None
    if app is None:
        ts = now_iso()
        with db.tx():
            db.x("""INSERT INTO applications(intake_id,applicant_id,status,form_version_id,draft_json,email,created_at,updated_at,is_test)
                    VALUES(?,?,'draft',?,?,?,?,?,?) ON CONFLICT(intake_id,applicant_id) DO NOTHING""",
                 (intake["id"], applicant["id"], intake["current_form_version_id"], dumps({"email": applicant["email"]}),
                  applicant["email"], ts, ts, applicant["is_test"]))
        app = db.one("SELECT * FROM applications WHERE intake_id=? AND applicant_id=?", (intake["id"], applicant["id"]))
    elif app["status"] == "draft" and app["form_version_id"] != intake["current_form_version_id"]:
        old = db.val("SELECT version FROM form_versions WHERE id=?", (app["form_version_id"],))
        new = db.val("SELECT version FROM form_versions WHERE id=?", (intake["current_form_version_id"],))
        db.x("UPDATE applications SET form_version_id=?, updated_at=? WHERE id=?", (intake["current_form_version_id"], now_iso(), app["id"]))
        app = db.one("SELECT * FROM applications WHERE id=?", (app["id"],))
        notice = f"Հարցաշարը թարմացվել է (տարբերակ {old} → {new})։ Լրացրածդ պատասխանները պահպանված են․ ստուգիր նոր կամ փոփոխված հարցերը։"
    return app, notice


def clean_value(f, v):
    t = f["ftype"]
    if t == "consent":
        return bool(v) and v not in ("0", "false", "False")
    if t == "multiselect" or (t == "specialty" and isinstance(v, list)):
        return [str(x) for x in (v if isinstance(v, list) else [v]) if str(x)]
    if t == "university":
        if isinstance(v, dict):
            uid = v.get("id")
            return {"id": int(uid) if str(uid or "").isdigit() else None, "other": str(v.get("other", ""))[:300]}
        return {"id": None, "other": ""}
    if t == "file":
        return None
    if v is None:
        return ""
    return str(v)[:20000]


def save_draft(db, app, fields, partial, seq=None, allowed_keys=None):
    """Միավորում է սևագրին։ seq-ը կանխում է ավելի հին հարցման վերագրումը։"""
    by_key = {f["field_key"]: f for f in fields}
    with db.tx():
        cur = db.one("SELECT * FROM applications WHERE id=?", (app["id"],))
        if cur["status"] != "draft":
            raise SubmitError("Հայտն արդեն ուղարկված է․ սևագիրը փոփոխել հնարավոր չէ։")
        if seq is not None and int(seq) <= cur["draft_seq"]:
            return cur["draft_saved_at"], False
        d = loads(cur["draft_json"], {})
        for k, v in partial.items():
            if k not in by_key or (allowed_keys is not None and k not in allowed_keys):
                continue
            if k == "email":
                continue  # հաստատված հասցեն փոխվում է միայն մուտքի միջոցով
            cv = clean_value(by_key[k], v)
            if cv is not None:
                d[k] = cv
        ts = now_iso()
        db.x("UPDATE applications SET draft_json=?, draft_saved_at=?, draft_seq=?, updated_at=? WHERE id=?",
             (dumps(d), ts, int(seq) if seq is not None else cur["draft_seq"], ts, app["id"]))
    return ts, True


def attachment_counts(db, app_id, states=("draft", "submitted")):
    q = "SELECT field_key, COUNT(*) n FROM attachments WHERE application_id=? AND state IN (%s) GROUP BY field_key" % ",".join("?" * len(states))
    return {r["field_key"]: r["n"] for r in db.q(q, (app_id, *states))}


def _extract(db, answers):
    uni = answers.get("university") or {}
    uni_name = None
    if isinstance(uni, dict):
        if uni.get("id"):
            uni_name = db.val("SELECT name FROM universities WHERE id=?", (uni["id"],))
        elif uni.get("other"):
            uni_name = uni["other"] + " (ցանկից դուրս)"
    sp = answers.get("program_specialty")
    if isinstance(sp, list):
        sp = sp[0] if sp else None
    return {
        "first_name": answers.get("first_name"), "last_name": answers.get("last_name"),
        "email": answers.get("email"), "phone": answers.get("phone"),
        "university": uni_name, "specialty_id": int(sp) if str(sp or "").isdigit() else None,
        "specialty_official": answers.get("specialty_official"),
        "study_form": answers.get("study_form"),
        "course": int(answers["course"]) if str(answers.get("course") or "").isdigit() else None,
        "gpa_raw": answers.get("gpa_value"), "gpa_scale": answers.get("gpa_scale"), "gpa_period": answers.get("gpa_period"),
    }


def _set_extracted(db, app_id, answers):
    ex = _extract(db, answers)
    sets = ", ".join(f"{k}=?" for k in ex)
    db.x(f"UPDATE applications SET {sets} WHERE id=?", (*ex.values(), app_id))


def bump_data_version(db, intake_id, reason, application_id=None, revision=None):
    db.x("UPDATE intakes SET data_version=data_version+1 WHERE id=?", (intake_id,))
    dv = db.val("SELECT data_version FROM intakes WHERE id=?", (intake_id,))
    outbox.enqueue(db, "excel", reason, application_id=application_id, intake_id=intake_id, revision=revision,
                   payload={"data_version": dv}, dedupe_key=f"excel:{intake_id}:{dv}")
    return dv


def make_number(db, year):
    n = db.next_counter(f"app_number_{year}")
    return f"APAGA-{year}-{n:06d}"


# ---------------- ուղարկում ----------------

def submit(db, app_id, applicant_id, submit_key):
    """Պաշտոնական ուղարկում մեկ transaction-ով։ Կրկնակի կանչը նույն key-ով վերադարձնում է նույն արդյունքը։
    Վերադարձնում է (application_row, created: bool)։"""
    with db.tx():
        app = db.one("SELECT * FROM applications WHERE id=? AND applicant_id=?", (app_id, applicant_id))
        if not app:
            raise SubmitError("Հայտը չի գտնվել։")
        if app["status"] != "draft":
            return app, False  # արդեն ուղարկված է (նույն կամ այլ key-ով)․ երկրորդ հայտ չի ստեղծվում
        if submit_key and db.one("SELECT 1 FROM applications WHERE submit_key=?", (submit_key,)):
            raise SubmitError("Անվավեր ուղարկման նույնականացուցիչ։ Թարմացրու էջը։")
        intake = db.one("SELECT * FROM intakes WHERE id=?", (app["intake_id"],))
        rules = published_rules(db, intake)
        st = intake_state(intake, rules)
        if st != "open":
            msg = {"scheduled": "Ընդունելությունը դեռ բաց չէ։", "closed": "Ընդունելությունը փակ է․ վերջնաժամկետն անցել է։"}.get(st, "Ընդունելությունը բաց չէ։")
            raise SubmitError(msg)
        if app["form_version_id"] != intake["current_form_version_id"]:
            raise SubmitError("Հարցաշարը թարմացվել է։ Վերաբեռնիր էջը, ստուգիր պատասխաններն ու կրկին ուղարկիր։")
        fields = load_fields(db, app["form_version_id"])
        answers = loads(app["draft_json"], {})
        uni_ids = {r[0] for r in db.q("SELECT id FROM universities WHERE active=1")}
        counts = attachment_counts(db, app_id)
        errors = validate(fields, answers, rules, counts, uni_ids)
        pending = db.val("SELECT COUNT(*) FROM attachments WHERE application_id=? AND state='draft' AND scan_status='infected'", (app_id,))
        if pending:
            errors["_files"] = "Կցորդներից մեկը վտանգավոր է ճանաչվել․ հեռացրու այն։"
        if errors:
            raise SubmitError("Հայտում կան սխալներ կամ բաց թողնված պարտադիր դաշտեր։", errors)
        ts = now_iso()
        number = make_number(db, intake["year"])
        db.x("""UPDATE applications SET status='received', number=?, revision=1, answers_json=?, submit_key=?, submitted_at=?,
                rule_version_id=?, public_status_text=?, updated_at=? WHERE id=?""",
             (number, dumps(answers), submit_key, ts, rules["rule_version_id"], DEFAULT_PUBLIC_TEXT["received"], ts, app_id))
        _set_extracted(db, app_id, answers)
        db.x("INSERT INTO application_revisions(application_id,revision,form_version_id,answers_json,source,actor_id,reason,created_at) VALUES(?,?,?,?,?,?,?,?)",
             (app_id, 1, app["form_version_id"], dumps(answers), "applicant", applicant_id, "Սկզբնական ներկայացում", ts))
        texts = db.get_setting("consent_texts", {})
        for f in fields:
            if f["ftype"] == "consent" and f["consent_type"]:
                t = texts.get(f["consent_type"], {"version": 0, "text": f["instruction"]})
                db.x("INSERT INTO consents(application_id,consent_type,text_version,text_snapshot,accepted,accepted_at,revision) VALUES(?,?,?,?,?,?,1)",
                     (app_id, f["consent_type"], t["version"], t["text"], 1 if answers.get(f["field_key"]) else 0, ts))
        db.x("UPDATE attachments SET state='submitted', revision_added=1 WHERE application_id=? AND state='draft'", (app_id,))
        db.x("INSERT INTO status_history(application_id,from_status,to_status,public_text,internal_reason,created_at) VALUES(?,?,?,?,?,?)",
             (app_id, "draft", "received", DEFAULT_PUBLIC_TEXT["received"], "Ուղարկվել է դիմորդի կողմից", ts))
        bump_data_version(db, intake["id"], "submitted", app_id, 1)
        outbox.enqueue(db, "telegram", "submitted", app_id, intake["id"], 1, dedupe_key=f"tg:{app_id}:1:submitted")
        if rules["settings"].get("email_confirmation_enabled", True):
            outbox.enqueue(db, "email", "submitted", app_id, intake["id"], 1, dedupe_key=f"mail:{app_id}:submitted")
        audit(db, "applicant", applicant_id, "application.submit", f"application:{app_id}", {"number": number})
        return db.one("SELECT * FROM applications WHERE id=?", (app_id,)), True


# ---------------- աշխատակցի գործողություններ ----------------

def change_status(db, app_id, staff_id, to_status, public_text, internal_reason, notify_email=False):
    with db.tx():
        app = db.one("SELECT * FROM applications WHERE id=?", (app_id,))
        intake = db.one("SELECT * FROM intakes WHERE id=?", (app["intake_id"],))
        settings = loads(intake["settings_json"], {})
        if to_status not in allowed_transitions(app, settings):
            raise SubmitError(f"«{STATUS_LABELS.get(app['status'])}» → «{STATUS_LABELS.get(to_status, to_status)}» անցումը թույլատրված չէ։")
        public_text = (public_text or "").strip() or DEFAULT_PUBLIC_TEXT.get(to_status, "")
        ts = now_iso()
        db.x("UPDATE applications SET status=?, public_status_text=?, updated_at=? WHERE id=?", (to_status, public_text, ts, app_id))
        hid = db.x("INSERT INTO status_history(application_id,from_status,to_status,public_text,internal_reason,staff_id,created_at) VALUES(?,?,?,?,?,?,?)",
                   (app_id, app["status"], to_status, public_text, internal_reason or "", staff_id, ts)).lastrowid
        bump_data_version(db, app["intake_id"], "status", app_id, app["revision"])
        if settings.get("telegram", {}).get("notify_on_status"):
            outbox.enqueue(db, "telegram", "status", app_id, app["intake_id"], app["revision"], payload={"status": to_status}, dedupe_key=f"tg:{app_id}:status:{hid}")
        if notify_email:
            outbox.enqueue(db, "email", "status", app_id, app["intake_id"], app["revision"], payload={"status": to_status}, dedupe_key=f"mail:{app_id}:status:{hid}")
        audit(db, "staff", staff_id, "application.status", f"application:{app_id}", {"from": app["status"], "to": to_status, "reason": internal_reason})


def staff_correct(db, app_id, staff_id, changes, reason):
    """Աշխատակցի ուղղում․ նոր revision, սկզբնական ներկայացումը (revision 1) մնում է անփոփոխ։"""
    if not reason.strip():
        raise SubmitError("Նշիր ուղղման պատճառը։")
    with db.tx():
        app = db.one("SELECT * FROM applications WHERE id=?", (app_id,))
        fields = {f["field_key"]: f for f in load_fields(db, app["form_version_id"], include_disabled=True)}
        answers = loads(app["answers_json"], {})
        changed = {}
        for k, v in changes.items():
            if k in fields and fields[k]["ftype"] not in ("file", "consent"):
                nv = clean_value(fields[k], v)
                if nv != answers.get(k):
                    changed[k] = {"from": answers.get(k), "to": nv}
                    answers[k] = nv
        if not changed:
            return None
        rev = app["revision"] + 1
        ts = now_iso()
        db.x("INSERT INTO application_revisions(application_id,revision,form_version_id,answers_json,source,actor_id,reason,created_at) VALUES(?,?,?,?,?,?,?,?)",
             (app_id, rev, app["form_version_id"], dumps(answers), "staff", staff_id, reason, ts))
        db.x("UPDATE applications SET answers_json=?, revision=?, updated_at=? WHERE id=?", (dumps(answers), rev, ts, app_id))
        _set_extracted(db, app_id, answers)
        bump_data_version(db, app["intake_id"], "staff_correction", app_id, rev)
        audit(db, "staff", staff_id, "application.correct", f"application:{app_id}", {"revision": rev, "changed": changed, "reason": reason})
        return rev


def create_info_request(db, app_id, staff_id, field_keys, message, due_at):
    if not field_keys or not message.strip():
        raise SubmitError("Ընտրիր ճշտվող դաշտը/փաստաթուղթը և գրիր հարցը։")
    with db.tx():
        app = db.one("SELECT * FROM applications WHERE id=?", (app_id,))
        if db.one("SELECT 1 FROM info_requests WHERE application_id=? AND status='open'", (app_id,)):
            raise SubmitError("Այս հայտի համար արդեն կա բաց հարցում։")
        if app["status"] != "needs_info":
            change_status(db, app_id, staff_id, "needs_info", "", "Լրացման հարցում")
        rid = db.x("INSERT INTO info_requests(application_id,field_keys_json,message,due_at,status,created_by,created_at) VALUES(?,?,?,?,'open',?,?)",
                   (app_id, dumps(field_keys), message.strip(), due_at, staff_id, now_iso())).lastrowid
        outbox.enqueue(db, "email", "info_request", app_id, app["intake_id"], app["revision"], payload={"request_id": rid}, dedupe_key=f"mail:{app_id}:ir:{rid}")
        audit(db, "staff", staff_id, "info_request.create", f"application:{app_id}", {"request_id": rid, "fields": field_keys})
        return rid


def respond_info_request(db, app_id, applicant_id, request_id, partial):
    with db.tx():
        app = db.one("SELECT * FROM applications WHERE id=? AND applicant_id=?", (app_id, applicant_id))
        ir = db.one("SELECT * FROM info_requests WHERE id=? AND application_id=? AND status='open'", (request_id, app_id))
        if not app or not ir:
            raise SubmitError("Հարցումը չի գտնվել կամ արդեն փակ է։")
        keys = loads(ir["field_keys_json"], [])
        fields = {f["field_key"]: f for f in load_fields(db, app["form_version_id"], include_disabled=True)}
        answers = loads(app["answers_json"], {})
        changed = {}
        for k in keys:
            f = fields.get(k)
            if not f or f["ftype"] == "file":
                continue
            if k in partial:
                nv = clean_value(f, partial[k])
                if nv != answers.get(k):
                    changed[k] = {"from": answers.get(k), "to": nv}
                    answers[k] = nv
        new_files = db.q("SELECT * FROM attachments WHERE application_id=? AND info_request_id=? AND state='draft'", (app_id, request_id))
        if any(scan == "infected" for scan in (a["scan_status"] for a in new_files)):
            raise SubmitError("Նոր կցորդներից մեկը վտանգավոր է ճանաչվել․ հեռացրու այն։")
        file_keys_needed = [k for k in keys if fields.get(k, {}).get("ftype") == "file"]
        for fk in file_keys_needed:
            if not any(a["field_key"] == fk for a in new_files):
                raise SubmitError(f"Կցիր նոր փաստաթուղթը՝ «{fields[fk]['label']}»։")
        rules = published_rules(db, db.one("SELECT * FROM intakes WHERE id=?", (app["intake_id"],)))
        errs = validate([fields[k] for k in keys if k in fields and fields[k]["ftype"] != "file"], answers, rules, {}, None)
        if errs:
            raise SubmitError("Ստուգիր լրացված դաշտերը։", errs)
        rev = app["revision"] + 1
        ts = now_iso()
        for fk in {a["field_key"] for a in new_files}:
            db.x("UPDATE attachments SET state='replaced', revision_removed=? WHERE application_id=? AND field_key=? AND state='submitted'", (rev, app_id, fk))
        db.x("UPDATE attachments SET state='submitted', revision_added=? WHERE application_id=? AND info_request_id=? AND state='draft'", (rev, app_id, request_id))
        db.x("INSERT INTO application_revisions(application_id,revision,form_version_id,answers_json,source,actor_id,reason,info_request_id,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
             (app_id, rev, app["form_version_id"], dumps(answers), "applicant", applicant_id, "Պատասխան լրացման հարցմանը", request_id, ts))
        db.x("UPDATE applications SET answers_json=?, revision=?, updated_at=? WHERE id=?", (dumps(answers), rev, ts, app_id))
        _set_extracted(db, app_id, answers)
        db.x("UPDATE info_requests SET status='answered', answered_at=? WHERE id=?", (ts, request_id))
        if app["status"] == "needs_info":
            db.x("UPDATE applications SET status='docs_review', public_status_text=? WHERE id=?", (DEFAULT_PUBLIC_TEXT["docs_review"], app_id))
            db.x("INSERT INTO status_history(application_id,from_status,to_status,public_text,internal_reason,created_at) VALUES(?,?,?,?,?,?)",
                 (app_id, "needs_info", "docs_review", DEFAULT_PUBLIC_TEXT["docs_review"], "Դիմորդը պատասխանել է լրացման հարցմանը", ts))
        bump_data_version(db, app["intake_id"], "info_response", app_id, rev)
        intake = db.one("SELECT settings_json FROM intakes WHERE id=?", (app["intake_id"],))
        if loads(intake["settings_json"], {}).get("telegram", {}).get("notify_on_revision", True):
            outbox.enqueue(db, "telegram", "revision", app_id, app["intake_id"], rev, dedupe_key=f"tg:{app_id}:{rev}:revision")
        audit(db, "applicant", applicant_id, "info_request.respond", f"application:{app_id}", {"request_id": request_id, "revision": rev, "changed": list(changed)})
        return rev


# ---------------- անանունացում ----------------

PII_KEYS = ("first_name", "last_name", "email", "phone", "motivation", "skills_goal", "experience", "availability_note",
            "other_funding", "cv_link", "specialty_official", "faculty", "gpa_period", "gpa_value")


def anonymize(db, storage, app_id, actor_id, reason):
    """Հեռացնում է անձնական տվյալները բազայից ու ֆայլերը պահոցից, չեղարկում է հերթում մնացած
    առաքումները և վերագեներացնում է ակտիվ Excel-ը։ Արդեն ներբեռնված պատճենները և
    Telegram-ում արդեն փոխանցված հաղորդագրությունները ավտոմատ չեն վերանում։"""
    with db.tx():
        app = db.one("SELECT * FROM applications WHERE id=?", (app_id,))
        if not app or app["anonymized_at"]:
            return False
        ts = now_iso()

        def scrub(js):
            d = loads(js, {})
            for k in list(d):
                if k in PII_KEYS or k.startswith("custom_"):
                    d[k] = PII_PLACEHOLDER
            return dumps(d)

        db.x("""UPDATE applications SET answers_json=?, draft_json=?, first_name=?, last_name=?, email=?, phone=?, specialty_official=?,
                gpa_raw=NULL, gpa_period=NULL, anonymized_at=?, updated_at=? WHERE id=?""",
             (scrub(app["answers_json"]), scrub(app["draft_json"]), PII_PLACEHOLDER, PII_PLACEHOLDER, PII_PLACEHOLDER, PII_PLACEHOLDER,
              PII_PLACEHOLDER, ts, ts, app_id))
        for r in db.q("SELECT id, answers_json FROM application_revisions WHERE application_id=?", (app_id,)):
            db.x("UPDATE application_revisions SET answers_json=? WHERE id=?", (scrub(r["answers_json"]), r["id"]))
        db.x("UPDATE review_notes SET body=? WHERE application_id=?", (PII_PLACEHOLDER, app_id))
        for a in db.q("SELECT * FROM attachments WHERE application_id=?", (app_id,)):
            storage.delete(a["storage_key"])
            if a["preview_key"]:
                storage.delete(a["preview_key"])
            db.x("UPDATE attachments SET state='deleted', orig_name=?, storage_key='', preview_key=NULL WHERE id=?", (PII_PLACEHOLDER, a["id"]))
        db.x("""UPDATE outbox SET status='cancelled', last_error='Տվյալները հեռացված են', updated_at=?
                WHERE application_id=? AND status IN ('queued','temp_error','in_progress','failed','uncertain','not_configured')
                AND channel IN ('telegram','email','scan')""", (ts, app_id))
        db.x("UPDATE applicants SET email=?, anonymized_at=? WHERE id=? AND NOT EXISTS (SELECT 1 FROM applications WHERE applicant_id=? AND id<>? AND anonymized_at IS NULL)",
             (f"deleted-{app['applicant_id']}@invalid", ts, app["applicant_id"], app["applicant_id"], app_id))
        db.x("DELETE FROM sessions WHERE kind='applicant' AND subject_id=?", (app["applicant_id"],))
        db.x("UPDATE intakes SET pii_purged_at=? WHERE id=?", (ts, app["intake_id"]))
        bump_data_version(db, app["intake_id"], "anonymized", app_id, app["revision"])
        # Telegram հաղորդագրությունների ջնջման փորձ (Bot API-ն թույլ է տալիս միայն 48 ժամվա ընթացքում)
        sent = db.q("SELECT id FROM outbox WHERE application_id=? AND channel='telegram' AND status='done'", (app_id,))
        if sent:
            outbox.enqueue(db, "telegram_delete", "anonymized", app_id, app["intake_id"], None,
                           payload={"event_ids": [r["id"] for r in sent]}, dedupe_key=f"tgdel:{app_id}")
        audit(db, "staff", actor_id, "application.anonymize", f"application:{app_id}", {"reason": reason})
        return True


def gpa_sort_key(app):
    return parse_decimal(app["gpa_raw"])
