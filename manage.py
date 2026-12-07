#!/usr/bin/env python3
"""ԱՊԱԳԱ հայտերի համակարգ — կառավարման հրամաններ։

  python manage.py init                 migration-ներ + սկզբնական տվյալներ
  python manage.py migrate              միայն migration-ներ
  python manage.py create-admin EMAIL   ադմինի ստեղծում (գաղտնաբառը հարցվում է)
  python manage.py run [--port 8000]    զարգացման սերվեր
  python manage.py worker               background worker (Excel, Telegram, նամակ, ստուգում)
  python manage.py reconcile            մեկանգամյա համեմատություն/վերականգնում
  python manage.py backup               բազայի և ֆայլերի պահուստ
  python manage.py restore FILE         պահուստից վերականգնում (սերվերը կանգնեցրած)
  python manage.py retention [--apply]  պահպանման ժամկետների կիրառում
"""
import argparse
import getpass
import os
import shutil
import sqlite3
import sys
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))


def make():
    from app import create_app
    return create_app()


def cmd_init(a):
    from app.seed import seed
    app = make()
    db = app.extensions["apaga_db"]
    seed(db, (BASE / "docs" / "policy_draft.md").read_text(encoding="utf-8"), (BASE / "docs" / "terms_draft.md").read_text(encoding="utf-8"))
    print("Բազան պատրաստ է՝", app.extensions["apaga_cfg"].DATABASE_PATH)


def cmd_migrate(a):
    make()
    print("Migration-ները կիրառված են")


def cmd_create_admin(a):
    from app.security import hash_password
    from app.timeutil import now_iso
    app = make()
    db = app.extensions["apaga_db"]
    with db.tx():
        if a.if_empty and db.val("SELECT COUNT(*) FROM staff"):
            print("Աշխատակից արդեն կա․ սկզբնական ադմինի ստեղծումը բաց է թողնված")
            return
        pw = os.environ.get("ADMIN_PASSWORD") or getpass.getpass("Գաղտնաբառ (առնվազն 12 նիշ)՝ ")
        if len(pw) < 12:
            sys.exit("Գաղտնաբառը կարճ է")
        db.x("INSERT INTO staff(email,name,password_hash,role,created_at) VALUES(?,?,?,?,?) ON CONFLICT(email) DO UPDATE SET password_hash=excluded.password_hash, role=excluded.role, active=1",
             (a.email.lower(), a.name or a.email, hash_password(pw), a.role, now_iso()))
    print(f"Աշխատակից {a.email} ({a.role}) պատրաստ է")


def cmd_run(a):
    app = make()
    app.run(host=a.host, port=a.port, threaded=True, debug=False)


def cmd_worker(a):
    from app.worker import Worker
    app = make()
    with app.app_context():
        Worker(app.extensions["apaga_db"], app.extensions["apaga_storage"], app.extensions["apaga_cfg"]).loop()


def cmd_reconcile(a):
    from app.worker import Worker
    app = make()
    print(Worker(app.extensions["apaga_db"], app.extensions["apaga_storage"], app.extensions["apaga_cfg"]).reconcile())


def cmd_backup(a):
    """SQLite online backup API (համահունչ snapshot աշխատող համակարգից) + պահոցի ֆայլերը մեկ tar.gz-ում։"""
    app = make()
    cfg = app.extensions["apaga_cfg"]
    out_dir = Path(a.out or cfg.BACKUP_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = out_dir / f"apaga-backup-{ts}.tar.gz"
    with tempfile.TemporaryDirectory() as td:
        snap = Path(td) / "apaga.sqlite3"
        src = sqlite3.connect(cfg.DATABASE_PATH)
        dst = sqlite3.connect(snap)
        with dst:
            src.backup(dst)
        src.close()
        dst.close()
        with tarfile.open(target, "w:gz") as tar:
            tar.add(snap, arcname="db/apaga.sqlite3")
            tar.add(cfg.STORAGE_ROOT, arcname="storage")
    days = app.extensions["apaga_db"].get_setting("retention", {}).get("backups_days")
    if days:
        cutoff = datetime.now(timezone.utc).timestamp() - days * 86400
        for f in out_dir.glob("apaga-backup-*.tar.gz"):
            if f.stat().st_mtime < cutoff and f != target:
                f.unlink()
    print(target)


def cmd_restore(a):
    """Վերականգնում․ նախկին բազան և պահոցը պահվում են *.before-restore-* անուններով։"""
    from app.config import Config
    cfg = Config()
    src = Path(a.file)
    with tempfile.TemporaryDirectory() as td:
        with tarfile.open(src, "r:gz") as tar:
            tar.extractall(td, filter="data")
        db_new = Path(td) / "db" / "apaga.sqlite3"
        st_new = Path(td) / "storage"
        if not db_new.exists() or not st_new.exists():
            sys.exit("Պահուստը ամբողջական չէ")
        chk = sqlite3.connect(db_new)
        ok = chk.execute("PRAGMA integrity_check").fetchone()[0]
        chk.close()
        if ok != "ok":
            sys.exit(f"Պահուստի բազան վնասված է՝ {ok}")
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        dbp, stp = Path(cfg.DATABASE_PATH), Path(cfg.STORAGE_ROOT)
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(dbp) + suffix)
            if p.exists():
                p.rename(str(p) + f".before-restore-{ts}")
        if stp.exists():
            stp.rename(str(stp) + f".before-restore-{ts}")
        dbp.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(db_new, dbp)
        shutil.copytree(st_new, stp)
    print("Վերականգնված է", src)


def cmd_retention(a):
    from app.retention import apply_retention, find_candidates
    app = make()
    db = app.extensions["apaga_db"]
    r = db.get_setting("retention", {})
    for label, days, rows in find_candidates(db, r):
        print(f"{label}: {'սահմանված չէ' if days is None else str(days) + ' օր'} — {len(rows)}")
    if a.apply:
        print("Անանունացված՝", apply_retention(db, app.extensions["apaga_storage"], r, None))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init").set_defaults(f=cmd_init)
    sub.add_parser("migrate").set_defaults(f=cmd_migrate)
    s = sub.add_parser("create-admin")
    s.add_argument("email")
    s.add_argument("--name")
    s.add_argument("--role", default="admin", choices=["reviewer", "manager", "admin"])
    s.add_argument("--if-empty", action="store_true", help="Ստեղծել սկզբնական ադմին միայն աշխատակիցների դատարկ աղյուսակի դեպքում")
    s.set_defaults(f=cmd_create_admin)
    s = sub.add_parser("run")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    s.set_defaults(f=cmd_run)
    sub.add_parser("worker").set_defaults(f=cmd_worker)
    sub.add_parser("reconcile").set_defaults(f=cmd_reconcile)
    s = sub.add_parser("backup")
    s.add_argument("--out")
    s.set_defaults(f=cmd_backup)
    s = sub.add_parser("restore")
    s.add_argument("file")
    s.set_defaults(f=cmd_restore)
    s = sub.add_parser("retention")
    s.add_argument("--apply", action="store_true")
    s.set_defaults(f=cmd_retention)
    a = p.parse_args()
    a.f(a)


if __name__ == "__main__":
    main()
