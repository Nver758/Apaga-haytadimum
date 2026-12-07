import logging
import re

from flask import Flask, g, render_template, request
from markupsafe import Markup, escape

from . import security
from .config import Config
from .db import DB, loads, migrate
from .storage import make_storage
from .timeutil import fmt_local, fmt_short, utc_to_local_input


def render_text(text):
    """Անվտանգ պարզ ձևաչափում․ պարբերություններ, «- » ցանկեր, «### » վերնագրեր, **թավ**։ HTML չի ընդունվում։"""
    out = []
    for block in re.split(r"\n\s*\n", (text or "").strip()):
        lines = block.splitlines()
        if lines and all(l.strip().startswith("- ") for l in lines):
            out.append("<ul>" + "".join(f"<li>{_inline(l.strip()[2:])}</li>" for l in lines) + "</ul>")
            continue
        html_lines = []
        for l in lines:
            if l.startswith("### "):
                html_lines.append(f"<h3>{_inline(l[4:])}</h3>")
            else:
                html_lines.append(_inline(l))
        joined = "<br>".join(x for x in html_lines if not x.startswith("<h3>"))
        heads = "".join(x for x in html_lines if x.startswith("<h3>"))
        out.append(heads + (f"<p>{joined}</p>" if joined else ""))
    return Markup("".join(out))


def _inline(s):
    s = str(escape(s))
    return re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)


def create_app(**overrides):
    cfg = Config(**overrides)
    app = Flask(__name__)
    app.config["SECRET_KEY"] = cfg.SECRET_KEY
    app.config["MAX_CONTENT_LENGTH"] = cfg.MAX_REQUEST_MB * 1024 * 1024
    app.config["TEMPLATES_AUTO_RELOAD"] = cfg.APP_ENV == "development"
    db = DB(cfg.DATABASE_PATH)
    migrate(db)
    storage = make_storage(cfg)
    app.extensions["apaga_cfg"] = cfg
    app.extensions["apaga_db"] = db
    app.extensions["apaga_storage"] = storage
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

    from .admin import bp as admin_bp
    from .applicant import bp as applicant_bp
    from .public import bp as public_bp
    app.register_blueprint(public_bp)
    app.register_blueprint(applicant_bp)
    app.register_blueprint(admin_bp, url_prefix="/admin")

    @app.before_request
    def _before():
        security.load_session()
        security.check_csrf()

    @app.after_request
    def _after(resp):
        if g.get("new_sid"):
            hours = cfg.SESSION_HOURS_STAFF if request.path.startswith("/admin") else cfg.SESSION_HOURS_APPLICANT
            resp.set_cookie(security.COOKIE, g.new_sid, max_age=hours * 3600, httponly=True, samesite="Lax", secure=cfg.COOKIE_SECURE)
        elif g.get("clear_sid"):
            resp.delete_cookie(security.COOKIE)
        if g.get("anon_csrf") and not request.cookies.get("apaga_csrf"):
            resp.set_cookie("apaga_csrf", g.anon_csrf, httponly=True, samesite="Strict", secure=cfg.COOKIE_SECURE)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault("Permissions-Policy", "camera=(self), geolocation=()")
        resp.headers.setdefault("Content-Security-Policy",
                                "default-src 'self'; img-src 'self' data: blob:; style-src 'self'; script-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")
        if cfg.COOKIE_SECURE:
            resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        if request.path.startswith(("/admin", "/me", "/apply", "/files")):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.teardown_appcontext
    def _teardown(exc):
        pass

    @app.context_processor
    def _ctx():
        return {
            "csrf_token": security.csrf_token,
            "foundation": db.get_setting("foundation", {}),
            "has_role": security.has_role,
            "app_env": cfg.APP_ENV,
        }

    app.jinja_env.filters["local"] = fmt_local
    app.jinja_env.filters["short"] = fmt_short
    app.jinja_env.filters["local_input"] = utc_to_local_input
    app.jinja_env.filters["text"] = render_text
    app.jinja_env.filters["fromjson"] = lambda s: loads(s, {})

    for code in (400, 401, 403, 404, 413, 500):
        def handler(e, code=code):
            msg = {400: "Հարցումը սխալ է։", 401: "Անհրաժեշտ է մուտք գործել։", 403: "Մուտքը թույլատրված չէ։",
                   404: "Էջը չի գտնվել։", 413: "Ֆայլը կամ հարցումը չափազանց մեծ է։", 500: "Սերվերի սխալ։ Փորձիր քիչ անց։"}[code]
            desc = getattr(e, "description", None)
            if code in (400, 403) and desc and not str(desc).startswith("The "):
                msg = desc
            if request.is_json or request.path.startswith(("/apply/api", "/admin/api")) or request.accept_mimetypes.best == "application/json":
                return {"ok": False, "error": msg}, code
            return render_template("error.html", code=code, message=msg), code
        app.register_error_handler(code, handler)
    return app
