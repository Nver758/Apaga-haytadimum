"""Կցորդների ստուգում (OWASP File Upload)․ ընդլայնում, իրական տեսակ (magic bytes),
բացվելու հնարավորություն, ակտիվ բովանդակություն, չափեր, էջեր, անվտանգ նախադիտում,
վնասաբեր ֆայլերի ստուգում (ClamAV clamd)։"""
import io
import socket
import struct
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageOps

Image.MAX_IMAGE_PIXELS = 60_000_000

IMAGE_EXT = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp"}
PDF_EXT = {"pdf": "application/pdf"}

FIELD_POLICY = {
    # field_key → թույլատրված տեսակներ
    "gpa_file": {"exts": {**IMAGE_EXT, **PDF_EXT}, "label": "JPG, JPEG, PNG, WebP կամ PDF"},
    "cv_file": {"exts": dict(PDF_EXT), "label": "PDF", "max_files": 1},
}
DEFAULT_POLICY = {"exts": {**IMAGE_EXT, **PDF_EXT}, "label": "JPG, JPEG, PNG, WebP կամ PDF"}


class FileRejected(Exception):
    pass


def policy_for(field_key):
    return FIELD_POLICY.get(field_key, DEFAULT_POLICY)


def sniff(head: bytes):
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head.lstrip()[:5] == b"%PDF-":
        return "application/pdf"
    if head[4:12] in (b"ftypheic", b"ftypheix", b"ftypmif1", b"ftyphevc"):
        return "image/heic"
    if head.startswith(b"MZ") or head.startswith(b"\x7fELF") or head.startswith(b"#!"):
        return "application/x-executable"
    low = head[:512].lower()
    if b"<svg" in low or b"<html" in low or b"<script" in low or b"<!doctype" in low:
        return "text/html"
    if head.startswith(b"PK\x03\x04"):
        return "application/zip"
    return "application/octet-stream"


def validate_file(path, orig_name, field_key, max_pdf_pages):
    """Վերադարձնում է dict(mime, kind, pages)։ Սխալի դեպքում՝ FileRejected հայերեն պատճառով։"""
    pol = policy_for(field_key)
    ext = Path(orig_name or "").suffix.lower().lstrip(".")
    with open(path, "rb") as f:
        head = f.read(2048)
    real = sniff(head)
    if real == "image/heic" or ext in ("heic", "heif"):
        raise FileRejected("HEIC/HEIF ձևաչափը դեռ չի ընդունվում։ Հեռախոսում լուսանկարը պահիր JPG ձևաչափով "
                           "(iPhone՝ Կարգավորումներ → Տեսախցիկ → Ձևաչափեր → «Առավել համատեղելի») կամ կցիր PDF։")
    if real in ("application/x-executable", "text/html", "application/zip"):
        raise FileRejected("Այս տեսակի ֆայլը չի ընդունվում (ծրագիր, HTML/SVG կամ արխիվ)։ Կցիր " + pol["label"] + "։")
    if ext not in pol["exts"]:
        raise FileRejected(f"«.{ext or '?'}» ընդլայնումը չի ընդունվում։ Թույլատրված է՝ {pol['label']}։")
    if pol["exts"][ext] != real:
        raise FileRejected("Ֆայլի բովանդակությունը չի համապատասխանում ընդլայնմանը (հնարավոր է վնասված կամ անվանափոխված ֆայլ)։")
    if real == "application/pdf":
        pages = _check_pdf(path, max_pdf_pages)
        return {"mime": real, "kind": "pdf", "pages": pages}
    _check_image(path)
    return {"mime": real, "kind": "image", "pages": 1}


def _check_image(path):
    try:
        with Image.open(path) as im:
            im.verify()
        with Image.open(path) as im:
            im.load()
            if im.width < 50 or im.height < 50:
                raise FileRejected("Պատկերը չափազանց փոքր է ընթեռնելու համար։")
    except FileRejected:
        raise
    except Image.DecompressionBombError:
        raise FileRejected("Պատկերի չափսերը չափազանց մեծ են։")
    except Exception:
        raise FileRejected("Պատկերը հնարավոր չէ բացել․ ֆայլը կարող է վնասված լինել։")


