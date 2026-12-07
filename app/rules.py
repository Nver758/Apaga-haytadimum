"""Ընդունելության կանոններ, համապատասխանության ստուգում, հարցաշարի ստուգում։
Հանրային էջերը, հայտի հուշումները և սերվերային ստուգումները կարդում են նույն
հրապարակված կանոնների տարբերակը (rule_versions)։"""
import re
from decimal import Decimal, InvalidOperation

from .db import loads
from .timeutil import parse, utcnow

FORM_LABELS = {"full_time": "Առկա", "part_time": "Հեռակա"}
STATE_LABELS = {"draft": "Նախագիծ", "scheduled": "Պլանավորված", "open": "Բաց", "closed": "Փակ", "archived": "Արխիվ"}
FILE_TYPES = ("file",)
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_RE = re.compile(r"^\+\d[\d\s\-()]{6,20}$")
URL_RE = re.compile(r"^https?://[^\s]+$", re.I)


def course_label(c):
    c = int(c)
    return "1-ին" if c == 1 else f"{c}-րդ"


def pair_label(p):
    return f"{FORM_LABELS.get(p['form'], p['form'])} ուսուցում, {course_label(p['course'])} կուրս"


def published_rules(db, intake):
    if not intake or not intake["current_rule_version_id"]:
        return None
    rv = db.one("SELECT * FROM rule_versions WHERE id=?", (intake["current_rule_version_id"],))
    if not rv:
        return None
    w = loads(rv["window_json"], {})
    return {
        "rule_version_id": rv["id"],
        "version": rv["version"],
        "settings": loads(rv["settings_json"], {}),
        "specialties": loads(rv["specialties_json"], []),
        "opens_at": w.get("opens_at"),
        "closes_at": w.get("closes_at"),
    }


def intake_state(intake, rules=None):
    """Իրական վիճակը՝ հաշվի առնելով հրապարակված ժամկետները և սերվերի ժամանակը։
    Սահմանային կանոն․ բաց է, եթե opens_at <= այժմ < closes_at։"""
    st = intake["status"]
    if st in ("draft", "archived", "closed"):
        return st
    if rules is None or not rules.get("opens_at") or not rules.get("closes_at"):
        return "draft"
    now = utcnow()
    if now < parse(rules["opens_at"]):
        return "scheduled"
    if now >= parse(rules["closes_at"]):
        return "closed"
    return "open"


def public_intake(db):
    """Հանրային էջերում ցուցադրվող ընդունելությունը։"""
    rows = db.q("SELECT * FROM intakes WHERE status IN ('scheduled','open','closed') AND current_rule_version_id IS NOT NULL ORDER BY year DESC, id DESC")
    best = None
    order = {"open": 0, "scheduled": 1, "closed": 2}
    for r in rows:
        rules = published_rules(db, r)
        st = intake_state(r, rules)
        if st not in order:
            continue
        cand = (order[st], -r["year"], r, rules, st)
        if best is None or cand[:2] < best[:2]:
            best = cand
    if not best:
        return None, None, None
    return best[2], best[3], best[4]


# ---------------- համապատասխանություն ----------------

def eligibility(rules, study_form, course, university_id=None, university_other="", specialty_id=None, universities=None):
    """Վերադարձնում է (result, messages)․ result ∈ ok | no | unclear։"""
    msgs = []
    result = "ok"
    s = rules["settings"]
    pairs = s.get("allowed_pairs", [])
    try:
        course = int(course)
    except (TypeError, ValueError):
        return "no", ["Ընտրիր դիմելու պահին քո կուրսը։"]
    if not any(p["form"] == study_form and int(p["course"]) == course for p in pairs):
        allowed = "; ".join(pair_label(p) for p in pairs) or "համակցություններ դեռ հրապարակված չեն"
        msgs.append(f"Այս ընդունելությանը կարող են դիմել միայն հետևյալ համակցությունները՝ {allowed}։ "
                    f"Քո նշածը՝ {FORM_LABELS.get(study_form, '—')} ուսուցում, {course_label(course)} կուրս, ներառված չէ։ "
                    "Կուրսը հաշվվում է դիմելու պահին։")
        result = "no"
    if specialty_id is not None:
        ids = {sp["id"] for sp in rules["specialties"]}
        if int(specialty_id) not in ids:
            msgs.append("Ընտրված ուղղությունը այս ընդունելության ակտիվ ցանկում չէ։")
            result = "no"
    if university_id in (None, "", "other"):
        if university_other:
            msgs.append("Քո բուհը ցանկում չէ․ հայտը կարող ես ներկայացնել, իսկ բուհի և կրթական ծրագրի համապատասխանությունը կճշտի հիմնադրամը։")
            if result == "ok":
                result = "unclear"
    if s.get("accreditation_rule"):
        msgs.append("Բուհի/կրթական ծրագրի պահանջ՝ " + s["accreditation_rule"])
    if result == "ok":
        msgs.insert(0, "Նախնական տվյալներով դու համապատասխանում ես այս ընդունելության հրապարակված պայմաններին։ Վերջնական որոշումը կայացվում է հայտի դիտարկումից հետո։")
    return result, msgs


