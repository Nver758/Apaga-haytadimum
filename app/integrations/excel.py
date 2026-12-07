"""Ավտոմատ թարմացվող իրական .xlsx ֆայլ։
Հերթականություն․ ամբողջական snapshot (մեկ read transaction) → ստուգում → մշտական պահոց →
միայն վերջում ընթացիկ տարբերակի ցուցիչի փոխում, եթե տվյալների տարբերակն ավելի նոր է։"""
import os
import tempfile

from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from ..applications import STATUS_LABELS
from ..db import loads
from ..rules import FORM_LABELS, display_value
from ..timeutil import fmt_short, now_iso

CELL_LIMIT = 32000  # Excel-ի սահմանը 32767 է․ թողնում ենք պաշար
SHEET_APPS, SHEET_FILES, SHEET_EXTRA = "Հայտեր", "Կցորդներ", "Լրացուցիչ պատասխաններ"
DANGEROUS_START = ("=", "+", "-", "@", "\t", "\r", "\n")

# Փորձարկումների համար՝ գեներացման ընդհատման սիմուլյացիա
FAULT = {"after_build": None}


def safe_text_for_csv(v):
    s = "" if v is None else str(v)
    if s.startswith(DANGEROUS_START) or (s and ord(s[0]) < 32):
        return "'" + s
    return s


def _put(ws, row, col, value):
    """Օգտատիրոջ տեքստը միշտ գրվում է որպես տեքստ (ոչ բանաձև)։ Բազայի արժեքը չի փոխվում։"""
    c = ws.cell(row=row, column=col)
    if isinstance(value, str):
        value = ILLEGAL_CHARACTERS_RE.sub("�", value)
        c.value = value
        if c.data_type == "f":
            c.data_type = "s"
    else:
        c.value = value
    return c


def _chunks(s, n):
    return [s[i:i + n] for i in range(0, len(s), n)] or [""]


def snapshot(db, intake_id=None):
    """Վերադարձնում է բոլոր անհրաժեշտ տվյալները մեկ համահունչ պահի դրությամբ։"""
    with db.tx(immediate=False):
        if intake_id is None:
            dv = db.val("SELECT COALESCE(SUM(data_version),0) FROM intakes")
            apps = db.q("SELECT * FROM applications WHERE status<>'draft' ORDER BY id")
        else:
            dv = db.val("SELECT data_version FROM intakes WHERE id=?", (intake_id,))
            apps = db.q("SELECT * FROM applications WHERE intake_id=? AND status<>'draft' ORDER BY id", (intake_id,))
        app_ids = [a["id"] for a in apps]
        fvs = {a["form_version_id"] for a in apps}
        fields_by_fv = {}
        for fv in fvs:
            fields_by_fv[fv] = {r["field_key"]: dict(r, options=loads(r["options_json"], [])) for r in
                                db.q("SELECT * FROM fields WHERE form_version_id=? ORDER BY sort", (fv,))}
        atts = db.q("SELECT * FROM attachments WHERE application_id IN (%s) AND state IN ('submitted','replaced','deleted') ORDER BY application_id, field_key, ordinal"
                    % ",".join("?" * len(app_ids)), app_ids) if app_ids else []
        consents = db.q("SELECT * FROM consents WHERE application_id IN (%s) ORDER BY id" % ",".join("?" * len(app_ids)), app_ids) if app_ids else []
        intakes = {r["id"]: r for r in db.q("SELECT * FROM intakes")}
        specialties = {r["id"]: r["name"] for r in db.q("SELECT id,name FROM specialties")}
        universities = {r["id"]: r["name"] for r in db.q("SELECT id,name FROM universities")}
    return dict(dv=dv, apps=apps, fields_by_fv=fields_by_fv, atts=atts, consents=consents, intakes=intakes,
                specialties=specialties, universities=universities)


