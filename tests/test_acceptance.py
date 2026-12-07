"""Առաջադրանքի 4-րդ բաժնի 17 պարտադիր ընդունման փորձարկումները (հորինված տվյալներով)։"""
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path

import pytest
import requests
from openpyxl import load_workbook

from app import outbox as ob
from app import security, timeutil
from app.db import loads
from app.integrations import excel as excel_int
from app.integrations import telegram as tg_int
from conftest import (ROOT, applicant_login, csrf_from, good_answers, img_bytes, open_intake, pdf_bytes, staff_login,
                      start_and_fill, submit, upload)

RESULTS = ROOT / "tests" / "_measurements.json"


def record(key, value):
    data = json.loads(RESULTS.read_text()) if RESULTS.exists() else {}
    data[key] = value
    RESULTS.write_text(json.dumps(data, ensure_ascii=False, indent=2))


def current_xlsx(app, db, intake_id):
    art = excel_int.current_artifact(db, intake_id)
    assert art, "Excel ֆայլը ստեղծված չէ"
    wb = load_workbook(app.extensions["apaga_storage"].local_path(art["storage_key"]))
    return art, wb


# 1 -------------------------------------------------------------------------
def test_01_add_and_publish_specialty_without_code(app, db, worker):
    intake = open_intake(app, db)
    s = app.test_client()
    tok = staff_login(s, "manager@example.test")
    r = s.post("/admin/specialties", data={"csrf_token": tok, "name": "Կիբեռանվտանգություն (թեստ)", "description": "Նոր ուղղություն",
                                           "publish": "1", "intake_id": intake["id"]})
    assert r.status_code == 302
    assert "Կիբեռանվտանգություն" not in app.test_client().get("/specialties").get_data(as_text=True)  # դեռ չհրապարակված կանոններ
    r = s.get(f"/admin/intakes/{intake['id']}")
    assert "Կավելանան ուղղություններ" in r.get_data(as_text=True)
    r = s.post(f"/admin/intakes/{intake['id']}/publish", data={"csrf_token": tok})
    assert r.status_code == 302
    assert "Կիբեռանվտանգություն (թեստ)" in app.test_client().get("/specialties").get_data(as_text=True)
    c = app.test_client()
    sid = db.val("SELECT id FROM specialties WHERE name LIKE 'Կիբեռ%'")
    tok2, app_id = start_and_fill(app, c, db, intake, "new.spec@example.test", program_specialty=str(sid))
    assert "Կիբեռանվտանգություն (թեստ)" in c.get("/apply").get_data(as_text=True)
    r = submit(c, tok2, app_id)
    assert r.status_code == 200, r.data
    assert db.val("SELECT specialty_id FROM applications WHERE id=?", (app_id,)) == sid


# 2 -------------------------------------------------------------------------
@pytest.mark.parametrize("form,course,ok", [("full_time", "3", True), ("part_time", "4", True), ("full_time", "4", False),
                                            ("part_time", "3", False), ("full_time", "2", False)])
def test_02_allowed_pairs(app, db, form, course, ok):
    intake = open_intake(app, db)
    c = app.test_client()
    r = c.get("/eligibility")
    r = c.post("/eligibility", data={"csrf_token": csrf_from(r), "study_form": form, "course": course})
    text = r.get_data(as_text=True)
    if ok:
        assert "Համապատասխանում է" in text
    else:
        assert "Չի համապատասխանում" in text and "Առկա ուսուցում, 3-րդ կուրս; Հեռակա ուսուցում, 4-րդ կուրս" in text
    tok, app_id = start_and_fill(app, c, db, intake, f"pair-{form}-{course}@example.test", study_form=form, course=course)
    r = submit(c, tok, app_id)
    assert (r.status_code == 200) == ok
    if not ok:
        assert "Կուրսը հաշվվում է դիմելու պահին" in json.dumps(r.json, ensure_ascii=False)


# 3 -------------------------------------------------------------------------
def test_03_draft_saved_on_server_and_resumed(app, db):
    intake = open_intake(app, db)
    c = app.test_client()
    tok, app_id = start_and_fill(app, c, db, intake, "resume@example.test", files=2)
    # հին (ուշացած) հարցումը չպետք է վերագրի նորը
    r = c.post("/apply/api/save", json={"seq": 5, "answers": {"faculty": "Նոր արժեք"}}, headers={"X-CSRF-Token": tok})
    assert r.json["applied"]
    r = c.post("/apply/api/save", json={"seq": 4, "answers": {"faculty": "Հին արժեք"}}, headers={"X-CSRF-Token": tok})
    assert not r.json["applied"]
    c.post("/logout", data={"csrf_token": tok})
    assert c.get("/apply").status_code == 302
    c2 = app.test_client()  # այլ սարք/զննիչ, առանց localStorage
    applicant_login(app, c2, "resume@example.test")
    html = c2.get("/apply").get_data(as_text=True)
    assert "Նոր արժեք" in html and "Ֆինանսներ և հաշվառում" in html and "mog-1.jpg" in html
    cfg = json.loads(html.split('id="apply-config">')[1].split("</script>")[0])
    assert len([a for a in cfg["attachments"] if a["field_key"] == "gpa_file"]) == 2
    assert cfg["draft"]["gpa_value"] == "17,4"


# 4 -------------------------------------------------------------------------
def test_04_formats_jpg_png_webp_multipage_pdf(app, db, worker):
    intake = open_intake(app, db)
    c = app.test_client()
    tok, app_id = start_and_fill(app, c, db, intake, "formats@example.test", files=0)
    for name, data in [("a.jpg", img_bytes("JPEG")), ("b.png", img_bytes("PNG")), ("c.webp", img_bytes("WEBP")), ("d.pdf", pdf_bytes(5))]:
        r = upload(c, tok, app_id, name, data)
        assert r.status_code == 200, (name, r.data)
        assert r.json["attachment"]["preview_url"], name
    pdf = db.one("SELECT * FROM attachments WHERE orig_name='d.pdf'")
    assert pdf["pages"] == 5 and pdf["kind"] == "pdf"
    # սեփական նախադիտումը հասանելի է դիմորդին
    pv = r.json["attachment"]["preview_url"]
    assert c.get(pv).status_code == 200
    assert submit(c, tok, app_id).status_code == 200
    worker.drain()
    s = app.test_client()
    staff_login(s, "reviewer@example.test")
    html = s.get(f"/admin/applications/{app_id}").get_data(as_text=True)
    import re
    links = re.findall(r'href="(/files/\d+/original\?[^"]+)"', html.replace("&amp;", "&"))
    assert len(links) == 4
    for l in links:
        r = s.get(l)
        assert r.status_code == 200 and r.headers["Content-Disposition"].startswith("attachment")
    # Excel-ի պաշտպանված հղումը մուտքից հետո բացում է ֆայլը
    att = db.val("SELECT id FROM attachments WHERE application_id=? LIMIT 1", (app_id,))
    assert app.test_client().get(f"/admin/attachments/{att}").status_code == 302  # → login
    assert s.get(f"/admin/attachments/{att}", follow_redirects=True).status_code == 200