# ---------------- հարցաշար ----------------

def load_fields(db, form_version_id, include_disabled=False):
    rows = db.q("SELECT * FROM fields WHERE form_version_id=? ORDER BY sort, id", (form_version_id,))
    out = []
    for r in rows:
        f = dict(r)
        f["options"] = loads(r["options_json"], [])
        f["condition"] = loads(r["condition_json"], {})
        if f["enabled"] or include_disabled:
            out.append(f)
    return out


def sections(fields):
    secs = []
    for f in fields:
        if not secs or secs[-1]["name"] != f["section"]:
            secs.append({"name": f["section"], "fields": []})
        secs[-1]["fields"].append(f)
    return secs


def field_visible(f, answers):
    c = f.get("condition") or {}
    if not c or not c.get("field"):
        return True
    v = answers.get(c["field"])
    op = c.get("op", "eq")
    target = c.get("value")
    if isinstance(v, list):
        vs = [str(x) for x in v]
    else:
        vs = [str(v)] if v not in (None, "") else []
    if op == "eq":
        return str(target) in vs
    if op == "neq":
        return str(target) not in vs
    if op == "in":
        allowed = [t.strip() for t in str(target).split(",")]
        return any(x in allowed for x in vs)
    if op == "filled":
        return bool(vs) and vs != ["False"]
    return True


