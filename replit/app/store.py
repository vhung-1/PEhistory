"""Versioned file store on Replit Object Storage (or a local folder for development and tests).

Layout under PREFIX (default "pehistory/"):
  versions/<version>/<name>.gz   one complete upload (dashboard HTML + the JSON data files)
  current.json                   pointer {"version", "asof", "uploaded_at", "files": {name: {bytes, sha256}}}

An upload writes every file of a new version first and moves the pointer last, so readers always
see one complete, validated version. Older versions beyond KEEP are deleted afterwards.
"""
from __future__ import annotations

import json
import os
import pathlib

PREFIX = os.environ.get("PEHISTORY_PREFIX", "pehistory/")
KEEP = int(os.environ.get("PEHISTORY_KEEP_VERSIONS", "10"))


class LocalBackend:
    def __init__(self, root: str):
        self.root = pathlib.Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _p(self, name: str) -> pathlib.Path:
        p = (self.root / name).resolve()
        if self.root.resolve() not in p.parents:
            raise ValueError("bad object name")
        return p

    def put(self, name: str, data: bytes) -> None:
        p = self._p(name)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(p)

    def get(self, name: str) -> bytes | None:
        p = self._p(name)
        return p.read_bytes() if p.exists() else None

    def list(self, prefix: str) -> list[str]:
        return sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*")
                      if p.is_file() and str(p.relative_to(self.root)).startswith(prefix)
                      and not p.name.endswith(".tmp"))

    def delete(self, name: str) -> None:
        p = self._p(name)
        if p.exists():
            p.unlink()


class ReplitBackend:
    """Replit Object Storage, as tested in REPLIT_HANDOFF.md §4 (explicit bucket id)."""

    def __init__(self):
        from replit.object_storage import Client  # provided on Replit (replit-object-storage)
        self.c = Client(bucket_id=os.environ["DEFAULT_OBJECT_STORAGE_BUCKET_ID"])

    def put(self, name: str, data: bytes) -> None:
        self.c.upload_from_bytes(name, data)

    def get(self, name: str) -> bytes | None:
        if not self.c.exists(name):
            return None
        return self.c.download_as_bytes(name)

    def list(self, prefix: str) -> list[str]:
        return sorted(o.name for o in self.c.list(prefix=prefix))

    def delete(self, name: str) -> None:
        self.c.delete(name)


def make_backend():
    local = os.environ.get("PEHISTORY_LOCAL_STORE")
    if local:
        return LocalBackend(local)
    return ReplitBackend()


class Store:
    def __init__(self, backend=None):
        self.b = backend or make_backend()

    def pointer(self) -> dict | None:
        raw = self.b.get(PREFIX + "current.json")
        return json.loads(raw) if raw else None

    def read(self, version: str, name: str) -> bytes | None:
        return self.b.get(f"{PREFIX}versions/{version}/{name}.gz")

    def publish(self, version: str, files: dict[str, bytes], pointer: dict) -> list[str]:
        """files: name -> gzip bytes. Writes the version, then the pointer, then prunes."""
        for name, gz in files.items():
            self.b.put(f"{PREFIX}versions/{version}/{name}.gz", gz)
        self.b.put(PREFIX + "current.json", json.dumps(pointer, indent=1).encode())
        return self.prune(keep_also=version)

    def versions(self) -> list[str]:
        vs = set()
        for n in self.b.list(PREFIX + "versions/"):
            parts = n[len(PREFIX + "versions/"):].split("/")
            if len(parts) == 2:
                vs.add(parts[0])
        return sorted(vs)

    def prune(self, keep_also: str | None = None) -> list[str]:
        vs = self.versions()
        drop = [v for v in vs[:-KEEP] if v != keep_also] if KEEP > 0 else []
        for v in drop:
            for n in self.b.list(f"{PREFIX}versions/{v}/"):
                self.b.delete(n)
        return drop