FIXED = [
    ("application_id", "application_id"), ("revision", "revision"), ("number", "Հայտի համար"),
    ("submitted_at", "Ուղարկման ժամանակ"), ("updated_at", "Վերջին փոփոխություն"), ("intake", "Ընդունելություն"),
    ("first_name", "Անուն"), ("last_name", "Ազգանուն"), ("email", "Էլ. հասցե"), ("phone", "Հեռախոս"),
    ("university", "Բուհ"), ("specialty_official", "Մասնագիտություն (բուհում)"), ("specialty", "Ընտրված ուղղություն"),
    ("study_form", "Ուսուցման ձև"), ("course", "Կուրս (դիմելու պահին)"), ("gpa_raw", "ՄՈԳ (սկզբնական արժեք)"),
    ("gpa_scale", "Սանդղակ"), ("gpa_period", "ՄՈԳ-ի ժամանակահատված"), ("status", "Կարգավիճակ"),
    ("consents", "Հայտարարություններ/համաձայնություններ"), ("form_version", "Հարցաշարի տարբերակ"), ("admin_link", "Ադմին քարտ"),
]
SKIP_DYNAMIC = {"first_name", "last_name", "email", "phone", "university", "specialty_official", "program_specialty",
                "study_form", "course", "gpa_value", "gpa_scale", "gpa_period"}


