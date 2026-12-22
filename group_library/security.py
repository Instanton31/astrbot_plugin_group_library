import asyncio
import codecs
import hashlib
import ipaddress
import re
import shutil
import socket
import unicodedata

import aiohttp
from yarl import URL

from .config import Fault, check


def label(s, limit=120):
    s = unicodedata.normalize("NFKC", str(s)).strip()
    check(
        0 < len(s) <= limit
        and not any(unicodedata.category(ch).startswith("C") for ch in s)
        and not any(ch in s for ch in '\\/:*?"<>|[]&')
        and ".." not in s
        and not s.startswith("."),
        "BAD_NAME",
    )
    return s


def filename(c, name):
    name = label(name)
    check(
        "." in name
        and name.rsplit(".", 1)[1].lower() in c.allowed_extensions
        and not re.search(
            r"\.(exe|bat|scr|dll|cmd|com|js|vbs|docm|xlsm|ps1|html?)\.", name, re.I
        ),
        "TYPE_DENIED",
    )
    return name


def inspect_file(c, path, name):
    ext = filename(c, name).rsplit(".", 1)[1].lower()
    sig = {
        "pdf": b"%PDF-",
        "zip": b"PK\x03\x04",
        "png": b"\x89PNG\r\n\x1a\n",
        "jpg": b"\xff\xd8\xff",
        "jpeg": b"\xff\xd8\xff",
        "webp": b"RIFF",
    }
    with path.open("rb") as f:
        h = f.read(4096)
        if ext in sig:
            check(
                h.startswith(sig[ext]) and (ext != "webp" or h[8:12] == b"WEBP"),
                "TYPE_DENIED",
            )
        else:
            check(
                not h.startswith((b"MZ", b"\x7fELF", b"PK\x03\x04", b"%PDF-")),
                "TYPE_DENIED",
            )
            if ext == "ipynb":
                check(h.lstrip().startswith(b"{"), "TYPE_DENIED")
            decoder = codecs.getincrementaldecoder("utf8")()
            f.seek(0)
            tail = ""
            try:
                while True:
                    block = f.read(262144)
                    text = tail + decoder.decode(block, final=not block)
                    check(
                        "\0" not in text
                        and not re.search(
                            r"<\s*(?:!doctype|html|script|svg|iframe|body|object|embed)\b",
                            text,
                            re.I,
                        ),
                        "TYPE_DENIED",
                    )
                    if not block:
                        break
                    tail = text[-100:]
            except UnicodeError:
                raise Fault("TYPE_DENIED") from None
    check(not c.require_scan, "SCAN_UNAVAILABLE")


def safe_url(url, hosts):
    try:
        check(
            isinstance(url, str)
            and len(url) <= 8192
            and not re.search(r"[\s\\\x00-\x1f]", url),
            "URL_DENIED",
        )
        target = URL(url, encoded=True)
        host = target.raw_host or ""
        check(
            target.scheme == "https"
            and target.port == 443
            and host in hosts
            and re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}", host)
            and target.user is None
            and not target.fragment,
            "URL_DENIED",
        )
        return target
    except (ValueError, UnicodeError):
        raise Fault("URL_DENIED") from None


class PublicResolver(aiohttp.abc.AbstractResolver):
    async def resolve(self, host, port=0, family=socket.AF_INET):
        rows = await asyncio.get_running_loop().getaddrinfo(
            host, port, family=socket.AF_INET, type=socket.SOCK_STREAM
        )
        result = []
        for fam, _, proto, _, addr in rows:
            ip = ipaddress.ip_address(addr[0])
            check(
                ip.version == 4
                and ip.is_global
                and not ip.is_multicast
                and not ip.is_reserved,
                "URL_DENIED",
            )
            result.append(
                dict(
                    hostname=host,
                    host=str(ip),
                    port=port,
                    family=fam,
                    proto=proto,
                    flags=socket.AI_NUMERICHOST,
                )
            )
        check(result, "URL_DENIED")
        return result

    async def close(self):
        pass


def space(c, path, n):
    check(shutil.disk_usage(path.parent).free >= c.min_free_disk_bytes + n, "DISK_LOW")


async def stream(c, response, path, expected):
    if expected is None:
        expected = response.content_length
        check(expected and expected > 0, "SIZE_REQUIRED")
    check(
        response.content_length in (None, expected) and expected <= c.max_file_bytes,
        "SIZE_MISMATCH",
    )
    check(
        response.headers.get("Content-Encoding", "identity") == "identity",
        "TYPE_DENIED",
    )
    size = 0
    digest = hashlib.sha256()
    with path.open("wb") as f:
        async for block in response.content.iter_chunked(262144):
            size += len(block)
            check(size <= min(expected, c.max_file_bytes), "SIZE_LIMIT")
            space(c, path, len(block))
            digest.update(block)
            await asyncio.to_thread(f.write, block)
    check(size == expected and size > 0, "SIZE_MISMATCH")
    return digest.hexdigest(), size


async def download(c, url, path, n):
    space(c, path, n or c.max_file_bytes)
    connector = aiohttp.TCPConnector(
        resolver=PublicResolver(), family=socket.AF_INET, use_dns_cache=False
    )
    async with aiohttp.ClientSession(
        connector=connector,
        trust_env=False,
        auto_decompress=False,
        cookie_jar=aiohttp.DummyCookieJar(),
        headers={"Accept-Encoding": "identity"},
    ) as session:
        for _ in range(4):
            target = safe_url(url, c.source_hosts)
            async with session.get(target, allow_redirects=False) as r:
                if r.status in (301, 302, 303, 307, 308):
                    url = str(target.join(URL(r.headers["Location"], encoded=True)))
                    continue
                if r.status in (404, 410):
                    raise Fault("SOURCE_EXPIRED", True)
                if r.status == 429 or r.status >= 500:
                    raise Fault("SOURCE_BUSY", True)
                check(r.status == 200, "SOURCE_DENIED")
                return await stream(c, r, path, n)
        raise Fault("URL_DENIED")
