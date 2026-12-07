"""Կարգավորումներ՝ միջավայրի փոփոխականներից (.env.example-ում նկարագրված)։"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path):
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def _bool(name, default=False):
    v = os.environ.get(name)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


class Config:
    def __init__(self, **overrides):
        _load_dotenv(BASE_DIR / ".env")
        e = os.environ.get
        self.APP_ENV = e("APP_ENV", "development")  # development | test | production
        self.SECRET_KEY = e("SECRET_KEY", "")
        self.DATABASE_PATH = e("DATABASE_PATH", str(BASE_DIR / "var" / "apaga.sqlite3"))
        self.STORAGE_BACKEND = e("STORAGE_BACKEND", "local")
        self.STORAGE_ROOT = e("STORAGE_ROOT", str(BASE_DIR / "var" / "storage"))
        self.BACKUP_DIR = e("BACKUP_DIR", str(BASE_DIR / "var" / "backups"))
        self.PUBLIC_BASE_URL = e("PUBLIC_BASE_URL", e("RENDER_EXTERNAL_URL", "http://localhost:8000")).rstrip("/")
        self.TIMEZONE = e("APP_TIMEZONE", "Asia/Yerevan")
        # Էլփոստ
        self.RUNNING_ON_RENDER = _bool("RENDER")
        self.EMAIL_BACKEND = e("EMAIL_BACKEND", "resend" if self.RUNNING_ON_RENDER else "file").strip().lower()
        self.EMAIL_FILE_DIR = e("EMAIL_FILE_DIR", str(BASE_DIR / "var" / "mail"))
        self.RESEND_API_KEY = e("RESEND_API_KEY", "").strip()
        self.SMTP_HOST = e("SMTP_HOST", "")
        self.SMTP_PORT = int(e("SMTP_PORT", "587"))
        self.SMTP_USER = e("SMTP_USER", "")
        self.SMTP_PASSWORD = e("SMTP_PASSWORD", "")
        self.SMTP_STARTTLS = _bool("SMTP_STARTTLS", True)
        self.EMAIL_FROM = e("EMAIL_FROM", "APAGA <no-reply@example.invalid>")
        # Telegram
        self.TELEGRAM_BOT_TOKEN = e("TELEGRAM_BOT_TOKEN", "")
        self.TELEGRAM_CHAT_IDS = [c.strip() for c in e("TELEGRAM_CHAT_IDS", "").split(",") if c.strip()]
        self.TELEGRAM_API_BASE = e("TELEGRAM_API_BASE", "https://api.telegram.org")
        # Զարգացման միջավայրում իրական ուղարկումը սկզբում անջատված է
        self.TELEGRAM_SEND_ENABLED = _bool("TELEGRAM_SEND_ENABLED", False)
        self.TELEGRAM_TIMEOUT = float(e("TELEGRAM_TIMEOUT", "10"))
        # Վնասաբեր ֆայլերի ստուգում
        self.SCANNER = e("SCANNER", "none")  # clamd | dev-skip | none
        self.CLAMD_HOST = e("CLAMD_HOST", "127.0.0.1")
        self.CLAMD_PORT = int(e("CLAMD_PORT", "3310"))
        self.CLAMD_SOCKET = e("CLAMD_SOCKET", "")
        # Worker
        self.WORKER_POLL_SECONDS = float(e("WORKER_POLL_SECONDS", "1"))
        self.WORKER_LEASE_SECONDS = int(e("WORKER_LEASE_SECONDS", "120"))
        self.RECONCILE_EVERY_SECONDS = int(e("RECONCILE_EVERY_SECONDS", "300"))
        # Հարցումների ընդհանուր սահման (ենթակառուցվածքի)
        self.MAX_REQUEST_MB = int(e("MAX_REQUEST_MB", "25"))
        self.SESSION_HOURS_APPLICANT = int(e("SESSION_HOURS_APPLICANT", "72"))
        self.SESSION_HOURS_STAFF = int(e("SESSION_HOURS_STAFF", "10"))
        self.COOKIE_SECURE = _bool("COOKIE_SECURE", self.APP_ENV == "production")
        self.TRUST_PROXY = _bool("TRUST_PROXY", False)
        for k, v in overrides.items():
            setattr(self, k, v)
        if not self.SECRET_KEY:
            if self.APP_ENV == "production":
                raise RuntimeError("SECRET_KEY-ը պարտադիր է արտադրական միջավայրում")
            self.SECRET_KEY = "dev-only-insecure-key"
        if self.APP_ENV == "production" and self.SCANNER == "dev-skip":
            raise RuntimeError("SCANNER=dev-skip արգելված է արտադրական միջավայրում")

    @property
    def telegram_configured(self):
        return bool(self.TELEGRAM_BOT_TOKEN and self.TELEGRAM_CHAT_IDS)