def build_workbook(snap, base_url, path):
    wb = Workbook()
    ws = wb.active
    ws.title = SHEET_APPS
    wf = wb.create_sheet(SHEET_FILES)
    wx = wb.create_sheet(SHEET_EXTRA)
    head_font = Font(bold=True, color="FFFFFF")
    head_fill = PatternFill("solid", fgColor="1D3F6E")

    # դինամիկ սյունակներ՝ բոլոր օգտագործված հարցաշարի տարբերակներից (կայուն field_key-ով)
    dyn = {}
    for fv in sorted(snap["fields_by_fv"]):
        for k, f in snap["fields_by_fv"][fv].items():
            if k in SKIP_DYNAMIC or f["ftype"] in ("file", "consent"):
                continue
            dyn[k] = f["label"]
    dyn_keys = list(dyn)
    headers = [h for _, h in FIXED] + [f"{dyn[k]} [{k}]" for k in dyn_keys]
    for i, h in enumerate(headers, 1):
        c = _put(ws, 1, i, h)
        c.font, c.fill = head_font, head_fill
    for i, h in enumerate(["application_id", "Հայտի համար", "revision", "Դաշտ", "field_key", "Մաս", "Արժեք"], 1):
        c = _put(wx, 1, i, h)
        c.font, c.fill = head_font, head_fill
    for i, h in enumerate(["application_id", "Հայտի համար", "Փաստաթուղթ", "field_key", "Հերթ", "Ֆայլի անուն", "Տեսակ",
                           "Չափ (KB)", "Էջեր", "Ստուգման վիճակ", "Վիճակ", "Ավելացվել է revision", "Պաշտպանված հղում (մուտք է պահանջում)"], 1):
        c = _put(wf, 1, i, h)
        c.font, c.fill = head_font, head_fill

    cons_by_app = {}
    for c in snap["consents"]:
        cons_by_app.setdefault(c["application_id"], {})[c["consent_type"]] = c
    extra_row = 2
    for r, a in enumerate(snap["apps"], 2):
        answers = loads(a["answers_json"], {})
        fields = snap["fields_by_fv"].get(a["form_version_id"], {})
        sp = answers.get("program_specialty")
        cons = cons_by_app.get(a["id"], {})
        cons_txt = "; ".join(f"{t}: {'այո' if c['accepted'] else 'ոչ'} (տարբ. {c['text_version']})" for t, c in cons.items())
        intake = snap["intakes"].get(a["intake_id"])
        fixed_vals = {
            "application_id": a["id"], "revision": a["revision"], "number": a["number"],
            "submitted_at": fmt_short(a["submitted_at"]), "updated_at": fmt_short(a["updated_at"]),
            "intake": intake["name"] if intake else "",
            "first_name": a["first_name"], "last_name": a["last_name"], "email": a["email"], "phone": a["phone"],
            "university": a["university"], "specialty_official": a["specialty_official"],
            "specialty": display_value(fields.get("program_specialty"), sp, snap["specialties"]) if sp else "",
            "study_form": FORM_LABELS.get(a["study_form"], a["study_form"]), "course": a["course"],
            "gpa_raw": a["gpa_raw"], "gpa_scale": a["gpa_scale"], "gpa_period": a["gpa_period"],
            "status": STATUS_LABELS.get(a["status"], a["status"]), "consents": cons_txt,
            "form_version": a["form_version_id"], "admin_link": f"{base_url}/admin/applications/{a['id']}",
        }
        for i, (k, _) in enumerate(FIXED, 1):
            v = fixed_vals[k]
            c = _put(ws, r, i, v if not isinstance(v, str) else v)
            if k == "admin_link":
                c.hyperlink = v
                c.font = Font(color="0563C1", underline="single")
            if k == "phone":
                c.number_format = "@"
        for j, k in enumerate(dyn_keys, len(FIXED) + 1):
            f = fields.get(k)
            raw = answers.get(k)
            val = display_value(f, raw, snap["specialties"], snap["universities"]) if f else ("" if raw is None else str(raw))
            multi = isinstance(raw, list) and len(raw) > 1
            if len(val) > CELL_LIMIT or multi:
                parts = _chunks(val, CELL_LIMIT) if not multi else [display_value(f, x, snap["specialties"]) for x in raw]
                _put(ws, r, j, val if not len(val) > CELL_LIMIT else f"[{len(parts)} մաս՝ տես «{SHEET_EXTRA}» թերթը]")
                for pi, part in enumerate(parts, 1):
                    for col, v in enumerate([a["id"], a["number"], a["revision"], dyn[k], k, f"{pi}/{len(parts)}", part], 1):
                        _put(wx, extra_row, col, v)
                    extra_row += 1
            else:
                _put(ws, r, j, val)
    fr = 2
    numbers = {a["id"]: a["number"] for a in snap["apps"]}
    for at in snap["atts"]:
        fields = {}
        for a in snap["apps"]:
            if a["id"] == at["application_id"]:
                fields = snap["fields_by_fv"].get(a["form_version_id"], {})
                break
        link = f"{base_url}/admin/attachments/{at['id']}" if at["state"] != "deleted" else ""
        vals = [at["application_id"], numbers.get(at["application_id"]), fields.get(at["field_key"], {}).get("label", at["field_key"]),
                at["field_key"], at["ordinal"] + 1, at["orig_name"], at["kind"], round(at["size"] / 1024, 1), at["pages"],
                {"clean": "Ստուգված", "pending": "Ստուգումը ընթացքի մեջ է", "infected": "Վտանգավոր", "error": "Սխալ",
                 "dev_unscanned": "Չստուգված (dev)"}.get(at["scan_status"], at["scan_status"]),
                {"submitted": "Ակտիվ", "replaced": "Փոխարինված", "deleted": "Հեռացված"}.get(at["state"], at["state"]),
                at["revision_added"], link]
        for col, v in enumerate(vals, 1):
            c = _put(wf, fr, col, v)
            if col == len(vals) and link:
                c.hyperlink = link
        fr += 1
    for sheet in (ws, wf, wx):
        sheet.freeze_panes = "A2"
        for col in range(1, sheet.max_column + 1):
            sheet.column_dimensions[get_column_letter(col)].width = 22
        sheet.auto_filter.ref = sheet.dimensions
    for row in wx.iter_rows(min_row=2, min_col=7, max_col=7):
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")
    info = wb.create_sheet("Մասին")
    for i, (k, v) in enumerate([("Գեներացվել է", now_iso()), ("Տվյալների տարբերակ", snap["dv"]), ("Հայտերի քանակ", len(snap["apps"])),
                                ("Նշում", "Սա դիտարկման և հաշվետվության պատճեն է։ Ձեռքով խմբագրումը չի փոխում համակարգի տվյալները։ "
                                          "Նախկինում ներբեռնված պատճենը ինքնուրույն չի թարմացվում։")], 1):
        _put(info, i, 1, k)
        _put(info, i, 2, v)
    wb.save(path)
    return len(snap["apps"])