def parse_decimal(raw):
    if raw is None:
        return None
    s = str(raw).strip().replace(" ", "").replace(",", ".")
    if not re.fullmatch(r"\d+(\.\d+)?", s):
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def validate(fields, answers, rules, attachments_count, universities_ids=None, require_complete=True):
    """Վերադարձնում է {field_key: սխալի հայերեն տեքստ}։ attachments_count՝ {field_key: n}։"""
    errors = {}
    s = rules["settings"] if rules else {}
    for f in fields:
        k = f["field_key"]
        if not field_visible(f, answers):
            continue
        v = answers.get(k)
        req = bool(f["required"])
        if k == "cv_file" and s.get("cv_required"):
            req = True
        custom = f["error_text"] or None
        t = f["ftype"]
        empty = v in (None, "", [], False) or (t == "university" and not (isinstance(v, dict) and (v.get("id") or v.get("other", "").strip())))
        if t == "file":
            n = attachments_count.get(k, 0)
            if req and n == 0 and require_complete:
                errors[k] = custom or "Կցիր առնվազն մեկ ֆայլ։"
            continue
        if empty:
            if req and require_complete:
                errors[k] = custom or ("Այս հաստատումը պարտադիր է։" if t == "consent" else "Այս դաշտը պարտադիր է։")
            continue
        if t in ("text", "textarea", "email", "phone", "url"):
            sv = str(v).strip()
            if f["min_len"] and len(sv) < f["min_len"]:
                errors[k] = custom or f"Գրիր առնվազն {f['min_len']} նիշ (այժմ՝ {len(sv)})։"
            elif f["max_len"] and len(sv) > f["max_len"]:
                errors[k] = custom or f"Առավելագույնը {f['max_len']} նիշ է (այժմ՝ {len(sv)})։"
            elif t == "email" and not EMAIL_RE.match(sv):
                errors[k] = custom or "Էլեկտրոնային հասցեն սխալ ձևաչափ ունի։"
            elif t == "phone" and not PHONE_RE.match(sv):
                errors[k] = custom or "Նշիր համարը երկրի կոդով, օրինակ՝ +374 XX XXXXXX։"
            elif t == "url" and not URL_RE.match(sv):
                errors[k] = custom or "Հղումը պետք է սկսվի https:// կամ http://։"
        elif t in ("decimal", "number"):
            d = parse_decimal(v)
            if d is None:
                errors[k] = custom or "Մուտքագրիր թիվ (օրինակ՝ 17,4 կամ 17.4)։"
            elif f["min_val"] is not None and d < Decimal(str(f["min_val"])):
                errors[k] = custom or f"Արժեքը չի կարող փոքր լինել {f['min_val']}-ից։"
            elif f["max_val"] is not None and d > Decimal(str(f["max_val"])):
                errors[k] = custom or f"Արժեքը չի կարող մեծ լինել {f['max_val']}-ից։"
        elif t == "select":
            if str(v) not in [str(o["value"]) for o in f["options"]]:
                errors[k] = custom or "Ընտրիր տարբերակներից մեկը։"
        elif t == "multiselect":
            vals = v if isinstance(v, list) else [v]
            allowed = [str(o["value"]) for o in f["options"]]
            if any(str(x) not in allowed for x in vals):
                errors[k] = custom or "Ընտրիր թույլատրված տարբերակներից։"
        elif t == "date":
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(v)):
                errors[k] = custom or "Նշիր ամսաթիվը։"
        elif t == "university":
            if v.get("id") and universities_ids is not None and int(v["id"]) not in universities_ids:
                errors[k] = custom or "Ընտրիր բուհը ցանկից կամ նշիր անվանումը։"
        elif t == "specialty":
            ids = {sp["id"] for sp in (rules["specialties"] if rules else [])}
            vals = v if isinstance(v, list) else [v]
            maxn = s.get("max_specialties", 1) if s.get("multi_specialty_enabled") else 1
            try:
                vals = [int(x) for x in vals]
            except (TypeError, ValueError):
                vals = [-1]
            if any(x not in ids for x in vals):
                errors[k] = custom or "Այս ուղղությունն այլևս ակտիվ չէ։ Ընտրիր ակտիվ ցանկից։"
            elif len(vals) > maxn:
                errors[k] = custom or f"Կարող ես ընտրել առավելագույնը {maxn} ուղղություն։"
    # կապակցված ստուգումներ
    if rules and require_complete and "study_form" not in errors and "course" not in errors and answers.get("study_form") and answers.get("course"):
        res, msgs = eligibility(rules, answers.get("study_form"), answers.get("course"))
        if res == "no":
            errors["course"] = msgs[0] if msgs else "Համակցությունը թույլատրված չէ։"
    gv, gs = parse_decimal(answers.get("gpa_value")), answers.get("gpa_scale")
    if gv is not None and gs and gs != "other" and "gpa_value" not in errors:
        if gv > Decimal(gs):
            errors["gpa_value"] = f"ՄՈԳ-ը չի կարող գերազանցել սանդղակի առավելագույնը ({gs})։ Ստուգիր արժեքն ու սանդղակը։"
        elif s.get("gpa_threshold_enabled") and s.get("gpa_threshold_value") is not None and str(s.get("gpa_threshold_scale")) == str(gs):
            if gv < Decimal(str(s["gpa_threshold_value"])):
                errors["gpa_value"] = (f"Այս ընդունելության հրապարակված շեմը {s['gpa_threshold_value']} է {gs} միավորանոց սանդղակով"
                                       + (f" ({s['gpa_method']})" if s.get("gpa_method") else "") + "։")
    return errors


def display_value(f, v, specialties_by_id=None, universities_by_id=None):
    """Պատասխանի ընթեռնելի ներկայացում (պատմական հարցաշարի տարբերակով)։"""
    if v in (None, "", []):
        return ""
    t = f["ftype"] if f else "text"
    if t in ("select", "multiselect") and f:
        m = {str(o["value"]): o["label"] for o in f["options"]}
        if isinstance(v, list):
            return ", ".join(m.get(str(x), str(x)) for x in v)
        return m.get(str(v), str(v))
    if t == "consent":
        return "Այո" if v else "Ոչ"
    if t == "university":
        if isinstance(v, dict):
            if v.get("id") and universities_by_id:
                return universities_by_id.get(int(v["id"]), f"#{v['id']}")
            return (v.get("other") or "") + " (ցանկից դուրս)"
        return str(v)
    if t == "specialty":
        vals = v if isinstance(v, list) else [v]
        return ", ".join((specialties_by_id or {}).get(int(x), f"#{x}") for x in vals)
    return str(v)
