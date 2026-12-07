"""Մուտք, session-ներ, CSRF, մեկանգամյա կոդ, TOTP, դերեր, հարցումների սահմանափակում։"""
import base64
import hashlib
import hmac
import secrets
import struct
import time
from datetime import timedelta
from functools import wraps

from flask import abort, current_app, g, redirect, request, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from .timeutil import iso, now_iso, parse, utcnow

COOKIE = "apaga_sid"
ROLE_RANK = {"reviewer": 1, "manager": 2, "admin": 3}


def db():
    return current_app.extensions["apaga_db"]


def cfg():
    return current_app.extensions["apaga_cfg"]


def hmac_hash(value: str) -> str:
    return hmac.new(cfg().SECRET_KEY.encode(), value.encode(), hashlib.sha256).hexdigest()


# ---------------- session-ներ ----------------

def create_session(kind, subject_id, hours):
    sid = secrets.token_urlsafe(32)
    now = utcnow()
    db().x("INSERT INTO sessions(id,kind,subject_id,csrf,created_at,expires_at,last_seen) VALUES(?,?,?,?,?,?,?)",
           (hmac_hash(sid), kind, subject_id, secrets.token_urlsafe(24), iso(now), iso(now + timedelta(hours=hours)), iso(now)))
    g.new_sid = sid
    return sid


def destroy_session():
    sid = request.cookies.get(COOKIE)
    if sid:
        db().x("DELETE FROM sessions WHERE id=?", (hmac_hash(sid),))
    g.clear_sid = True


def load_session():
    g.session = None
    g.applicant = None
    g.staff = None
    sid = request.cookies.get(COOKIE)
    if not sid:
        return
    row = db().one("SELECT * FROM sessions WHERE id=?", (hmac_hash(sid),))
    if not row or parse(row["expires_at"]) <= utcnow():
        return
    g.session = row
    if row["kind"] == "applicant":
        g.applicant = db().one("SELECT * FROM applicants WHERE id=? AND anonymized_at IS NULL", (row["subject_id"],))
    elif row["kind"] == "staff":
        s = db().one("SELECT * FROM staff WHERE id=? AND active=1", (row["subject_id"],))
        g.staff = s


def csrf_token():
    if g.get("session"):
        return g.session["csrf"]
    # նախնական (անանուն) ձևերի համար՝ կրկնակի cookie-ի եղանակ
    tok = request.cookies.get("apaga_csrf")
    if not tok:
        tok = g.get("anon_csrf") or secrets.token_urlsafe(24)
        g.anon_csrf = tok
    return tok


def check_csrf():
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    sent = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token", "")
    if g.get("session"):
        expected = g.session["csrf"]
    else:
        expected = request.cookies.get("apaga_csrf", "")
    if not expected or not sent or not hmac.compare_digest(sent, expected):
        abort(400, description="Անվավեր կամ ժամկետանց ձև։ Թարմացրու էջը և փորձիր կրկին։")


def applicant_required(fn):
    @wraps(fn)
    def w(*a, **kw):
        if not g.get("applicant"):
            if request.accept_mimetypes.best == "application/json" or request.is_json:
                abort(401)
            return redirect(url_for("applicant.login", next=request.path))
        return fn(*a, **kw)
    return w


def staff_required(min_role="reviewer"):
    def deco(fn):
        @wraps(fn)
        def w(*a, **kw):
            s = g.get("staff")
            if not s:
                return redirect(url_for("admin.login", next=request.path))
            if ROLE_RANK[s["role"]] < ROLE_RANK[min_role]:
                abort(403)
            return fn(*a, **kw)
        return w
    return deco


def has_role(min_role):
    s = g.get("staff")
    return bool(s) and ROLE_RANK[s["role"]] >= ROLE_RANK[min_role]


def staff_can_see_intake(intake_id):
    s = g.get("staff")
    if not s:
        return False
    import json
    scope = json.loads(s["intake_scope_json"]) if s["intake_scope_json"] else None
    return scope is None or intake_id in scope


# ---------------- սահմանափակումներ ----------------

def rate_limit(bucket, limit, window_seconds):
    """True, եթե թույլատրված է։ Ֆիքսված պատուհան։"""
    now = int(utcnow().timestamp())
    start = str(now - now % window_seconds)
    d = db()
    with d.tx():
        d.x("INSERT INTO rate_limits(bucket,window_start,count) VALUES(?,?,0) ON CONFLICT DO NOTHING", (bucket, start))
        d.x("UPDATE rate_limits SET count=count+1 WHERE bucket=? AND window_start=?", (bucket, start))
        n = d.val("SELECT count FROM rate_limits WHERE bucket=? AND window_start=?", (bucket, start))
    return n <= limit