def verify(path, expected_ids):
    wb = load_workbook(path, read_only=True)
    ws = wb[SHEET_APPS]
    ids = [row[0] for row in ws.iter_rows(min_row=2, max_col=1, values_only=True) if row[0] is not None]
    wb.close()
    if sorted(ids) != sorted(expected_ids) or len(ids) != len(set(ids)):
        raise RuntimeError(f"Excel-ի ստուգումը ձախողվեց․ սպասվում էր {len(expected_ids)} տող, ստացվեց {len(ids)}")


def regenerate(db, storage, cfg, intake_id=None):
    """Վերադարձնում է dict(status, artifact_id, data_version, rows)։"""
    snap = snapshot(db, intake_id)
    scope = f"intake:{intake_id}" if intake_id else "all"
    fd, tmp = tempfile.mkstemp(suffix=".xlsx")
    os.close(fd)
    try:
        rows = build_workbook(snap, cfg.PUBLIC_BASE_URL, tmp)
        verify(tmp, [a["id"] for a in snap["apps"]])
        if FAULT["after_build"]:
            FAULT["after_build"]()
        export_version = db.next_counter(f"excel_export_{scope}")
        key = storage.new_key(f"exports/{scope.replace(':', '-')}") + f"-v{export_version}.xlsx"
        size, sha = storage.put_file(key, tmp)
    finally:
        os.unlink(tmp)
    with db.tx():
        cur = db.one("SELECT * FROM excel_artifacts WHERE scope=? AND is_current=1", (scope,))
        is_new = cur is None or cur["data_version"] < snap["dv"] or (cur["data_version"] == snap["dv"] and cur["row_count"] != rows)
        if is_new:
            db.x("UPDATE excel_artifacts SET is_current=0 WHERE scope=?", (scope,))
        aid = db.x("INSERT INTO excel_artifacts(scope,intake_id,storage_key,data_version,export_version,row_count,sha256,generated_at,is_current) VALUES(?,?,?,?,?,?,?,?,?)",
                   (scope, intake_id, key, snap["dv"], export_version, rows, sha, now_iso(), 1 if is_new else 0)).lastrowid
        if not is_new:
            db.x("UPDATE excel_artifacts SET purged=1 WHERE id=?", (aid,))
    if not is_new:
        storage.delete(key)
        return {"status": "stale_skipped", "artifact_id": None, "data_version": snap["dv"], "rows": rows}
    _purge_old(db, storage, scope, intake_id)
    return {"status": "ok", "artifact_id": aid, "data_version": snap["dv"], "rows": rows}


def _purge_old(db, storage, scope, intake_id, keep=5):
    """Հին տարբերակների մաքրում․ անանունացումից առաջ ստեղծվածները ջնջվում են ամբողջությամբ։"""
    purge_before = None
    if intake_id:
        purge_before = db.val("SELECT pii_purged_at FROM intakes WHERE id=?", (intake_id,))
    else:
        purge_before = db.val("SELECT MAX(pii_purged_at) FROM intakes")
    olds = db.q("SELECT * FROM excel_artifacts WHERE scope=? AND is_current=0 AND purged=0 ORDER BY id DESC", (scope,))
    for i, a in enumerate(olds):
        if i >= keep or (purge_before and a["generated_at"] <= purge_before):
            storage.delete(a["storage_key"])
            db.x("UPDATE excel_artifacts SET purged=1 WHERE id=?", (a["id"],))


def current_artifact(db, intake_id=None):
    scope = f"intake:{intake_id}" if intake_id else "all"
    return db.one("SELECT * FROM excel_artifacts WHERE scope=? AND is_current=1", (scope,))


def ids_in_artifact(storage, art):
    path = storage.local_path(art["storage_key"])
    wb = load_workbook(path, read_only=True)
    ids = {row[0] for row in wb[SHEET_APPS].iter_rows(min_row=2, max_col=1, values_only=True) if row[0] is not None}
    wb.close()
    return ids
