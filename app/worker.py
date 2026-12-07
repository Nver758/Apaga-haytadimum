"""Background worker․ Excel, Telegram, էլ. նամակ, ֆայլերի ստուգում, պարբերական համեմատություն։
Գործարկում՝ `python manage.py worker`։ Հերթը բազայում է և դիմանում է վերագործարկմանը։"""
import logging
import signal
import time

from . import outbox
from .db import dumps, loads
from .files import ScanUnavailable, make_preview, scan_file
from .integrations import email as email_int
from .integrations import excel as excel_int
from .integrations import telegram as tg_int
from .timeutil import now_iso

log = logging.getLogger("apaga.worker")


class Worker:
    def __init__(self, db, storage, cfg):
        self.db, self.storage, self.cfg = db, storage, cfg
        self._stop = False
        self._last_reconcile = 0

    # ---------------- handlers ----------------
    def handle(self, ev):
        ch = ev["channel"]
        try:
            if ch == "excel":
                return self._excel(ev)
            if ch == "telegram":
                r = tg_int.deliver(self.db, self.cfg, ev)
                return r.status, r.error, r.ref, r.retry_after
            if ch == "telegram_delete":
                r = tg_int.delete_messages(self.db, self.cfg, ev)
                return r.status, r.error, None, None
            if ch == "email":
                st, err = email_int.deliver(self.db, self.cfg, ev)
                return st, err, None, None
            if ch == "scan":
                return self._scan(ev)
            return "failed", f"Անհայտ ալիք {ch}", None, None
        except Exception as e:  # անվտանգ սխալի նկարագրություն՝ առանց անձնական տվյալների
            log.exception("handler error event=%s", ev["event_id"])
            return "temp_error", f"{type(e).__name__}", None, None

    def _excel(self, ev):
        intake_id = ev["intake_id"]
        res = excel_int.regenerate(self.db, self.storage, self.cfg, intake_id)
        excel_int.regenerate(self.db, self.storage, self.cfg, None)  # բոլոր ընդունելությունների ընդհանուր ֆայլ
        # միավորում․ ավելի հին/հավասար տարբերակի հերթում մնացած Excel առաջադրանքները արդեն ներառված են
        with self.db.tx():
            for r in self.db.q("SELECT id, payload_json FROM outbox WHERE channel='excel' AND intake_id=? AND status IN ('queued','temp_error') AND id<>?",
                               (intake_id, ev["id"])):
                if loads(r["payload_json"], {}).get("data_version", 0) <= res["data_version"]:
                    self.db.x("UPDATE outbox SET status='done', last_error=NULL, done_at=?, updated_at=?, external_ref_json=? WHERE id=?",
                              (now_iso(), now_iso(), dumps({"coalesced_into": ev["id"]}), r["id"]))
        return "done", None, {"data_version": res["data_version"], "rows": res["rows"], "result": res["status"]}, None

    def _scan(self, ev):
        att = self.db.one("SELECT * FROM attachments WHERE id=?", (loads(ev["payload_json"], {}).get("attachment_id"),))
        if not att or att["state"] == "deleted" or not att["storage_key"]:
            return "cancelled", "Կցորդը հեռացված է", None, None
        try:
            result = scan_file(self.cfg, self.storage.local_path(att["storage_key"]))
        except ScanUnavailable as e:
            return "temp_error", str(e), None, None
        if result == "infected":
            self.storage.delete(att["storage_key"])
            if att["preview_key"]:
                self.storage.delete(att["preview_key"])
            self.db.x("UPDATE attachments SET scan_status='infected', preview_key=NULL WHERE id=?", (att["id"],))
        else:
            self.db.x("UPDATE attachments SET scan_status=? WHERE id=?", (result, att["id"]))
        return "done", None, {"result": result}, None

    # ---------------- ցիկլ ----------------
    def run_once(self, channels=None):
        ev = outbox.claim(self.db, self.cfg.WORKER_LEASE_SECONDS, channels)
        if not ev:
            return False
        status, err, ref, retry_after = self.handle(ev)
        with self.db.tx():
            cur = self.db.one("SELECT status FROM outbox WHERE id=?", (ev["id"],))
            if cur["status"] == "cancelled":
                return True  # անանունացվել է մշակման ընթացքում
            outbox.mark(self.db, ev["id"], status, err, ref, retry_after)
        log.info("event %s %s/%s -> %s", ev["id"], ev["channel"], ev["kind"], status)
        return True

    def drain(self, max_events=10000, channels=None):
        n = 0
        while n < max_events and self.run_once(channels):
            n += 1
        return n

    def reconcile(self):
        """Գտնում է բազայում եղած, բայց Excel-ում չներառված կամ առաքման գրառում չունեցող հայտերը։"""
        db = self.db
        report = {"excel_enqueued": [], "telegram_enqueued": [], "email_enqueued": [], "telegram_requeued": 0}
        from .applications import bump_data_version
        for intake in db.q("SELECT * FROM intakes"):
            ids = {r[0] for r in db.q("SELECT id FROM applications WHERE intake_id=? AND status<>'draft'", (intake["id"],))}
            art = excel_int.current_artifact(db, intake["id"])
            missing = set(ids)
            if art and self.storage.exists(art["storage_key"]):
                try:
                    missing = ids - excel_int.ids_in_artifact(self.storage, art)
                except Exception:
                    missing = ids
            stale = art is None or art["data_version"] < intake["data_version"]
            pending = db.val("SELECT COUNT(*) FROM outbox WHERE channel='excel' AND intake_id=? AND status IN ('queued','in_progress','temp_error')", (intake["id"],))
            if (missing or (stale and ids)) and not pending:
                with db.tx():
                    bump_data_version(db, intake["id"], "reconcile")
                report["excel_enqueued"].append(intake["id"])
        with db.tx():
            for a in db.q("""SELECT a.id, a.intake_id FROM applications a WHERE a.status<>'draft' AND a.anonymized_at IS NULL
                             AND NOT EXISTS (SELECT 1 FROM outbox o WHERE o.application_id=a.id AND o.channel='telegram' AND o.kind='submitted')"""):
                outbox.enqueue(db, "telegram", "submitted", a["id"], a["intake_id"], 1, dedupe_key=f"tg:{a['id']}:1:submitted")
                report["telegram_enqueued"].append(a["id"])
            for a in db.q("""SELECT a.id, a.intake_id FROM applications a WHERE a.status<>'draft' AND a.anonymized_at IS NULL
                             AND NOT EXISTS (SELECT 1 FROM outbox o WHERE o.application_id=a.id AND o.channel='email' AND o.kind='submitted')"""):
                outbox.enqueue(db, "email", "submitted", a["id"], a["intake_id"], 1, dedupe_key=f"mail:{a['id']}:submitted")
                report["email_enqueued"].append(a["id"])
            if self.cfg.telegram_configured and self.cfg.TELEGRAM_SEND_ENABLED:
                cur = db.x("UPDATE outbox SET status='queued', next_attempt_at=?, updated_at=? WHERE channel='telegram' AND status='not_configured'",
                           (now_iso(), now_iso()))
                report["telegram_requeued"] = cur.rowcount
        self._last_reconcile = time.time()
        return report

    def loop(self):
        signal.signal(signal.SIGTERM, lambda *a: setattr(self, "_stop", True))
        log.info("worker started")
        while not self._stop:
            try:
                if time.time() - self._last_reconcile > self.cfg.RECONCILE_EVERY_SECONDS:
                    self.reconcile()
                if not self.run_once():
                    time.sleep(self.cfg.WORKER_POLL_SECONDS)
            except Exception:
                log.exception("worker loop error")
                time.sleep(5)
        log.info("worker stopped")


def ensure_preview(db, storage, att_id):
    """Նախադիտման ստեղծում (կանչվում է վերբեռնման ժամանակ)։"""
    att = db.one("SELECT * FROM attachments WHERE id=?", (att_id,))
    data = make_preview(storage.local_path(att["storage_key"]), att["kind"])
    if data:
        key = storage.new_key("previews") + ".png"
        storage.put_bytes(key, data)
        db.x("UPDATE attachments SET preview_key=? WHERE id=?", (key, att_id))
