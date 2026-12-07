"""Փորձարկումների ընդհանուր միջավայր։ Բոլոր տվյալները հորինված են։"""
import email
import email.policy
import io
import json
import re
import sys
import threading
import time
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import create_app  # noqa: E402
from app import timeutil  # noqa: E402
from app.seed import seed  # noqa: E402
from app.security import hash_password  # noqa: E402
from app.timeutil import iso, local_input_to_utc, now_iso, utcnow  # noqa: E402

ADMIN_PW = "Test-Admin-Pass-123"


# ---------------- կեղծ Telegram Bot API ----------------

class FakeTelegram:
    def __init__(self):
        self.mode = "ok"          # ok | 500 | 429 | timeout | 400
        self.messages = []
        self.deleted = []
        self.next_id = 100
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(n) or b"{}")
                method = self.path.rsplit("/", 1)[-1]
                if fake.mode == "timeout":
                    fake.messages.append(dict(body, _timeout=True))
                    time.sleep(1.5)
                if fake.mode == "500":
                    return self._send(500, {"ok": False, "description": "Internal"})
                if fake.mode == "429":
                    return self._send(429, {"ok": False, "description": "Too Many Requests", "parameters": {"retry_after": 7}})
                if fake.mode == "400":
                    return self._send(400, {"ok": False, "description": "Bad Request: chat not found"})
                if method == "deleteMessage":
                    fake.deleted.append(body)
                    return self._send(200, {"ok": True, "result": True})
                fake.next_id += 1
                if fake.mode != "timeout":
                    fake.messages.append(body)
                return self._send(200, {"ok": True, "result": {"message_id": fake.next_id}})

            def _send(self, code, obj):
                data = json.dumps(obj).encode()
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()


@pytest.fixture(scope="session")
def fake_tg():
    t = FakeTelegram()
    yield t
    t.stop()


@pytest.fixture
def app(tmp_path, fake_tg, monkeypatch):
    fake_tg.mode = "ok"
    fake_tg.messages.clear()
    for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_IDS"):
        monkeypatch.delenv(k, raising=False)
    a = create_app(APP_ENV="test", SECRET_KEY="test-secret", DATABASE_PATH=str(tmp_path / "db.sqlite3"),
                   STORAGE_ROOT=str(tmp_path / "storage"), EMAIL_BACKEND="file", EMAIL_FILE_DIR=str(tmp_path / "mail"),
                   BACKUP_DIR=str(tmp_path / "backups"), SCANNER="dev-skip", TELEGRAM_BOT_TOKEN="TEST:token",
                   TELEGRAM_CHAT_IDS=["-1001"], TELEGRAM_API_BASE=fake_tg.url, TELEGRAM_SEND_ENABLED=True,
                   TELEGRAM_TIMEOUT=0.5, PUBLIC_BASE_URL="https://apply.example.test")
    a.config["TESTING"] = True
    db = a.extensions["apaga_db"]
    seed(db, (ROOT / "docs/policy_draft.md").read_text(), (ROOT / "docs/terms_draft.md").read_text())
    db.set_setting("otp", {"ttl_minutes": 10, "max_attempts": 5, "resend_cooldown_seconds": 0, "max_sends_per_hour": 50, "max_sends_per_ip_hour": 5000})
    for email_, role in (("admin@example.test", "admin"), ("reviewer@example.test", "reviewer"), ("manager@example.test", "manager")):
        db.x("INSERT INTO staff(email,name,password_hash,role,created_at) VALUES(?,?,?,?,?)",
             (email_, role.title(), hash_password(ADMIN_PW), role, now_iso()))
    yield a
    timeutil.set_now_for_tests(None)
    db.close()


@pytest.fixture
def db(app):
    return app.extensions["apaga_db"]


@pytest.fixture
def worker(app):
    from app.worker import Worker
    return Worker(app.extensions["apaga_db"], app.extensions["apaga_storage"], app.extensions["apaga_cfg"])


# ---------------- օգնականներ ----------------

def csrf_from(resp):
    m = re.search(r'name="csrf-token" content="([^"]+)"', resp.get_data(as_text=True))
    return m.group(1) if m else None


def staff_login(client, email_="admin@example.test"):
    r = client.get("/admin/login")
    tok = csrf_from(r)
    r = client.post("/admin/login", data={"email": email_, "password": ADMIN_PW, "csrf_token": tok})
    assert r.status_code == 302, r.get_data(as_text=True)[:500]
    return csrf_from(client.get("/admin/"))


def latest_code(app, email_):
    d = Path(app.extensions["apaga_cfg"].EMAIL_FILE_DIR)
    for f in sorted(d.glob("*.eml"), key=lambda p: p.stat().st_mtime, reverse=True):
        msg = email.message_from_bytes(f.read_bytes(), policy=email.policy.default)
        if msg["To"] == email_ and "կոդ" in msg["Subject"]:
            return re.search(r"(\d{6})", msg.get_content()).group(1)
    raise AssertionError("OTP նամակ չի գտնվել")


def applicant_login(app, client, email_):
    r = client.get("/login")
    tok = csrf_from(r)
    r = client.post("/login", data={"email": email_, "notice_ack": "1", "csrf_token": tok})
    assert r.status_code == 302, r.get_data(as_text=True)[:800]
    code = latest_code(app, email_)
    tok = csrf_from(client.get(r.headers["Location"]))
    r = client.post("/login/verify", data={"email": email_, "code": code, "csrf_token": tok})
    assert r.status_code == 302
    return csrf_from(client.get("/me"))


