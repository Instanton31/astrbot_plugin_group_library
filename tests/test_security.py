import asyncio
import hashlib
import json
import socket
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlsplit

import pytest
from botocore.stub import ANY, Stubber

from group_library import inbox, security
from group_library.config import Fault, settings
from group_library.github_sync import catalog
from group_library.r2_backend import make_store, remote


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "https://127.0.0.1",
        "https://169.254.169.254/latest",
        "http://cdn.example",
        "https://cdn.example:123/",
        "https://cdn.example@localhost",
        "https://cdn.example.bad",
        "https://user@cdn.example",
        "https://cdn.example\\@other",
    ],
)
def test_url(url):
    with pytest.raises(Fault):
        security.safe_url(url, ["cdn.example"])


def test_redirect(monkeypatch, tmp_path):
    response = AsyncMock()
    response.__aenter__.return_value = SimpleNamespace(
        status=302, headers={"Location": "https://127.0.0.1/test"}
    )
    get = Mock(return_value=response)
    monkeypatch.setattr(security.aiohttp.ClientSession, "get", get)
    c = settings(dict(source_hosts=["cdn.example"], min_free_disk_bytes=1))
    with pytest.raises(Fault, match="URL_DENIED"):
        asyncio.run(
            security.download(c, "https://cdn.example/x", tmp_path / "file", 10)
        )
    assert get.call_count == 1


def test_dns(monkeypatch):
    async def exercise():
        loop = asyncio.get_running_loop()
        mock = AsyncMock()
        monkeypatch.setattr(loop, "getaddrinfo", mock)

        def addr(ip):
            return (socket.AF_INET, 1, 6, "", (ip, 443))

        mock.return_value = [addr("1.1.1.1")]
        resolver = security.PublicResolver()
        assert (await resolver.resolve("cdn.example", 443))[0]["host"] == "1.1.1.1"
        for ip in (
            "10.1.1.1",
            "169.254.169.254",
            "127.0.0.1",
            "224.0.0.1",
            "100.64.0.1",
        ):
            mock.return_value = [addr("1.1.1.1"), addr(ip)]
            with pytest.raises(Fault):
                await resolver.resolve("cdn.example", 443)

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("../x.txt", b"x"),
        ("a\r\n.txt", b"x"),
        ("file.html", b"x"),
        ("a.zip", b"x"),
        ("evil.exe.pdf", b"%PDF-"),
        ("t.pdf", b"MZ"),
        ("a.md", b"<script>"),
        ("a.py", b"\x7fELF"),
        ("xy.txt", b"\0"),
    ],
)
def test_filter(tmp_path, name, content):
    f = tmp_path / "file"
    f.write_bytes(content)
    with pytest.raises(Fault):
        security.inspect_file(settings({}), f, name)


def test_stream(tmp_path, monkeypatch):
    class Reader:
        async def iter_chunked(self, n):
            assert n == 262144
            for _ in range(20):
                yield b"x" * n

    n = 20 * 262144
    c = settings(dict(min_free_disk_bytes=1))
    r = SimpleNamespace(content_length=None, content=Reader(), headers={})
    p = tmp_path / "f"
    assert asyncio.run(security.stream(c, r, p, n))[1] == n
    with pytest.raises(Fault, match="SIZE_LIMIT"):
        asyncio.run(security.stream(c, r, p, n - 1))
    monkeypatch.setattr(
        security.shutil, "disk_usage", lambda path: SimpleNamespace(free=1)
    )
    with pytest.raises(Fault, match="DISK_LOW"):
        asyncio.run(security.stream(c, r, p, n))


def test_inbox(tmp_path):
    c = settings(
        dict(inbox_enabled=True, allowed_group_ids=["g"], min_free_disk_bytes=1)
    )
    folder = tmp_path / "inbox" / "g"
    folder.mkdir(parents=True)
    p = folder / "讲义.txt"
    p.write_bytes(b"123")
    row = inbox.scan(c, tmp_path, "g")[0]
    p.write_bytes(b"1234")
    with pytest.raises(Fault):
        inbox.copy(c, tmp_path, "g", row, tmp_path / "t")
    with pytest.raises(Fault):
        inbox.copy(c, tmp_path, "g", dict(row, name="../evil"), tmp_path / "t")
    with pytest.raises(Fault):
        inbox.scan(c, tmp_path, "x")


def test_catalog():
    row = dict(title="公开讲义", license="CC BY", tags=["数学"], approved=True)
    assert set(json.loads(catalog([row]))[0]) == {"title", "tags", "license"}
    for fields in (
        dict(title="123456"),
        dict(title="https://bad"),
        dict(approved=False),
        dict(group_id=3),
        dict(title="a.pdf"),
    ):
        with pytest.raises(Fault):
            catalog([row | fields])


def test_sdk(tmp_path, monkeypatch):
    for k, v in dict(
        R2_ENDPOINT="https://" + "0" * 32 + ".r2.cloudflarestorage.com",
        R2_ACCESS_KEY_ID="fixture",
        R2_SECRET_ACCESS_KEY="fixture",
    ).items():
        monkeypatch.setenv(k, v)
    store = make_store(settings(dict(bucket="fixture")))
    p = tmp_path / "file"
    p.write_bytes(b"test")
    sha = hashlib.sha256(b"test").hexdigest()
    obj = dict(
        object_key="groups/opaque/objects/" + sha, sha=sha, size=4, name="中文.txt"
    )
    signed = urlsplit(store.sign(obj, 300))
    assert signed.scheme == "https" and parse_qs(signed.query)["X-Amz-Expires"] == [
        "300"
    ]
    assert "%E4%B8%AD" in parse_qs(signed.query)["response-content-disposition"][0]
    with Stubber(store.client) as stub:
        params = dict(Bucket="fixture", Key=obj["object_key"])
        meta = {"sha256": sha, "size": "4"}
        stub.add_response(
            "put_object",
            {},
            dict(
                **params,
                Body=ANY,
                ContentLength=4,
                IfNoneMatch="*",
                Metadata=meta,
                ContentDisposition=ANY,
                ContentType="application/octet-stream",
            ),
        )
        stub.add_response("head_object", dict(ContentLength=4, Metadata=meta), params)
        stub.add_response("head_object", dict(ContentLength=3, Metadata=meta), params)
        stub.add_client_error("head_object", "NotFound", http_status_code=404)
        stub.add_client_error("head_object", "Denied", http_status_code=403)
        stub.add_client_error("head_object", "Busy", http_status_code=503)
        store.upload(obj, p, obj["name"])
        assert store.head(obj)
        with pytest.raises(Fault, match="INTEGRITY"):
            store.head(obj)
        assert not store.head(obj)
        for retry in (False, True):
            with pytest.raises(Fault) as e:
                asyncio.run(remote(store.head, obj))
            assert e.value.retry == retry
        stub.assert_no_pending_responses()
