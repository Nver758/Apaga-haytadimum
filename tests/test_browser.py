"""Հիմնական ճանապարհի browser փորձարկում (Chrome, 360px լայնությամբ հեռախոս + ադմին համակարգիչ)։
Ստուգում է JavaScript-ը, CSP-ի հետ համատեղելիությունը, ավտոմատ պահպանումը, վերբեռնումը և ուղարկումը։"""
import os
import re
import shutil
import threading
import time
from pathlib import Path

import pytest

from conftest import ROOT, img_bytes, latest_code, open_intake, pdf_bytes

pw = pytest.importorskip("playwright.sync_api")
CHROME = shutil.which("google-chrome") or shutil.which("chromium")
SHOTS = ROOT / "docs" / "screenshots"


@pytest.fixture
def server(app):
    from werkzeug.serving import make_server
    srv = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.mark.skipif(not CHROME, reason="Chrome չկա")
def test_mobile_applicant_path_and_admin_publishes_specialty(app, db, worker, server, tmp_path):
    SHOTS.mkdir(parents=True, exist_ok=True)
    intake = open_intake(app, db)
    jpg = tmp_path / "mog-photo.jpg"
    jpg.write_bytes(img_bytes())
    pdf = tmp_path / "mog-tegekanq.pdf"
    pdf.write_bytes(pdf_bytes(3))
    console_errors = []
    timings = {}
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
        # ---------- ադմին՝ համակարգչով ավելացնում և հրապարակում է ուղղություն ----------
        admin = browser.new_page(viewport={"width": 1280, "height": 900})
        admin.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
        admin.goto(server + "/admin/login")
        admin.fill("#e", "manager@example.test")
        admin.fill("#p", "Test-Admin-Pass-123")
        admin.click("button[type=submit]")
        admin.goto(server + "/admin/specialties")
        admin.fill("#n", "Ռոբոտաշինություն (թեստ)")
        admin.fill("#d", "Թեստային նոր ուղղություն")
        admin.select_option("#ii", str(intake["id"]))
        admin.locator("form.card").first.locator("button[type=submit]").click()
        admin.wait_for_url(re.compile(r"/admin/intakes/\d+"))
        assert admin.locator("text=Կավելանան ուղղություններ").count() == 1
        admin.screenshot(path=str(SHOTS / "admin-intake-publish.png"), full_page=False)
        with admin.expect_navigation():
            admin.click("button:has-text('Հրապարակել կանոնները')")
        assert "հրապարակված է" in admin.content(), admin.locator(".flash").inner_text()

        # ---------- ուսանող՝ 360px հեռախոս ----------
        ctx = browser.new_context(viewport={"width": 360, "height": 740}, is_mobile=True, has_touch=True, device_scale_factor=2)
        m = ctx.new_page()
        m.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        m.goto(server + "/")
        m.screenshot(path=str(SHOTS / "mobile-home.png"), full_page=True)
        assert m.evaluate("document.documentElement.scrollWidth") <= 360, "հորիզոնական ոլորում 360px-ում"
        m.goto(server + "/specialties")
        assert m.locator("text=Ռոբոտաշինություն (թեստ)").count() == 1
        m.click("text=Դիմել ծրագրին >> nth=0") if m.locator("text=Դիմել ծրագրին").count() else m.goto(server + "/apply")
        m.wait_for_url(re.compile(r"/login"))
        m.fill("#email", "mobile.student@example.test")
        m.check("input[name=notice_ack]")
        m.click("button[type=submit]")
        m.wait_for_url(re.compile(r"/login/verify"))
        m.fill("#code", latest_code(app, "mobile.student@example.test"))
        m.click("button[type=submit]")
        m.wait_for_url(re.compile(r"/apply"))
        # քայլ 1
        m.fill("#f-first_name", "Մարիամ")
        m.fill("#f-last_name", "Փորձնական")
        m.fill("#f-phone", "+374 99 000000")
        m.locator("#save-state[data-s=saved]").wait_for(timeout=10000)
        m.screenshot(path=str(SHOTS / "mobile-apply-step1.png"), full_page=True)
        m.click("fieldset:not(.hidden) [data-next]")
        # քայլ 2
        m.select_option("#f-university", label="Իմ բուհը ցանկում չէ")
        m.fill("#f-university-other", "Թեստային համալսարան")
        m.fill("#f-specialty_official", "Մեխատրոնիկա")
        m.select_option("#f-program_specialty", label="Ռոբոտաշինություն (թեստ)")
        m.select_option("#f-study_form", "part_time")
        m.select_option("#f-course", "4")
        m.click("fieldset:not(.hidden) [data-next]")
        # քայլ 3՝ ՄՈԳ և ֆայլեր
        m.fill("#f-gpa_value", "8,6")
        m.select_option("#f-gpa_scale", "10")
        m.fill("#f-gpa_period", "2023–2027")
        t0 = time.perf_counter()
        m.set_input_files("#f-gpa_file", [str(jpg), str(pdf)])
        m.locator("[data-list=gpa_file] li img").nth(1).wait_for(timeout=15000)
        timings["upload_2_files_s"] = round(time.perf_counter() - t0, 3)
        m.screenshot(path=str(SHOTS / "mobile-apply-gpa.png"), full_page=True)
        # սխալ ձևաչափ
        bad = tmp_path / "photo.heic"
        bad.write_bytes(b"\x00\x00\x00\x18ftypheic" + b"\x00" * 100)
        m.set_input_files("#f-gpa_file", str(bad))
        m.wait_for_function("document.getElementById('err-gpa_file').textContent.includes('HEIC')")
        m.click("fieldset:not(.hidden) [data-next]")
        # քայլ 4
        m.fill("#f-motivation", "Ցանկանում եմ ռոբոտաշինության ոլորտում գործնական փորձ ձեռք բերել և աշխատել իրական նախագծերի վրա։")
        m.fill("#f-skills_goal", "Սենսորների ծրագրավորում")
        m.select_option("#f-availability", "partly")
        assert m.locator("#w-availability_note").is_visible()  # պայմանական դաշտ
        m.fill("#f-availability_note", "Շաբաթ օրերին աշխատում եմ")
        m.click("fieldset:not(.hidden) [data-next]")
        m.check("#f-confirm_accuracy")
        m.check("#f-consent_processing")
        m.locator("#save-state[data-s=saved]").wait_for(timeout=10000)
        # էջի թարմացում՝ սևագիրը սերվերից
        m.reload()
        m.goto(server + "/apply#step-1")
        assert m.input_value("#f-university-other") == "Թեստային համալսարան"
        m.click("text=Ստուգել ամբողջ հայտը") if m.locator("text=Ստուգել ամբողջ հայտը").is_visible() else m.goto(server + "/apply/review")
        m.wait_for_url(re.compile(r"/apply/review"))
        assert m.locator("#err-summary").count() == 0, m.locator("#err-summary").inner_text()
        m.screenshot(path=str(SHOTS / "mobile-review.png"), full_page=True)
        m.check("input[name=final_confirm]")
        t0 = time.perf_counter()
        m.click("text=Ուղարկել հայտը")
        m.wait_for_url(re.compile(r"/me/applications/\d+\?submitted=1"))
        timings["submit_to_confirmation_s"] = round(time.perf_counter() - t0, 3)
        number = re.search(r"APAGA-2027-\d{6}", m.content()).group(0)
        m.screenshot(path=str(SHOTS / "mobile-submitted.png"), full_page=True)
        # կրկնակի ուղարկում հետ գնալով
        m.go_back()
        m.goto(server + "/apply")
        assert "/me/applications/" in m.url
        worker.drain()
        # ---------- ադմինը տեսնում է հայտը ----------
        admin.goto(server + "/admin/applications")
        admin.click(f"text={number}")
        admin.screenshot(path=str(SHOTS / "admin-application.png"), full_page=True)
        assert admin.locator("text=Մեխատրոնիկա").count() >= 1 and admin.locator("text=Ռոբոտաշինություն (թեստ)").count() >= 1
        assert admin.locator("a:has-text('Ներբեռնել բնօրինակը')").count() == 2
        with admin.expect_download() as d:
            admin.goto(server + f"/admin/exports")
            admin.click(f"a[href='/admin/exports/{intake['id']}/download']")
        path = str(tmp_path / d.value.suggested_filename)
        d.value.save_as(path)
        assert path.endswith(".xlsx")
        from openpyxl import load_workbook
        wb = load_workbook(path)
        assert any(number == r[2] for r in wb["Հայտեր"].iter_rows(min_row=2, values_only=True))
        browser.close()
    assert not [e for e in console_errors if "Content Security Policy" in e or "Uncaught" in e], console_errors
    a = db.one("SELECT * FROM applications WHERE number=?", (number,))
    assert a["study_form"] == "part_time" and a["course"] == 4 and a["gpa_raw"] == "8,6"
    assert db.val("SELECT COUNT(*) FROM applications WHERE applicant_id=?", (a["applicant_id"],)) == 1
    import json
    res = ROOT / "tests" / "_measurements.json"
    data = json.loads(res.read_text()) if res.exists() else {}
    data["browser"] = dict(timings, env="Chrome headless, 360x740 mobile viewport, local werkzeug server")
    res.write_text(json.dumps(data, ensure_ascii=False, indent=2))
