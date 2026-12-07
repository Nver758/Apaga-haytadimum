"""Մասնավոր ֆայլային պահոց։ Բանալիները պատահական են, հանրային URL չկա․
ֆայլերը տրամադրվում են միայն հավելվածի միջոցով՝ իրավունքի ստուգումից հետո։

LocalStorage-ը պետք է կանգնած լինի մշտական սկավառակի վրա (օր․ Render Persistent Disk,
Docker volume)։ S3-համատեղելի backend-ը նկարագրված է README-ում, բայց այս տարբերակում
իրականացված ու փորձարկված չէ։"""
import hashlib
import os
import secrets
from pathlib import Path


class StorageError(Exception):
    pass


class LocalStorage:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key):
        p = (self.root / key).resolve()
        if self.root not in p.parents:
            raise StorageError("անվավեր բանալի")
        return p

    @staticmethod
    def new_key(prefix):
        return f"{prefix}/{secrets.token_hex(2)}/{secrets.token_urlsafe(24)}"

    def put_stream(self, key, stream, chunk=1024 * 256, max_bytes=None):
        """Հոսքային գրում ժամանակավոր ֆայլ → atomic rename։ Վերադարձնում է (size, sha256)։"""
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".part")
        h = hashlib.sha256()
        size = 0
        try:
            with open(tmp, "wb") as out:
                while True:
                    b = stream.read(chunk)
                    if not b:
                        break
                    size += len(b)
                    if max_bytes is not None and size > max_bytes:
                        raise StorageError("too_large")
                    h.update(b)
                    out.write(b)
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp, p)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        return size, h.hexdigest()

    def put_bytes(self, key, data):
        import io
        return self.put_stream(key, io.BytesIO(data))

    def put_file(self, key, path):
        with open(path, "rb") as f:
            return self.put_stream(key, f)

    def open(self, key):
        return open(self._path(key), "rb")

    def local_path(self, key):
        return str(self._path(key))

    def exists(self, key):
        return self._path(key).exists()

    def delete(self, key):
        try:
            self._path(key).unlink()
        except FileNotFoundError:
            pass


def make_storage(cfg):
    if cfg.STORAGE_BACKEND == "local":
        return LocalStorage(cfg.STORAGE_ROOT)
    raise RuntimeError(f"Պահոցի '{cfg.STORAGE_BACKEND}' տեսակը այս տարբերակում իրականացված չէ")
