"""Հանրային կայք։ Բոլոր պայմանները կարդացվում են հրապարակված կանոնների տարբերակից։"""
from flask import Blueprint, Response, abort, current_app, render_template, request, send_file

from .rules import FORM_LABELS, STATE_LABELS, eligibility, intake_state, pair_label, public_intake, published_rules

bp = Blueprint("public", __name__)


def _db():
    return current_app.extensions["apaga_db"]


def page(slug):
    return _db().one("SELECT * FROM page_content WHERE slug=?", (slug,))


def intake_ctx():
    intake, rules, state = public_intake(_db())
    return {"intake": intake, "rules": rules, "state": state, "state_label": STATE_LABELS.get(state, ""),
            "pair_label": pair_label, "form_labels": FORM_LABELS}


@bp.app_context_processor
def _public_ctx():
    return {"nav_pages": [("public.program", "Ծրագիր"), ("public.eligibility_page", "Ով կարող է դիմել"),
                          ("public.specialties", "Ուղղություններ"), ("public.how", "Ինչպես դիմել"),
                          ("public.faq", "ՀՏՀ"), ("public.contact", "Կապ")]}


@bp.route("/")
def home():
    ctx = intake_ctx()
    stats = _db().get_setting("stats_block", {"enabled": False})
    partners = _db().get_setting("partners", [])
    return render_template("public/home.html", page=page("home"), stats=stats, partners=partners, **ctx)


@bp.route("/about")
def about():
    return render_template("public/page.html", page=page("about"), **intake_ctx())


@bp.route("/program")
def program():
    partners = [p for p in _db().get_setting("partners", []) if p.get("approved")]
    return render_template("public/program.html", page=page("program"), partners=partners, **intake_ctx())


@bp.route("/eligibility", methods=["GET", "POST"])
def eligibility_page():
    ctx = intake_ctx()
    result = None
    form = {}
    db = _db()
    universities = db.q("SELECT * FROM universities WHERE active=1 ORDER BY sort, name")
    if request.method == "POST" and ctx["rules"]:
        form = request.form
        uni = form.get("university_id") or None
        result = eligibility(ctx["rules"], form.get("study_form"), form.get("course"),
                             university_id=uni if uni != "other" else None, university_other=form.get("university_other", "").strip(),
                             specialty_id=form.get("specialty_id") or None)
        if uni == "other" and not form.get("university_other", "").strip():
            result = ("unclear", ["Նշիր բուհի անվանումը, որպեսզի հիմնադրամը կարողանա ճշտել համապատասխանությունը։"] + result[1])
    return render_template("public/eligibility.html", page=page("eligibility"), result=result, form=form,
                           universities=universities, **ctx)


@bp.route("/specialties")
def specialties():
    ctx = intake_ctx()
    q = request.args.get("q", "").strip().lower()
    items = ctx["rules"]["specialties"] if ctx["rules"] else []
    if q:
        items = [s for s in items if q in s["name"].lower() or q in (s.get("synonyms") or "").lower()]
    return render_template("public/specialties.html", items=items, q=q, **ctx)


@bp.route("/how-to-apply")
def how():
    return render_template("public/page.html", page=page("how"), show_docs=True, **intake_ctx())


@bp.route("/faq")
def faq():
    return render_template("public/page.html", page=page("faq"), **intake_ctx())


@bp.route("/contact")
def contact():
    return render_template("public/contact.html", page=page("contact"), **intake_ctx())


@bp.route("/privacy")
def privacy():
    return render_template("public/page.html", page=page("privacy"), **intake_ctx())


@bp.route("/terms")
def terms():
    return render_template("public/terms.html", page=page("terms"), **intake_ctx())


@bp.route("/next-intake")
def next_intake():
    return render_template("public/page.html", page=page("next_intake"), **intake_ctx())


@bp.route("/brand.css")
def brand_css():
    f = _db().get_setting("foundation", {})
    import re
    def color(v, d):
        return v if isinstance(v, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", v) else d
    css = f":root{{--brand:{color(f.get('color_primary'), '#1d3f6e')};--accent:{color(f.get('color_accent'), '#c8892b')};}}"
    return Response(css, mimetype="text/css", headers={"Cache-Control": "max-age=300"})


@bp.route("/logo")
def logo():
    f = _db().get_setting("foundation", {})
    key = f.get("logo_key")
    st = current_app.extensions["apaga_storage"]
    if not key or not st.exists(key):
        abort(404)
    return send_file(st.local_path(key), mimetype="image/png", max_age=300)


@bp.route("/healthz")
def healthz():
    _db().val("SELECT 1")
    return {"ok": True}