def _check_pdf(path, max_pages):
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError
    raw = Path(path).read_bytes()
    for marker in (b"/JavaScript", b"/JS ", b"/JS(", b"/Launch", b"/EmbeddedFile", b"/RichMedia", b"/XFA"):
        if marker in raw:
            raise FileRejected("PDF-ը պարունակում է ակտիվ բովանդակություն (սկրիպտ կամ ներդրված ֆայլ) և չի ընդունվում։ Պահիր այն որպես սովորական PDF կամ կցիր լուսանկար։")
    try:
        r = PdfReader(io.BytesIO(raw), strict=False)
        if r.is_encrypted:
            raise FileRejected("PDF-ը գաղտնաբառով պաշտպանված է։ Կցիր առանց գաղտնաբառի տարբերակ։")
        n = len(r.pages)
        if n == 0:
            raise FileRejected("PDF-ում էջեր չկան։")
    except FileRejected:
        raise
    except (PdfReadError, Exception):
        raise FileRejected("PDF-ը հնարավոր չէ բացել․ ֆայլը կարող է վնասված լինել։")
    if n > max_pages:
        raise FileRejected(f"PDF-ը ունի {n} էջ․ թույլատրված է առավելագույնը {max_pages}։")
    return n


def make_preview(path, kind, max_side=1600):
    """Անվտանգ նախադիտում՝ մեր կողմից ռաստերացված PNG (ոչ բնօրինակը)։ Վերադարձնում է bytes կամ None։"""
    try:
        if kind == "image":
            with Image.open(path) as im:
                im = ImageOps.exif_transpose(im)
                im = im.convert("RGB")
                im.thumbnail((max_side, max_side))
                buf = io.BytesIO()
                im.save(buf, "PNG", optimize=True)
                return buf.getvalue()
        if kind == "pdf":
            with tempfile.TemporaryDirectory() as td:
                out = Path(td) / "p"
                subprocess.run(["pdftoppm", "-png", "-r", "80", "-f", "1", "-l", "1", "-scale-to", str(max_side), path, str(out)],
                               check=True, timeout=30, capture_output=True)
                files = sorted(Path(td).glob("p*.png"))
                return files[0].read_bytes() if files else None
    except Exception:
        return None
    return None


# ---------------- վնասաբեր ֆայլերի ստուգում ----------------

class ScanUnavailable(Exception):
    pass


def scan_file(cfg, path):
    """Վերադարձնում է 'clean' | 'infected' | 'dev_unscanned'։ Սկաների բացակայության դեպքում՝ ScanUnavailable։"""
    if cfg.SCANNER == "dev-skip":
        return "dev_unscanned"
    if cfg.SCANNER != "clamd":
        raise ScanUnavailable("Սկաները կարգավորված չէ (SCANNER)")
    try:
        if cfg.CLAMD_SOCKET:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.connect(cfg.CLAMD_SOCKET)
        else:
            s = socket.create_connection((cfg.CLAMD_HOST, cfg.CLAMD_PORT), timeout=30)
        s.settimeout(60)
        with s:
            s.sendall(b"zINSTREAM\0")
            with open(path, "rb") as f:
                while True:
                    b = f.read(65536)
                    if not b:
                        break
                    s.sendall(struct.pack("!L", len(b)) + b)
            s.sendall(struct.pack("!L", 0))
            resp = b""
            while not resp.endswith(b"\0"):
                part = s.recv(4096)
                if not part:
                    break
                resp += part
    except OSError as e:
        raise ScanUnavailable(f"clamd անհասանելի է՝ {type(e).__name__}")
    text = resp.decode(errors="replace").strip("\0").strip()
    if text.endswith("OK"):
        return "clean"
    if "FOUND" in text:
        return "infected"
    raise ScanUnavailable("clamd-ի անհասկանալի պատասխան")