def client_ip():
    if cfg().TRUST_PROXY:
        return (request.headers.get("X-Forwarded-For", "").split(",")[0].strip()) or request.remote_addr
    return request.remote_addr


# ---------------- գաղտնաբառեր և TOTP ----------------

def hash_password(pw):
    return generate_password_hash(pw, method="scrypt")


def verify_password(h, pw):
    return check_password_hash(h, pw)


def new_totp_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def totp_code(secret, t=None, step=30):
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    counter = int((t or time.time()) // step)
    h = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    return "%06d" % ((struct.unpack(">I", h[o:o + 4])[0] & 0x7FFFFFFF) % 1000000)


def verify_totp(secret, code):
    code = (code or "").strip().replace(" ", "")
    now = time.time()
    return any(hmac.compare_digest(totp_code(secret, now + d * 30), code) for d in (-1, 0, 1))


# ---------------- մեկանգամյա կոդ ----------------

def otp_settings():
    return db().get_setting("otp", {"ttl_minutes": 10, "max_attempts": 5, "resend_cooldown_seconds": 60, "max_sends_per_hour": 5})


def issue_otp(email):
    """Վերադարձնում է (code, error)։"""
    s = otp_settings()
    d = db()
    last = d.one("SELECT created_at FROM otp_codes WHERE email=? ORDER BY id DESC LIMIT 1", (email,))
    if last and (utcnow() - parse(last["created_at"])).total_seconds() < s["resend_cooldown_seconds"]:
        return None, f"Նոր կոդ կարող ես պահանջել {s['resend_cooldown_seconds']} վայրկյանից։"
    hour_ago = iso(utcnow() - timedelta(hours=1))
    n = d.val("SELECT COUNT(*) FROM otp_codes WHERE email=? AND created_at>?", (email, hour_ago))
    if n >= s["max_sends_per_hour"]:
        return None, "Կոդի պահանջների սահմանը լրացել է։ Փորձիր մեկ ժամից։"
    code = "%06d" % secrets.randbelow(1000000)
    d.x("UPDATE otp_codes SET consumed=1 WHERE email=? AND consumed=0", (email,))
    d.x("INSERT INTO otp_codes(email,code_hash,created_at,expires_at) VALUES(?,?,?,?)",
        (email, hmac_hash(email + ":" + code), now_iso(), iso(utcnow() + timedelta(minutes=s["ttl_minutes"]))))
    return code, None


def verify_otp(email, code):
    s = otp_settings()
    d = db()
    row = d.one("SELECT * FROM otp_codes WHERE email=? AND consumed=0 ORDER BY id DESC LIMIT 1", (email,))
    if not row:
        return False, "Կոդը չի գտնվել կամ արդեն օգտագործված է։ Պահանջիր նոր կոդ։"
    if parse(row["expires_at"]) <= utcnow():
        return False, "Կոդի ժամկետը լրացել է։ Պահանջիր նոր կոդ։"
    if row["attempts"] >= s["max_attempts"]:
        return False, "Փորձերի քանակը սպառվել է։ Պահանջիր նոր կոդ։"
    d.x("UPDATE otp_codes SET attempts=attempts+1 WHERE id=?", (row["id"],))
    if not hmac.compare_digest(row["code_hash"], hmac_hash(email + ":" + (code or "").strip())):
        left = s["max_attempts"] - row["attempts"] - 1
        return False, f"Կոդը սխալ է։ Մնացած փորձեր՝ {max(left, 0)}։"
    d.x("UPDATE otp_codes SET consumed=1 WHERE id=?", (row["id"],))
    return True, None


# ---------------- ֆայլերի կարճաժամկետ ստորագրված հղումներ ----------------

def sign_file_url(att_id, variant, subject, ttl=300):
    exp = int(utcnow().timestamp()) + ttl
    msg = f"{att_id}:{variant}:{subject}:{exp}"
    sig = hmac.new(cfg().SECRET_KEY.encode(), msg.encode(), hashlib.sha256).hexdigest()[:32]
    return exp, sig


def check_file_sig(att_id, variant, subject, exp, sig):
    try:
        exp = int(exp)
    except (TypeError, ValueError):
        return False
    if exp < int(utcnow().timestamp()):
        return False
    msg = f"{att_id}:{variant}:{subject}:{exp}"
    good = hmac.new(cfg().SECRET_KEY.encode(), msg.encode(), hashlib.sha256).hexdigest()[:32]
    return hmac.compare_digest(good, sig or "")