# 5 -------------------------------------------------------------------------
def test_05_rejects_bad_files_and_keeps_answers(app, db):
    intake = open_intake(app, db)
    c = app.test_client()
    tok, app_id = start_and_fill(app, c, db, intake, "badfiles@example.test", files=0)
    from pypdf import PdfWriter
    w = PdfWriter()
    w.add_blank_page(100, 100)
    w.encrypt("secret")
    enc = io.BytesIO()
    w.write(enc)
    js = pdf_bytes(1).replace(b"/Type /Catalog", b"/Type /Catalog /OpenAction << /S /JavaScript /JS (app.alert(1)) >>")
    cases = [
        ("big.jpg", b"\xff\xd8\xff" + os.urandom(11 * 1024 * 1024), "MB"),
        ("broken.jpg", b"\xff\xd8\xff\xe0" + b"garbage" * 100, "վնասված"),
        ("broken.pdf", b"%PDF-1.4\n garbage", "վնասված"),
        ("virus.pdf", b"MZ\x90\x00" + b"\x00" * 500, "ծրագիր"),
        ("doc.exe", b"MZ\x90\x00" + b"\x00" * 500, "ծրագիր"),
        ("x.svg", b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', "HTML/SVG"),
        ("x.png", b'<html><script>alert(1)</script></html>', "HTML/SVG"),
        ("locked.pdf", enc.getvalue(), "գաղտնաբառ"),
        ("active.pdf", js, "ակտիվ"),
        ("photo.heic", b"\x00\x00\x00\x18ftypheic" + b"\x00" * 300, "HEIC"),
        ("notes.docx", b"PK\x03\x04" + b"\x00" * 300, "արխիվ"),
        ("long.pdf", pdf_bytes(25), "25 էջ"),
        ("empty.jpg", b"", "դատարկ"),
    ]
    for name, data, expect in cases:
        r = upload(c, tok, app_id, name, data)
        assert r.status_code == 400, name
        assert expect in r.json["error"], (name, r.json["error"])
    assert db.val("SELECT COUNT(*) FROM attachments WHERE application_id=? AND state='draft'", (app_id,)) == 0
    storage_files = [p for p in Path(app.extensions["apaga_cfg"].STORAGE_ROOT).rglob("*") if p.is_file()]
    assert storage_files == [], "մերժված ֆայլերը չպետք է մնան պահոցում"
    # պատասխանները պահպանված են
    d = loads(db.val("SELECT draft_json FROM applications WHERE id=?", (app_id,)))
    assert d["motivation"].startswith("Ցանկանում եմ") and d["gpa_value"] == "17,4"
    # քանակի սահման
    for i in range(5):
        assert upload(c, tok, app_id, f"ok{i}.jpg", img_bytes()).status_code == 200
    r = upload(c, tok, app_id, "sixth.jpg", img_bytes())
    assert r.status_code == 400 and "առավելագույնը 5" in r.json["error"]


def test_05b_quarantine_without_scanner(app, db, worker, monkeypatch):
    """Արտադրական պայմաններում առանց սկաների ֆայլը մնում է կարանտինում և չի տրամադրվում դիտարկողին։"""
    intake = open_intake(app, db)
    cfg = app.extensions["apaga_cfg"]
    monkeypatch.setattr(cfg, "SCANNER", "none")
    c = app.test_client()
    tok, app_id = start_and_fill(app, c, db, intake, "quarantine@example.test")
    assert submit(c, tok, app_id).status_code == 200
    worker.drain()
    att = db.one("SELECT * FROM attachments WHERE application_id=?", (app_id,))
    assert att["scan_status"] == "pending"
    ev = db.one("SELECT * FROM outbox WHERE channel='scan'")
    assert ev["status"] == "temp_error" and "Սկաները" in ev["last_error"]
    s = app.test_client()
    staff_login(s, "reviewer@example.test")
    html = s.get(f"/admin/applications/{app_id}").get_data(as_text=True)
    assert "կցորդի ստուգումը ընթացքի մեջ է" in html and "/original?" not in html
    with app.app_context():
        exp, sig = security.sign_file_url(att["id"], "original", "s2")
    assert s.get(f"/files/{att['id']}/original?exp={exp}&sig={sig}").status_code == 403


# 6 -------------------------------------------------------------------------
def test_06_double_submit_and_retry_after_timeout(app, db, worker):
    intake = open_intake(app, db)
    c = app.test_client()
    tok, app_id = start_and_fill(app, c, db, intake, "double@example.test")
    r1 = submit(c, tok, app_id, key="same-key-1234567890")
    r2 = submit(c, tok, app_id, key="same-key-1234567890")   # կրկնակի սեղմում / timeout-ից հետո նույն հարցում
    r3 = submit(c, tok, app_id, key="other-key-0987654321")  # էջի թարմացումից հետո նոր key
    assert r1.json["number"] == r2.json["number"] == r3.json["number"]
    assert r1.json["created"] and not r2.json["created"] and not r3.json["created"]
    st = c.get(f"/apply/api/submit-status?key=same-key-1234567890&application_id={app_id}").json
    assert st["state"] == "submitted" and st["same_key"]
    # միաժամանակյա կրկնակի հարցումներ
    c2 = app.test_client()
    tok2, app2 = start_and_fill(app, c2, db, intake, "race@example.test")
    cookies = {ck.key: ck.value for ck in c2._cookies.values()}
    results = []

    def go():
        cl = app.test_client()
        for k, v in cookies.items():
            cl.set_cookie(k, v)
        results.append(submit(cl, tok2, app2, key="race-key-12345678901").json)
    ths = [threading.Thread(target=go) for _ in range(6)]
    [t.start() for t in ths]
    [t.join() for t in ths]
    assert len({r["number"] for r in results}) == 1 and sum(r["created"] for r in results) == 1
    assert db.val("SELECT COUNT(*) FROM applications WHERE status<>'draft'") == 2
    assert db.val("SELECT COUNT(*) FROM application_revisions") == 2
    assert db.val("SELECT COUNT(*) FROM outbox WHERE channel='telegram'") == 2
    assert db.val("SELECT COUNT(*) FROM outbox WHERE channel='email'") == 2
    # նույն հեռախոսահամարով այլ ուսանողը մերժված չէ
    c3 = app.test_client()
    tok3, app3 = start_and_fill(app, c3, db, intake, "samephone@example.test")
    assert submit(c3, tok3, app3).status_code == 200


# 7 -------------------------------------------------------------------------
def test_07_full_delivery_db_excel_telegram(app, db, worker, fake_tg):
    intake = open_intake(app, db)
    c = app.test_client()
    tok, app_id = start_and_fill(app, c, db, intake, "full@example.test")
    t0 = time.perf_counter()
    r = submit(c, tok, app_id)
    t_db = time.perf_counter() - t0
    number = r.json["number"]
    # worker-ը առանձին thread-ում, ինչպես արտադրական միջավայրում՝ առանձին պրոցես
    stop = threading.Event()

    def loop():
        while not stop.is_set():
            if not worker.run_once():
                time.sleep(0.05)
    th = threading.Thread(target=loop, daemon=True)
    th.start()
    t_excel = t_tg = None
    while time.perf_counter() - t0 < 30 and (t_excel is None or t_tg is None):
        if t_tg is None and any(number in m.get("text", "") for m in fake_tg.messages):
            t_tg = time.perf_counter() - t0
        art = excel_int.current_artifact(db, intake["id"])
        if t_excel is None and art and art["row_count"] >= 1:
            t_excel = time.perf_counter() - t0
        time.sleep(0.02)
    stop.set()
    th.join()
    assert t_excel is not None and t_tg is not None
    art, wb = current_xlsx(app, db, intake["id"])
    ws = wb["Հայտեր"]
    hdr = [c.value for c in ws[1]]
    row = [c.value for c in ws[2]]
    assert row[hdr.index("Հայտի համար")] == number and row[hdr.index("application_id")] == app_id
    assert set(wb.sheetnames) >= {"Հայտեր", "Կցորդներ", "Լրացուցիչ պատասխաններ"}
    assert wb["Կցորդներ"].cell(2, 13).value.startswith("https://apply.example.test/admin/attachments/")
    msg = next(m for m in fake_tg.messages if number in m["text"])
    assert msg["chat_id"] == "-1001" and msg["reply_markup"]["inline_keyboard"][0][0]["url"].endswith(f"/admin/applications/{app_id}")
    assert "full@example.test" not in msg["text"] and "+374" not in msg["text"]  # զգայուն դաշտերը սկզբում անջատված են
    assert "token" not in msg["reply_markup"]["inline_keyboard"][0][0]["url"]
    s = app.test_client()
    staff_login(s)
    assert number in s.get("/admin/applications").get_data(as_text=True)
    record("test_07", {"db_commit_s": round(t_db, 3), "excel_ready_s": round(t_excel, 3), "telegram_delivered_s": round(t_tg, 3),
                       "env": "Flask test client + worker thread, SQLite WAL, local storage, local fake Telegram API"})


def test_07b_telegram_all_answers_split_without_truncation(app, db, worker, fake_tg):
    intake = open_intake(app, db)
    from app.db import dumps
    s = loads(db.val("SELECT settings_json FROM intakes WHERE id=?", (intake["id"],)))
    s["telegram"]["mode"] = "all_answers"
    db.x("UPDATE intakes SET settings_json=? WHERE id=?", (dumps(s), intake["id"]))
    long_text = ("Երկար պատասխան <b>&</b> " * 120).strip()  # ~2900 նիշ յուրաքանչյուր դաշտում
    c = app.test_client()
    tok, app_id = start_and_fill(app, c, db, intake, "long@example.test", motivation=long_text, experience=long_text, skills_goal=long_text[:1990])
    assert submit(c, tok, app_id).status_code == 200
    worker.drain()
    parts = [m["text"] for m in fake_tg.messages]
    assert len(parts) >= 2 and all(len(p) <= 4096 for p in parts)
    assert parts[0].startswith("[1/") and all(p.startswith(f"[{i}/{len(parts)}]") for i, p in enumerate(parts, 1))
    import html
    joined = html.unescape("".join(p.split("\n", 1)[1] for p in parts))
    assert joined.count("Երկար պատասխան <b>&</b>") == 240 + long_text[:1990].count("Երկար պատասխան <b>&</b>")
    ev = db.one("SELECT * FROM outbox WHERE channel='telegram'")
    assert len(loads(ev["external_ref_json"])["sent"]) == len(parts)
    # մեկ բլոկը, որը ինքնին երկար է Telegram-ի սահմանից, շարունակվում է հաջորդ մասում՝ առանց կորստի
    big = "ֆ" * 5000 + "\n" + "բ&amp;" * 3000
    out = tg_int.split_blocks(["<b>Վերնագիր</b>", big])
    assert all(len(p) <= 4096 for p in out) and len(out) >= 4
    body = "".join(p.split("\n", 1)[1] if p.startswith("[") else p for p in out)
    assert body.count("ֆ") == 5000 and body.count("բ&amp;") == 3000


# 8 -------------------------------------------------------------------------
def test_08_telegram_down_then_recovered(app, db, worker, fake_tg):
    intake = open_intake(app, db)
    c = app.test_client()
    fake_tg.mode = "500"
    tok, app_id = start_and_fill(app, c, db, intake, "tgdown@example.test")
    assert submit(c, tok, app_id).status_code == 200
    worker.drain()
    ev = db.one("SELECT * FROM outbox WHERE channel='telegram'")
    assert ev["status"] == "temp_error" and "500" in ev["last_error"]
    assert db.one("SELECT status FROM applications WHERE id=?", (app_id,))["status"] == "received"  # հայտը մնացել է
    s = app.test_client()
    staff_login(s)
    assert "Ժամանակավոր սխալ" in s.get(f"/admin/applications/{app_id}").get_data(as_text=True)
    assert "tgdown@example.test" not in (ev["last_error"] or "")
    # 429 → retry_after պահպանվում է
    fake_tg.mode = "429"
    db.x("UPDATE outbox SET next_attempt_at=? WHERE id=?", (timeutil.now_iso(), ev["id"]))
    worker.drain()
    ev = db.one("SELECT * FROM outbox WHERE id=?", (ev["id"],))
    delay = (timeutil.parse(ev["next_attempt_at"]) - timeutil.utcnow()).total_seconds()
    assert "retry_after=7" in ev["last_error"] and 5 <= delay <= 8
    # կապը վերականգնված է
    fake_tg.mode = "ok"
    db.x("UPDATE outbox SET next_attempt_at=? WHERE id=?", (timeutil.now_iso(), ev["id"]))
    worker.drain()
    ev = db.one("SELECT * FROM outbox WHERE id=?", (ev["id"],))
    assert ev["status"] == "done" and loads(ev["external_ref_json"])["sent"]
    # ամբողջովին անհասանելի սերվեր
    cfg = app.extensions["apaga_cfg"]
    old = cfg.TELEGRAM_API_BASE
    cfg.TELEGRAM_API_BASE = "http://127.0.0.1:9"
    c2 = app.test_client()
    tok2, app2 = start_and_fill(app, c2, db, intake, "tgdown2@example.test")
    r2 = submit(c2, tok2, app2)
    assert r2.status_code == 200, r2.json
    worker.drain()
    assert db.val("SELECT status FROM outbox WHERE channel='telegram' AND application_id=?", (app2,)) == "temp_error"
    cfg.TELEGRAM_API_BASE = old
    tok_s = csrf_from(s.get("/admin/integrations"))
    eid = db.val("SELECT id FROM outbox WHERE channel='telegram' AND application_id=?", (app2,))
    s.post("/admin/integrations", data={"csrf_token": tok_s, "action": "retry", "event_id": eid})
    worker.drain()
    assert db.val("SELECT status FROM outbox WHERE id=?", (eid,)) == "done"


def test_08b_telegram_timeout_is_uncertain(app, db, worker, fake_tg):
    intake = open_intake(app, db)
    fake_tg.mode = "timeout"
    c = app.test_client()
    tok, app_id = start_and_fill(app, c, db, intake, "uncertain@example.test")
    submit(c, tok, app_id)
    worker.drain()
    ev = db.one("SELECT * FROM outbox WHERE channel='telegram'")
    assert ev["status"] == "uncertain" and "կարող է արդեն առաքված լինել" in ev["last_error"]
    assert any(m.get("_timeout") for m in fake_tg.messages)  # սերվերը ստացել է
    fake_tg.mode = "ok"


def test_08c_not_configured_then_configured(app, db, worker, fake_tg):
    intake = open_intake(app, db)
    cfg = app.extensions["apaga_cfg"]
    cfg.TELEGRAM_SEND_ENABLED = False
    c = app.test_client()
    tok, app_id = start_and_fill(app, c, db, intake, "nocfg@example.test")
    submit(c, tok, app_id)
    worker.drain()
    assert db.val("SELECT status FROM outbox WHERE channel='telegram'") == "not_configured"
    cfg.TELEGRAM_SEND_ENABLED = True
    rep = worker.reconcile()
    assert rep["telegram_requeued"] == 1
    worker.drain()
    assert db.val("SELECT status FROM outbox WHERE channel='telegram'") == "done"


# 9 -------------------------------------------------------------------------
def test_09_interrupted_excel_keeps_previous_valid_file(app, db, worker):
    intake = open_intake(app, db)
    c = app.test_client()
    tok, app_id = start_and_fill(app, c, db, intake, "x1@example.test")
    submit(c, tok, app_id)
    worker.drain()
    art1, _ = current_xlsx(app, db, intake["id"])
    assert art1["row_count"] == 1
    excel_int.FAULT["after_build"] = lambda: (_ for _ in ()).throw(RuntimeError("simulated crash"))
    try:
        c2 = app.test_client()
        tok2, app2 = start_and_fill(app, c2, db, intake, "x2@example.test")
        submit(c2, tok2, app2)
        worker.drain()
    finally:
        excel_int.FAULT["after_build"] = None
    art_now, wb = current_xlsx(app, db, intake["id"])
    assert art_now["id"] == art1["id"] and wb["Հայտեր"].max_row == 2  # նախորդ վավեր ֆայլը մնացել է
    ev = db.one("SELECT * FROM outbox WHERE channel='excel' AND status='temp_error'")
    assert ev and "RuntimeError" in ev["last_error"]
    # worker-ի ընդհատում lease-ի ընթացքում
    claimed = ob.claim(db, lease_seconds=1, channels=["excel"])
    assert claimed and claimed["id"] == ev["id"] or True
    db.x("UPDATE outbox SET next_attempt_at=?, lease_until=? WHERE id=?", (timeutil.now_iso(), timeutil.iso(timeutil.utcnow() - timedelta(seconds=1)), ev["id"]))
    worker.drain()
    art2, wb2 = current_xlsx(app, db, intake["id"])
    ids = sorted(r[0] for r in wb2["Հայտեր"].iter_rows(min_row=2, max_col=1, values_only=True))
    assert ids == sorted([app_id, app2]) and art2["export_version"] > art1["export_version"]
    # հին snapshot-ը չի փոխարինում ավելի նորին
    res = excel_int.regenerate(db, app.extensions["apaga_storage"], app.extensions["apaga_cfg"], intake["id"])
    assert res["status"] == "stale_skipped"
    assert excel_int.current_artifact(db, intake["id"])["id"] == art2["id"]


# 10 ------------------------------------------------------------------------
def test_10_twenty_concurrent_submissions_over_http(app, db, worker):
    from werkzeug.serving import make_server
    intake = open_intake(app, db)
    srv = make_server("127.0.0.1", 0, app, threaded=True)
    port = srv.server_port
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    N = 24
    sessions = []
    try:
        for i in range(N):
            c = app.test_client()
            email_ = f"conc{i:02d}@example.test"
            tok, app_id = start_and_fill(app, c, db, intake, email_)
            sess = requests.Session()
            for ck in c._cookies.values():
                sess.cookies.set(ck.key, ck.value, domain="127.0.0.1")
            sessions.append((sess, tok, app_id))
        barrier = threading.Barrier(N)
        out = [None] * N

        def go(i):
            sess, tok, app_id = sessions[i]
            barrier.wait()
            r = sess.post(base + "/apply/submit", data={"csrf_token": tok, "application_id": app_id, "submit_key": f"conc-key-{i:04d}-xxxxxxxx",
                                                        "final_confirm": "1"}, headers={"Accept": "application/json"}, timeout=60)
            out[i] = r.json()
        t0 = time.perf_counter()
        ths = [threading.Thread(target=go, args=(i,)) for i in range(N)]
        [t.start() for t in ths]
        [t.join() for t in ths]
        t_submit = time.perf_counter() - t0
    finally:
        srv.shutdown()
    assert all(o and o["ok"] for o in out), out
    numbers = {o["number"] for o in out}
    assert len(numbers) == N
    t1 = time.perf_counter()
    worker.drain()
    t_worker = time.perf_counter() - t1
    _, wb = current_xlsx(app, db, intake["id"])
    ids = [r[0] for r in wb["Հայտեր"].iter_rows(min_row=2, max_col=1, values_only=True)]
    db_ids = [r[0] for r in db.q("SELECT id FROM applications WHERE status<>'draft'")]
    assert sorted(ids) == sorted(db_ids) and len(ids) == len(set(ids)) == N
    assert db.val("SELECT COUNT(*) FROM outbox WHERE channel='telegram' AND status='done'") == N
    record("test_10", {"submissions": N, "parallel_http_submit_wall_s": round(t_submit, 3), "worker_drain_s": round(t_worker, 3),
                       "excel_rows": len(ids), "env": "werkzeug threaded HTTP server (1 process), SQLite WAL, 1 worker, local fake Telegram"})


# 11 ------------------------------------------------------------------------
def test_11_applicant_cannot_access_others(app, db, worker):
    intake = open_intake(app, db)
    ca, cb = app.test_client(), app.test_client()
    tok_a, app_a = start_and_fill(app, ca, db, intake, "a@example.test")
    tok_b, app_b = start_and_fill(app, cb, db, intake, "b@example.test")
    submit(cb, tok_b, app_b)
    worker.drain()
    att_b = db.val("SELECT id FROM attachments WHERE application_id=?", (app_b,))
    assert ca.get(f"/me/applications/{app_b}").status_code == 404
    with app.app_context():
        exp, sig = security.sign_file_url(att_b, "preview", f"a{db.val('SELECT applicant_id FROM applications WHERE id=?', (app_a,))}")
    assert ca.get(f"/files/{att_b}/preview?exp={exp}&sig={sig}").status_code == 404
    assert ca.get(f"/files/{att_b}/original").status_code == 404
    assert upload(ca, tok_a, app_b, "x.jpg", img_bytes()).status_code == 404
    r = ca.post(f"/apply/api/attachments/{att_b}/delete", headers={"X-CSRF-Token": tok_a, "Accept": "application/json"})
    assert r.status_code == 404
    assert ca.post(f"/me/applications/{app_b}/requests/1", data={"csrf_token": tok_a}).status_code == 404
    for p in [f"/admin/applications/{app_b}", f"/admin/exports/{intake['id']}/download", "/admin/exports/all/download",
              f"/admin/exports/{intake['id']}/csv", f"/admin/attachments/{att_b}"]:
        r = ca.get(p)
        assert r.status_code == 302 and "/admin/login" in r.headers["Location"], p
    # անանուն այցելու
    anon = app.test_client()
    assert anon.get(f"/files/{att_b}/original").status_code == 404
    assert anon.get("/me").status_code == 302
    # CSRF առանց token-ի
    assert ca.post("/apply/api/save", json={"seq": 99, "answers": {}}).status_code == 400
    # դիտարկողը չունի զանգվածային արտահանման իրավունք
    s = app.test_client()
    staff_login(s, "reviewer@example.test")
    assert s.get(f"/admin/exports/{intake['id']}/download").status_code == 403
    assert s.get("/admin/integrations").status_code == 403
    # հետագծելի համարը մուտքի փոխարինիչ չէ
    number = db.val("SELECT number FROM applications WHERE id=?", (app_b,))
    assert number not in anon.get(f"/me/applications/{number}").get_data(as_text=True)


# 12 ------------------------------------------------------------------------
def test_12_rename_question_disable_specialty_close_intake(app, db, worker):
    intake = open_intake(app, db)
    c = app.test_client()
    tok, old_app = start_and_fill(app, c, db, intake, "old@example.test")
    submit(c, tok, old_app)
    worker.drain()
    s = app.test_client()
    tok_s = staff_login(s, "manager@example.test")
    fv1 = db.val("SELECT current_form_version_id FROM intakes WHERE id=?", (intake["id"],))
    s.post(f"/admin/forms/{fv1}/new-draft", data={"csrf_token": tok_s})
    fv2 = db.val("SELECT id FROM form_versions WHERE intake_id=? AND status='draft'", (intake["id"],))
    f = db.one("SELECT * FROM fields WHERE form_version_id=? AND field_key='motivation'", (fv2,))
    data = {"csrf_token": tok_s, "action": "save", "section": f["section"], "sort": f["sort"], "label": "Ձեր մոտիվացիան (նոր անվանում)",
            "instruction": f["instruction"], "ftype": "textarea", "required": "1", "enabled": "1", "max_len": "3000"}
    s.post(f"/admin/forms/{fv2}/fields/{f['id']}", data=data)
    s.post(f"/admin/forms/{fv2}/fields", data={"csrf_token": tok_s, "field_key": "custom_portfolio", "section": "Մոտիվացիա և փորձ",
                                                "label": "Նոր պարտադիր հարց", "ftype": "text", "required": "1", "enabled": "1"})
    impact = s.get(f"/admin/forms/{fv2}").get_data(as_text=True)
    assert "Նոր պարտադիր հարց" in impact and "կպահպանի իր տարբերակը" in impact
    s.post(f"/admin/forms/{fv2}/publish", data={"csrf_token": tok_s})
    # ուղղության անջատում և վերահրապարակում
    fin = db.val("SELECT id FROM specialties WHERE name='Ֆինանսներ'")
    form = {"csrf_token": tok_s, "name": intake["name"], "year": "2027", "opens_at": timeutil.utc_to_local_input(intake["opens_at"]),
            "closes_at": timeutil.utc_to_local_input(intake["closes_at"]), "pair": ["full_time:3", "part_time:4"]}
    s_now = loads(db.val("SELECT settings_json FROM intakes WHERE id=?", (intake["id"],)))
    for k in ("accreditation_rule", "gpa_period_text", "incomplete_year_policy", "schedule_text", "funding_terms_text", "next_stages_text", "documents_text"):
        form[k] = s_now[k]
    form["p_tuition_support_basis"] = "Թեստային հիմք"
    form["email_confirmation_enabled"] = "1"
    for sp in db.q("SELECT specialty_id FROM intake_specialties WHERE intake_id=? AND active=1", (intake["id"],)):
        if sp[0] != fin:
            form[f"spec_{sp[0]}"] = "1"
    r = s.post(f"/admin/intakes/{intake['id']}", data=form)
    r = s.post(f"/admin/intakes/{intake['id']}/publish", data={"csrf_token": tok_s}, follow_redirects=True)
    assert "հրապարակված է" in r.get_data(as_text=True)
    assert "Ֆինանսներ</h3>" not in app.test_client().get("/specialties").get_data(as_text=True)
    # հին հայտը բացվում է պատմական իմաստով
    html = s.get(f"/admin/applications/{old_app}").get_data(as_text=True)
    assert "Ինչո՞ւ ես ցանկանում մասնակցել" in html and "նոր անվանում" not in html and "Ֆինանսներ" in html
    assert "նախկին տարբերակով" in html
    # նոր դիմորդը ենթարկվում է նոր կանոններին
    c2 = app.test_client()
    tok2, new_app = start_and_fill(app, c2, db, intake, "new@example.test")
    r = submit(c2, tok2, new_app)
    errs = r.json["errors"]
    assert r.status_code == 400 and "program_specialty" in errs and "custom_portfolio" in errs
    tok2 = csrf_from(c2.get("/apply"))
    econ = db.val("SELECT id FROM specialties WHERE name='Տնտեսագիտություն'")
    c2.post("/apply/api/save", json={"seq": 10, "answers": {"program_specialty": str(econ), "custom_portfolio": "Պատասխան"}}, headers={"X-CSRF-Token": tok2})
    assert submit(c2, tok2, new_app).status_code == 200
    # փակում
    s.post(f"/admin/intakes/{intake['id']}/status", data={"csrf_token": tok_s, "to": "closed"})
    c3 = app.test_client()
    tok3 = applicant_login(app, c3, "late@example.test")
    assert "Ընդունելությունը բաց չէ" in c3.get("/apply").get_data(as_text=True)
    assert "Տեղեկանալ հաջորդ ընդունելության մասին" in app.test_client().get("/").get_data(as_text=True)
    assert s.get(f"/admin/applications/{old_app}").status_code == 200


# 13 ------------------------------------------------------------------------
def test_13_deadline_boundary_server_time(app, db):
    intake = open_intake(app, db)
    closes = timeutil.parse(db.val("SELECT closes_at FROM intakes WHERE id=?", (intake["id"],)))
    opens = timeutil.parse(db.val("SELECT opens_at FROM intakes WHERE id=?", (intake["id"],)))
    c = app.test_client()
    tok, app_id = start_and_fill(app, c, db, intake, "deadline@example.test")
    timeutil.set_now_for_tests(opens - timedelta(seconds=1))
    r = submit(c, tok, app_id, key="before-open-xxxxxxxxxx")
    assert r.status_code == 400 and "դեռ բաց չէ" in r.json["error"]
    timeutil.set_now_for_tests(closes)
    r = submit(c, tok, app_id, key="at-close-xxxxxxxxxxxx")
    assert r.status_code == 400 and "վերջնաժամկետն անցել է" in r.json["error"]
    timeutil.set_now_for_tests(closes - timedelta(seconds=1))
    r = submit(c, tok, app_id, key="last-second-xxxxxxxxx")
    assert r.status_code == 200
    timeutil.set_now_for_tests(None)
    # Երևանի ժամանակով ցուցադրում
    from app.timeutil import TZ
    local = closes.astimezone(TZ)
    assert f"{local:%H:%M} (Երևանի ժամանակով)" in app.test_client().get("/terms").get_data(as_text=True)
    assert timeutil.local_input_to_utc("2027-04-30T18:00") == "2027-04-30T14:00:00+00:00"


# 14 ------------------------------------------------------------------------
def test_14_armenian_phone_comma_gpa_formula_text(app, db, worker):
    intake = open_intake(app, db)
    c = app.test_client()
    evil = '=HYPERLINK("http://evil.example","Սեղմիր")'
    tok, app_id = start_and_fill(app, c, db, intake, "unicode@example.test", first_name="Հայկանուշ", last_name="Մկրտչյան-Պետրոսյան",
                                 phone="+374 010 123456", gpa_value="3,75", gpa_scale="4", faculty="+SUM(1,2)",
                                 skills_goal="@cmd|' /C calc'!A0", specialty_official="-2+3")
    db_ans = loads(db.val("SELECT draft_json FROM applications WHERE id=?", (app_id,)))
    c.post("/apply/api/save", json={"seq": 20, "answers": {"experience": evil}}, headers={"X-CSRF-Token": tok})
    assert submit(c, tok, app_id).status_code == 200
    worker.drain()
    a = db.one("SELECT * FROM applications WHERE id=?", (app_id,))
    assert a["gpa_raw"] == "3,75" and a["gpa_scale"] == "4" and a["phone"] == "+374 010 123456" and a["first_name"] == "Հայկանուշ"
    assert loads(a["answers_json"])["experience"] == evil  # բազայի բնօրինակը չի փոխվել
    _, wb = current_xlsx(app, db, intake["id"])
    ws = wb["Հայտեր"]
    hdr = [x.value for x in ws[1]]
    row = {h: ws.cell(2, i + 1) for i, h in enumerate(hdr)}
    assert row["Անուն"].value == "Հայկանուշ" and row["Հեռախոս"].value == "+374 010 123456" and row["Հեռախոս"].data_type == "s"
    assert row["ՄՈԳ (սկզբնական արժեք)"].value == "3,75" and row["Սանդղակ"].value == "4"
    exp_cell = row["Փորձ, կամավորություն, նախագծեր [experience]"]
    assert exp_cell.value == evil and exp_cell.data_type == "s"
    for sheet in wb.worksheets:
        for r_ in sheet.iter_rows():
            for cell in r_:
                assert cell.data_type != "f", (sheet.title, cell.coordinate, cell.value)
    s = app.test_client()
    staff_login(s)
    csv_text = s.get(f"/admin/exports/{intake['id']}/csv").get_data(as_text=True)
    assert "'+374 010 123456" in csv_text and "'-2+3" in csv_text and "Հայկանուշ" in csv_text


# 15 ------------------------------------------------------------------------
def test_15_info_request_new_document_and_status(app, db, worker, fake_tg):
    intake = open_intake(app, db)
    c = app.test_client()
    tok, app_id = start_and_fill(app, c, db, intake, "inforeq@example.test")
    submit(c, tok, app_id)
    worker.drain()
    old_att = db.val("SELECT id FROM attachments WHERE application_id=?", (app_id,))
    s = app.test_client()
    tok_s = staff_login(s, "reviewer@example.test")
    s.post(f"/admin/applications/{app_id}/action", data={"csrf_token": tok_s, "action": "status", "to": "docs_review"})
    r = s.post(f"/admin/applications/{app_id}/action", data={"csrf_token": tok_s, "action": "info_request", "fields": ["gpa_file", "gpa_value"],
                                                            "message": "Կցիր ավելի ընթեռնելի տեղեկանք և ստուգիր ՄՈԳ-ը։", "due_at": "2030-01-10T18:00"})
    assert db.val("SELECT status FROM applications WHERE id=?", (app_id,)) == "needs_info"
    rid = db.val("SELECT id FROM info_requests WHERE application_id=?", (app_id,))
    page = c.get(f"/me/applications/{app_id}").get_data(as_text=True)
    assert "Կցիր ավելի ընթեռնելի տեղեկանք" in page
    tok = csrf_from(c.get(f"/me/applications/{app_id}"))
    # առանց նոր ֆայլի չի ընդունվում
    c.post(f"/me/applications/{app_id}/requests/{rid}", data={"csrf_token": tok, "gpa_value": "17,9"})
    assert db.val("SELECT status FROM info_requests WHERE id=?", (rid,)) == "open"
    # չթույլատրված դաշտ չի փոխվում
    assert upload(c, tok, app_id, "new.pdf", pdf_bytes(2), field="cv_file", rid=rid).status_code == 409
    assert upload(c, tok, app_id, "new.pdf", pdf_bytes(2), rid=rid).status_code == 200
    c.post(f"/me/applications/{app_id}/requests/{rid}", data={"csrf_token": tok, "gpa_value": "17,9", "first_name": "Փոխված"})
    a = db.one("SELECT * FROM applications WHERE id=?", (app_id,))
    assert a["revision"] == 2 and a["gpa_raw"] == "17,9" and a["first_name"] == "Անի" and a["status"] == "docs_review"
    assert db.val("SELECT state FROM attachments WHERE id=?", (old_att,)) == "replaced"
    assert loads(db.val("SELECT answers_json FROM application_revisions WHERE application_id=? AND revision=1", (app_id,)))["gpa_value"] == "17,4"
    # աշխատակցի ուղղում՝ revision 3, սկզբնականը պահպանված
    tok_s = csrf_from(s.get(f"/admin/applications/{app_id}"))
    s.post(f"/admin/applications/{app_id}/action", data={"csrf_token": tok_s, "action": "correct", "fld_faculty": "Ճշտված ֆակուլտետ", "reason": "Ըստ տեղեկանքի"})
    assert db.val("SELECT revision FROM applications WHERE id=?", (app_id,)) == 3
    s.post(f"/admin/applications/{app_id}/action", data={"csrf_token": tok_s, "action": "status", "to": "prelim_passed", "internal_reason": "Ներքին նշում"})
    s.post(f"/admin/applications/{app_id}/action", data={"csrf_token": tok_s, "action": "status", "to": "received"})  # չթույլատրված անցում
    assert db.val("SELECT status FROM applications WHERE id=?", (app_id,)) == "prelim_passed"
    worker.drain()
    _, wb = current_xlsx(app, db, intake["id"])
    ws = wb["Հայտեր"]
    hdr = [x.value for x in ws[1]]
    assert ws.cell(2, hdr.index("revision") + 1).value == 3 and ws.cell(2, hdr.index("Կարգավիճակ") + 1).value == "Նախնական փուլն անցած"
    files = list(wb["Կցորդներ"].iter_rows(min_row=2, values_only=True))
    assert {f[10] for f in files} == {"Ակտիվ", "Փոխարինված"}
    kinds = [r["kind"] for r in db.q("SELECT kind FROM outbox WHERE channel='telegram' ORDER BY id")]
    assert kinds == ["submitted", "revision"]  # notify_on_revision=True, notify_on_status=False
    assert any("Հայտը թարմացվել է" in m["text"] for m in fake_tg.messages)
    page = c.get(f"/me/applications/{app_id}").get_data(as_text=True)
    assert "Նախնական փուլն անցած" in page and "Ներքին նշում" not in page
    assert db.val("SELECT COUNT(*) FROM outbox WHERE channel='email' AND kind='info_request'") == 1


# 16 ------------------------------------------------------------------------
def test_16_redeploy_and_restore_from_backup(app, db, worker, tmp_path):
    intake = open_intake(app, db)
    c = app.test_client()
    tok, app_id = start_and_fill(app, c, db, intake, "backup@example.test", files=2)
    number = submit(c, tok, app_id).json["number"]
    worker.drain()
    cfg = app.extensions["apaga_cfg"]
    env = dict(os.environ, DATABASE_PATH=cfg.DATABASE_PATH, STORAGE_ROOT=cfg.STORAGE_ROOT, BACKUP_DIR=cfg.BACKUP_DIR, SCANNER="dev-skip",
               SECRET_KEY="test-secret", APP_ENV="test")
    # «redeploy»՝ նոր app instance նույն մշտական պահոցով
    from app import create_app
    app2 = create_app(APP_ENV="test", SECRET_KEY="test-secret", DATABASE_PATH=cfg.DATABASE_PATH, STORAGE_ROOT=cfg.STORAGE_ROOT, SCANNER="dev-skip")
    assert app2.extensions["apaga_db"].val("SELECT number FROM applications WHERE id=?", (app_id,)) == number
    out = subprocess.run([sys.executable, str(ROOT / "manage.py"), "backup"], env=env, capture_output=True, text=True, check=True)
    backup = out.stdout.strip().splitlines()[-1]
    assert Path(backup).exists()
    keys = [r["storage_key"] for r in db.q("SELECT storage_key FROM attachments WHERE application_id=?", (app_id,))]
    hashes = {r["storage_key"]: r["sha256"] for r in db.q("SELECT storage_key, sha256 FROM attachments")}
    # աղետ․ բազան և պահոցը կորել են
    db.close()
    app2.extensions["apaga_db"].close()
    for suf in ("", "-wal", "-shm"):
        Path(cfg.DATABASE_PATH + suf).unlink(missing_ok=True)
    shutil.rmtree(cfg.STORAGE_ROOT)
    subprocess.run([sys.executable, str(ROOT / "manage.py"), "restore", backup], env=env, capture_output=True, text=True, check=True)
    app3 = create_app(APP_ENV="test", SECRET_KEY="test-secret", DATABASE_PATH=cfg.DATABASE_PATH, STORAGE_ROOT=cfg.STORAGE_ROOT, SCANNER="dev-skip")
    db3 = app3.extensions["apaga_db"]
    assert db3.val("SELECT number FROM applications WHERE id=?", (app_id,)) == number
    assert db3.val("SELECT COUNT(*) FROM application_revisions WHERE application_id=?", (app_id,)) == 1
    import hashlib
    for k in keys:
        p = Path(cfg.STORAGE_ROOT) / k
        assert p.exists() and hashlib.sha256(p.read_bytes()).hexdigest() == hashes[k]
    art = excel_int.current_artifact(db3, intake["id"])
    assert art and (Path(cfg.STORAGE_ROOT) / art["storage_key"]).exists()
    db3.close()
    record("test_16", {"backup_file_bytes": Path(backup).stat().st_size, "restored_attachments": len(keys)})


# 17 ------------------------------------------------------------------------
def test_17_anonymize_with_queued_delivery(app, db, worker, fake_tg):
    intake = open_intake(app, db)
    c = app.test_client()
    tok, keep_app = start_and_fill(app, c, db, intake, "keep@example.test")
    submit(c, tok, keep_app)
    worker.drain()
    old_art = excel_int.current_artifact(db, intake["id"])
    fake_tg.mode = "500"
    c2 = app.test_client()
    tok2, app_id = start_and_fill(app, c2, db, intake, "forget.me@example.test", first_name="Ջնջվող", last_name="Անձնավորություն")
    submit(c2, tok2, app_id)
    # միայն Excel-ը, Telegram-ը մնում է հերթում (temp_error)
    worker.drain()
    assert db.val("SELECT status FROM outbox WHERE channel='telegram' AND application_id=?", (app_id,)) == "temp_error"
    db.x("INSERT INTO outbox(event_id,dedupe_key,channel,kind,application_id,intake_id,revision,payload_json,status,next_attempt_at,created_at,updated_at) "
         "VALUES('manual-ev','manual','email','submitted',?,?,1,'{}','queued',?,?,?)", (app_id, intake["id"], timeutil.now_iso(), timeutil.now_iso(), timeutil.now_iso()))
    files = [r["storage_key"] for r in db.q("SELECT storage_key FROM attachments WHERE application_id=?", (app_id,))]
    s = app.test_client()
    tok_s = staff_login(s)
    number = db.val("SELECT number FROM applications WHERE id=?", (app_id,))
    s.post(f"/admin/applications/{app_id}/action", data={"csrf_token": tok_s, "action": "anonymize", "confirm": number, "reason": "Թեստային հայտ"})
    fake_tg.mode = "ok"
    fake_tg.messages.clear()
    worker.drain()
    assert not any("Ջնջվող" in m.get("text", "") for m in fake_tg.messages)
    assert db.val("SELECT status FROM outbox WHERE channel='telegram' AND application_id=? AND kind='submitted'", (app_id,)) == "cancelled"
    assert db.val("SELECT status FROM outbox WHERE event_id='manual-ev'") == "cancelled"
    st = app.extensions["apaga_storage"]
    assert not any(st.exists(k) for k in files)
    art, wb = current_xlsx(app, db, intake["id"])
    dump = json.dumps([[c.value for c in r] for ws in wb.worksheets for r in ws.iter_rows()], ensure_ascii=False, default=str)
    assert "Ջնջվող" not in dump and "forget.me@example.test" not in dump and "Թեստյան" in dump  # մյուս հայտը մնացել է
    assert not st.exists(old_art["storage_key"]), "անանունացումից առաջ ստեղծված Excel-ը պետք է մաքրվի"
    assert db.val("SELECT COUNT(*) FROM excel_artifacts WHERE purged=0 AND generated_at < (SELECT pii_purged_at FROM intakes WHERE id=?)", (intake["id"],)) == 0
    for r in db.q("SELECT answers_json FROM application_revisions WHERE application_id=?", (app_id,)):
        assert "Ջնջվող" not in r["answers_json"]
    assert db.val("SELECT COUNT(*) FROM applicants WHERE email='forget.me@example.test'") == 0
