"""Where connectors keep raw files (a call's transcript, an email thread as fetched, a post's media).

``STORAGE_BACKEND`` chooses:

- ``local``: a folder (``STORAGE_PATH``, default ``./data/objects``); mount a volume there in a container.
- ``s3``: any S3-compatible store: AWS S3, MinIO, Cloudflare R2, Supabase Storage's S3 endpoint.
  ``S3_BUCKET``, and for anything but AWS ``S3_ENDPOINT_URL``; keys in ``S3_ACCESS_KEY_ID`` and
  ``S3_SECRET_ACCESS_KEY`` (or the usual AWS variables), optional ``S3_REGION`` and ``S3_PREFIX``.
  Needs the ``s3`` extra (boto3).
- ``none``: nothing is kept; connectors that need raw files say so in doctor.

Paths are relative, '/'-separated, and may not climb out of the store.
"""

from __future__ import annotations

import posixpath
import re
from pathlib import Path

_SAFE = re.compile(r"^[A-Za-z0-9._@=+\-][A-Za-z0-9._@=+\-/]*$")


class StorageError(RuntimeError):
    pass


def clean_path(path):
    path = str(path).strip().lstrip("/")
    normal = posixpath.normpath(path)
    if not path or normal.startswith("..") or normal == "." or not _SAFE.match(normal) or "//" in path:
        raise StorageError(f"not a safe storage path: {path!r}")
    return normal


class Storage:
    kind = "base"

    def put(self, path, data: bytes, content_type=None) -> str:
        raise NotImplementedError

    def get(self, path) -> bytes:
        raise NotImplementedError

    def exists(self, path) -> bool:
        raise NotImplementedError

    def list(self, prefix="") -> list:
        raise NotImplementedError

    def check(self):
        """Raises if the store cannot be used. Writes nothing."""
        self.list("")

    def describe(self):
        return self.kind


class NoStorage(Storage):
    kind = "none"

    def put(self, path, data, content_type=None):
        raise StorageError("no storage is configured (STORAGE_BACKEND=none)")

    def get(self, path):
        raise StorageError("no storage is configured (STORAGE_BACKEND=none)")

    def exists(self, path):
        return False

    def list(self, prefix=""):
        return []


class LocalStorage(Storage):
    kind = "local"

    def __init__(self, root):
        self.root = Path(root).resolve()

    def _file(self, path):
        target = (self.root / clean_path(path)).resolve()
        if self.root not in target.parents:
            raise StorageError(f"not a safe storage path: {path!r}")
        return target

    def put(self, path, data, content_type=None):
        target = self._file(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + ".part")
        temporary.write_bytes(data)
        temporary.replace(target)
        return clean_path(path)

    def get(self, path):
        try:
            return self._file(path).read_bytes()
        except FileNotFoundError:
            raise StorageError(f"no such object: {path}") from None

    def exists(self, path):
        return self._file(path).is_file()

    def list(self, prefix=""):
        if not self.root.exists():
            return []
        base = self.root / clean_path(prefix) if prefix else self.root
        if not base.exists():
            return []
        return sorted(str(p.relative_to(self.root).as_posix()) for p in base.rglob("*")
                      if p.is_file() and not p.name.endswith(".part"))

    def check(self):
        self.root.mkdir(parents=True, exist_ok=True)
        if not self.root.is_dir():
            raise StorageError(f"{self.root} is not a folder")

    def describe(self):
        return f"local folder {self.root}"


class S3Storage(Storage):
    kind = "s3"

    def __init__(self, bucket, prefix="", client=None, endpoint_url=None, region=None, access_key=None, secret_key=None):
        if not bucket:
            raise StorageError("S3_BUCKET is not set")
        self.bucket, self.endpoint_url = bucket, endpoint_url
        self.prefix = clean_path(prefix) + "/" if prefix else ""
        if client is None:
            try:
                import boto3
            except ImportError:
                raise StorageError("S3 storage needs boto3: pip install 'context-engine[s3]'") from None
            client = boto3.client("s3", endpoint_url=endpoint_url or None, region_name=region or None,
                                  aws_access_key_id=access_key or None, aws_secret_access_key=secret_key or None)
        self.client = client

    def _key(self, path):
        return self.prefix + clean_path(path)

    def put(self, path, data, content_type=None):
        extra = {"ContentType": content_type} if content_type else {}
        self.client.put_object(Bucket=self.bucket, Key=self._key(path), Body=data, **extra)
        return clean_path(path)

    def get(self, path):
        try:
            return self.client.get_object(Bucket=self.bucket, Key=self._key(path))["Body"].read()
        except Exception as error:
            if _not_found(error):
                raise StorageError(f"no such object: {path}") from None
            raise

    def exists(self, path):
        try:
            self.client.head_object(Bucket=self.bucket, Key=self._key(path))
            return True
        except Exception as error:
            if _not_found(error):
                return False
            raise

    def list(self, prefix=""):
        keys, token = [], None
        full = self.prefix + (clean_path(prefix) if prefix else "")
        while True:
            kwargs = {"Bucket": self.bucket, "Prefix": full}
            if token:
                kwargs["ContinuationToken"] = token
            page = self.client.list_objects_v2(**kwargs)
            keys += [item["Key"][len(self.prefix):] for item in page.get("Contents") or []]
            if not page.get("IsTruncated"):
                return keys
            token = page.get("NextContinuationToken")

    def check(self):
        self.client.list_objects_v2(Bucket=self.bucket, Prefix=self.prefix, MaxKeys=1)

    def describe(self):
        where = self.endpoint_url or "AWS"
        return f"s3://{self.bucket}/{self.prefix} at {where}"


def _not_found(error):
    code = str(getattr(error, "response", {}).get("Error", {}).get("Code", ""))
    return code in ("404", "NoSuchKey", "NotFound")


def storage_from_settings(settings):
    if settings.storage_backend == "none":
        return NoStorage()
    if settings.storage_backend == "s3":
        env = settings.get
        return S3Storage(
            settings.s3_bucket, settings.s3_prefix, endpoint_url=settings.s3_endpoint_url, region=settings.s3_region,
            access_key=settings.s3_access_key_id or env("AWS_ACCESS_KEY_ID"),
            secret_key=settings.s3_secret_access_key or env("AWS_SECRET_ACCESS_KEY"),
        )
    return LocalStorage(settings.storage_path)
