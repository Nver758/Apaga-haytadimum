"""Պահպանման ժամկետներ․ թեկնածուների ցուցակ և անանունացում։ null ժամկետը նշանակում է «սահմանված չէ» և ոչինչ չի ջնջում։"""
from datetime import timedelta

from .applications import anonymize
from .timeutil import iso, utcnow

GROUPS = [("drafts_days", "Սևագրեր", "status='draft'"),
          ("rejected_days", "Չընդունված/հետ վերցված", "status IN ('rejected','withdrawn')"),
          ("accepted_days", "Ընդունված մասնակիցներ", "status='accepted'")]


def find_candidates(db, r):
    out = []
    for key, label, cond in GROUPS:
        days = r.get(key)
        if days is None:
            out.append((label, None, []))
            continue
        cutoff = iso(utcnow() - timedelta(days=days))
        rows = db.q(f"SELECT id, number, status, updated_at FROM applications WHERE {cond} AND anonymized_at IS NULL AND updated_at < ?", (cutoff,))
        out.append((label, days, rows))
    fd = r.get("files_days")
    if fd is not None:
        cutoff = iso(utcnow() - timedelta(days=fd))
        rows = db.q("""SELECT t.id, a.number, a.status, a.updated_at FROM attachments t JOIN applications a ON a.id=t.application_id
                       WHERE t.state IN ('submitted','replaced') AND a.status IN ('rejected','withdrawn','accepted') AND a.updated_at < ?""", (cutoff,))
        out.append(("Ֆայլեր (վերջնական կարգավիճակով հայտերի)", fd, rows))
    return out


def apply_retention(db, storage, r, actor_id):
    n = 0
    for label, days, rows in find_candidates(db, r):
        if days is None or label.startswith("Ֆայլեր"):
            continue
        for row in rows:
            if anonymize(db, storage, row["id"], actor_id, f"Պահպանման ժամկետ՝ {label} ({days} օր)"):
                n += 1
    fd = r.get("files_days")
    if fd is not None:
        cutoff = iso(utcnow() - timedelta(days=fd))
        for t in db.q("""SELECT t.* FROM attachments t JOIN applications a ON a.id=t.application_id
                         WHERE t.state IN ('submitted','replaced') AND a.status IN ('rejected','withdrawn','accepted') AND a.updated_at < ?""", (cutoff,)):
            storage.delete(t["storage_key"])
            if t["preview_key"]:
                storage.delete(t["preview_key"])
            db.x("UPDATE attachments SET state='deleted', storage_key='', preview_key=NULL WHERE id=?", (t["id"],))
    return n