def open_intake(app, db, specialty_names=("Ֆինանսներ", "Տնտեսագիտություն", "Հոգեբանություն"), hours_open=24):
    """Կարգավորում և հրապարակում է 2027 ընդունելությունը որպես բաց (միայն փորձարկման համար)։"""
    from app.db import dumps, loads
    intake = db.one("SELECT * FROM intakes ORDER BY id LIMIT 1")
    s = loads(intake["settings_json"])
    s.update(accreditation_rule="Հավատարմագրված բուհ (թեստային կարգավորում)", gpa_period_text="1-ին կուրսից մինչև դիմելու պահը (թեստ)",
             incomplete_year_policy="accept_available", schedule_text="Թեստային գրաֆիկ", funding_terms_text="Թեստային պայմաններ",
             next_stages_text="Թեստային հաջորդ փուլ")
    s["program"]["tuition_support_basis"] = "Թեստային հիմք"
    s["readiness_ack"] = {"threshold": True, "storage": True, "email": True, "telegram": True}
    now = utcnow()
    db.x("UPDATE intakes SET settings_json=?, opens_at=?, closes_at=? WHERE id=?",
         (dumps(s), iso(now - timedelta(hours=1)), iso(now + timedelta(hours=hours_open)), intake["id"]))
    db.set_setting("retention", {"drafts_days": 365, "rejected_days": 365, "accepted_days": 1095, "files_days": 365, "backups_days": 30, "decided": True})
    for n in specialty_names:
        sid = db.val("SELECT id FROM specialties WHERE name=?", (n,))
        db.x("UPDATE specialties SET status='published' WHERE id=?", (sid,))
        db.x("UPDATE intake_specialties SET active=1 WHERE intake_id=? AND specialty_id=?", (intake["id"], sid))
    c = app.test_client()
    tok = staff_login(c, "manager@example.test")
    fv = db.val("SELECT id FROM form_versions WHERE intake_id=? AND status='draft'", (intake["id"],))
    if fv:
        r = c.post(f"/admin/forms/{fv}/publish", data={"csrf_token": tok})
        assert r.status_code == 302
    r = c.post(f"/admin/intakes/{intake['id']}/publish", data={"csrf_token": tok}, follow_redirects=True)
    assert "հրապարակված է" in r.get_data(as_text=True), r.get_data(as_text=True)[:3000]
    return db.one("SELECT * FROM intakes WHERE id=?", (intake["id"],))


def img_bytes(fmt="JPEG", size=(800, 1000), color=(240, 240, 240)):
    im = Image.new("RGB", size, color)
    from PIL import ImageDraw
    ImageDraw.Draw(im).text((50, 50), "GPA 17.4 / 20 TEST", fill=(0, 0, 0))
    b = io.BytesIO()
    im.save(b, fmt)
    return b.getvalue()


def pdf_bytes(pages=3):
    from pypdf import PdfWriter
    w = PdfWriter()
    for _ in range(pages):
        w.add_blank_page(595, 842)
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def upload(client, tok, app_id, name, data, field="gpa_file", rid=None):
    d = {"application_id": str(app_id), "field_key": field, "file": (io.BytesIO(data), name)}
    if rid:
        d["info_request_id"] = str(rid)
    return client.post("/apply/api/upload", data=d, headers={"X-CSRF-Token": tok, "Accept": "application/json"}, content_type="multipart/form-data")


def good_answers(db, intake, **over):
    sid = db.val("SELECT id FROM specialties WHERE name='Ֆինանսներ'")
    uid = db.val("SELECT id FROM universities ORDER BY sort LIMIT 1")
    a = {"first_name": "Անի", "last_name": "Թեստյան", "phone": "+374 91 000000", "university": {"id": uid, "other": ""},
         "faculty": "Ֆինանսների ֆակուլտետ", "specialty_official": "Ֆինանսներ և հաշվառում", "program_specialty": str(sid),
         "study_form": "full_time", "course": "3", "gpa_value": "17,4", "gpa_scale": "20", "gpa_period": "2024–2027",
         "motivation": "Ցանկանում եմ գործնական փորձ ձեռք բերել ֆինանսական վերլուծության ոլորտում և կիրառել գիտելիքներս։",
         "skills_goal": "Ֆինանսական մոդելավորում", "availability": "yes", "confirm_accuracy": True, "consent_processing": True}
    a.update(over)
    return a


def start_and_fill(app, client, db, intake, email_, files=1, **over):
    """Մուտք, սևագրի ստեղծում, պատասխանների պահպանում, կցորդ։ Վերադարձնում է (tok, app_id)։"""
    tok = applicant_login(app, client, email_)
    r = client.get("/apply")
    assert r.status_code == 200, r.get_data(as_text=True)[:500]
    tok = csrf_from(r)
    app_id = db.val("SELECT a.id FROM applications a JOIN applicants p ON p.id=a.applicant_id WHERE p.email=?", (email_,))
    r = client.post("/apply/api/save", json={"seq": 1, "answers": good_answers(db, intake, **over)}, headers={"X-CSRF-Token": tok})
    assert r.status_code == 200 and r.json["ok"], r.data
    for i in range(files):
        r = upload(client, tok, app_id, f"mog-{i}.jpg", img_bytes())
        assert r.status_code == 200, r.data
    return tok, app_id


def submit(client, tok, app_id, key=None):
    import uuid
    key = key or f"k-{app_id}-{uuid.uuid4().hex}"
    return client.post("/apply/submit", data={"csrf_token": tok, "application_id": app_id, "submit_key": key, "final_confirm": "1"},
                       headers={"Accept": "application/json"})
