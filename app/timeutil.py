"""Ժամանակ․ բազայում UTC, հանրային ցուցադրում՝ Asia/Yerevan։"""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Yerevan")
_override = {"now": None}  # միայն փորձարկումների համար

MONTHS_HY = ["հունվարի", "փետրվարի", "մարտի", "ապրիլի", "մայիսի", "հունիսի",
             "հուլիսի", "օգոստոսի", "սեպտեմբերի", "հոկտեմբերի", "նոյեմբերի", "դեկտեմբերի"]


def utcnow():
    if _override["now"] is not None:
        return _override["now"]
    return datetime.now(timezone.utc).replace(microsecond=0)


def set_now_for_tests(dt):
    _override["now"] = dt


def now_iso():
    return iso(utcnow())


def iso(dt):
    if dt is None:
        return None
    if dt.tzinfo is None:
        raise ValueError("naive datetime")
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def parse(s):
    if not s:
        return None
    return datetime.fromisoformat(s)


def after(seconds):
    return iso(utcnow() + timedelta(seconds=seconds))


def local_input_to_utc(value):
    """«YYYY-MM-DDTHH:MM» (datetime-local, Երևանի ժամանակով) → UTC ISO։"""
    if not value:
        return None
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return iso(dt)


def utc_to_local_input(s):
    if not s:
        return ""
    return parse(s).astimezone(TZ).strftime("%Y-%m-%dT%H:%M")


def fmt_local(s, with_time=True):
    if not s:
        return "—"
    d = parse(s).astimezone(TZ)
    out = f"{d.year} թ. {MONTHS_HY[d.month - 1]} {d.day}"
    if with_time:
        out += f", {d:%H:%M} (Երևանի ժամանակով)"
    return out


def fmt_short(s):
    if not s:
        return "—"
    return parse(s).astimezone(TZ).strftime("%d.%m.%Y %H:%M")
