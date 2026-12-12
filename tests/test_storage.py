import io

import pytest
from conftest import make_settings

from ai_knowledge_graph.core.storage import (
    LocalStorage,
    NoStorage,
    S3Storage,
    StorageError,
    clean_path,
    storage_from_settings,
)


def test_local_round_trip(tmp_path):
    store = LocalStorage(tmp_path / "objects")
    store.check()
    assert store.put("dummy/notes/1.json", b"{}", "application/json") == "dummy/notes/1.json"
    assert store.get("dummy/notes/1.json") == b"{}"
    assert store.exists("dummy/notes/1.json") and not store.exists("dummy/notes/2.json")
    store.put("dummy/notes/2.json", b"[]")
    assert store.list("dummy") == ["dummy/notes/1.json", "dummy/notes/2.json"]
    with pytest.raises(StorageError):
        store.get("dummy/none.json")


@pytest.mark.parametrize("path", ["../escape", "a/../../b", "", "/", "a//b", "a b", "."])
def test_paths_cannot_climb_out(path):
    with pytest.raises(StorageError):
        clean_path(path)


def test_local_refuses_escapes(tmp_path):
    with pytest.raises(StorageError):
        LocalStorage(tmp_path).put("../x", b"1")


class FakeS3:
    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body, **extra):
        self.objects[(Bucket, Key)] = Body

    def get_object(self, Bucket, Key):
        if (Bucket, Key) not in self.objects:
            raise Missing()
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}

    def head_object(self, Bucket, Key):
        if (Bucket, Key) not in self.objects:
            raise Missing()

    def list_objects_v2(self, Bucket, Prefix, MaxKeys=1000, ContinuationToken=None):
        keys = sorted(k for b, k in self.objects if b == Bucket and k.startswith(Prefix))
        start = int(ContinuationToken or 0)
        page = keys[start:start + 2]
        more = start + 2 < len(keys)
        return {"Contents": [{"Key": k} for k in page], "IsTruncated": more, "NextContinuationToken": str(start + 2)}


class Missing(Exception):
    response = {"Error": {"Code": "NoSuchKey"}}


def test_s3_with_prefix_and_paging():
    client = FakeS3()
    store = S3Storage("raw", prefix="engine", client=client)
    for n in range(5):
        store.put(f"dummy/{n}.json", b"x")
    assert ("raw", "engine/dummy/0.json") in client.objects
    assert store.list("dummy") == [f"dummy/{n}.json" for n in range(5)]
    assert store.exists("dummy/1.json") and not store.exists("dummy/9.json")
    with pytest.raises(StorageError):
        store.get("dummy/9.json")
    store.check()


def test_backend_from_settings(tmp_path):
    assert isinstance(storage_from_settings(make_settings(STORAGE_BACKEND="none")), NoStorage)
    assert isinstance(storage_from_settings(make_settings(STORAGE_PATH=str(tmp_path))), LocalStorage)
    with pytest.raises(StorageError, match="S3_BUCKET"):
        storage_from_settings(make_settings(STORAGE_BACKEND="s3"))
