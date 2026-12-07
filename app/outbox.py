"""Outbox՝ բազայում պահվող առաքման հերթ։ Worker-ը վերցնում է առաջադրանքը lease-ով․
ընդհատված առաջադրանքը lease-ի ավարտից հետո վերադառնում է հերթ։"""
import uuid
from datetime import timedelta

from .db import dumps, loads
from .timeutil import iso, now_iso, utcnow

STATUS_LABELS = {
    "queued": "Հերթում", "in_progress": "Ընթացքի մեջ", "done": "Հաջողված", "temp_error": "Ժամանակավոր սխալ",
    "failed": "Անհաջող", "uncertain": "Անորոշ (հնարավոր է առաքված)", "cancelled": "Չեղարկված", "not_configured": "Կապակցված չէ",
}
CHANNEL_LABELS = {"excel": "Excel", "telegram": "Telegram", "email": "Էլ. նամակ", "scan": "Ֆայլի ստուգում", "telegram_delete": "Telegram (ջնջում)"}
BACKOFF = [10, 30, 120, 600, 1800, 3600, 3 * 3600, 6 * 3600]
MAX_ATTEMPTS = 12


def enqueue(db, channel, kind, application_id=None, intake_id=None, revision=None, payload=None, dedupe_key=None, delay=0):
    """Կրկնվող dedupe_key-ով երկրորդ առաջադրանք չի ստեղծվում։ Կանչել transaction-ի ներսում։"""
    ts = now_iso()
    cur = db.x(
        """INSERT INTO outbox(event_id,dedupe_key,channel,kind,application_id,intake_id,revision,payload_json,status,next_attempt_at,created_at,updated_at)
           VALUES(?,?,?,?,?,?,?,?,'queued',?,?,?) ON CONFLICT(dedupe_key) DO NOTHING""",
        (str(uuid.uuid4()), dedupe_key, channel, kind, application_id, intake_id, revision, dumps(payload or {}),
         iso(utcnow() + timedelta(seconds=delay)), ts, ts))
    return cur.lastrowid if cur.rowcount else None


def claim(db, lease_seconds, channels=None):
    """Վերցնում է մեկ ժամկետը եկած առաջադրանք (կամ lease-ը լրացածը)։"""
    now = now_iso()
    with db.tx():
        ch_sql = ""
        params = [now, now]
        if channels:
            ch_sql = " AND channel IN (%s)" % ",".join("?" * len(channels))
            params += list(channels)
        row = db.one(
            f"""SELECT * FROM outbox WHERE ((status IN ('queued','temp_error') AND next_attempt_at<=?)
                 OR (status='in_progress' AND lease_until<?)){ch_sql} ORDER BY next_attempt_at, id LIMIT 1""", params)
        if not row:
            return None
        db.x("UPDATE outbox SET status='in_progress', lease_until=?, attempts=attempts+1, updated_at=? WHERE id=?",
             (iso(utcnow() + timedelta(seconds=lease_seconds)), now, row["id"]))
        return db.one("SELECT * FROM outbox WHERE id=?", (row["id"],))


def mark(db, ev_id, status, error=None, external_ref=None, retry_after=None):
    row = db.one("SELECT * FROM outbox WHERE id=?", (ev_id,))
    ts = now_iso()
    nxt = row["next_attempt_at"]
    if status == "temp_error":
        if row["attempts"] >= MAX_ATTEMPTS:
            status = "failed"
            error = (error or "") + " (փորձերի սահմանը լրացել է)"
        else:
            delay = retry_after if retry_after is not None else BACKOFF[min(row["attempts"] - 1, len(BACKOFF) - 1)]
            nxt = iso(utcnow() + timedelta(seconds=delay))
    ref = loads(row["external_ref_json"], {})
    if external_ref:
        ref.update(external_ref)
    db.x("UPDATE outbox SET status=?, last_error=?, next_attempt_at=?, lease_until=NULL, external_ref_json=?, updated_at=?, done_at=? WHERE id=?",
         (status, (error or None) and str(error)[:500], nxt, dumps(ref), ts, ts if status == "done" else row["done_at"], ev_id))


def manual_retry(db, ev_id):
    db.x("UPDATE outbox SET status='queued', next_attempt_at=?, lease_until=NULL, updated_at=? WHERE id=? AND status IN ('failed','temp_error','uncertain','not_configured')",
         (now_iso(), now_iso(), ev_id))


def queue_health(db):
    rows = db.q("SELECT channel, status, COUNT(*) n, MIN(created_at) oldest FROM outbox GROUP BY channel, status")
    last_ok = {r["channel"]: r["t"] for r in db.q("SELECT channel, MAX(done_at) t FROM outbox WHERE status='done' GROUP BY channel")}
    return rows, last_ok
