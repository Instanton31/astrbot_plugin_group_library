"""同步 SDK 仅从后台线程调用。单次条件 PUT，不产生分片残留。"""

import hashlib
import json
import os
import re
import stat
from urllib.parse import quote

from .config import Fault, check


def credentials(root):
    """仅在未指定环境凭据时，加载同一容器用户持有的私有文件。"""
    if root is None or any(
        os.getenv(k)
        for k in ("R2_ENDPOINT", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")
    ):
        return os.environ
    check(os.name == "posix", "R2_CONFIG")
    fd = os.open(root / "r2.private.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "r", encoding="utf8") as f:
        st = os.fstat(fd)
        check(
            stat.S_ISREG(st.st_mode)
            and st.st_size < 8192
            and st.st_uid == os.geteuid()
            and not st.st_mode & 0o077
            and st.st_nlink == 1,
            "R2_CONFIG",
        )
        return json.load(f)


def make_store(c, root=None):
    import boto3
    from botocore.config import Config

    data = credentials(root)
    endpoint = data.get("R2_ENDPOINT", "")
    key = data.get("R2_ACCESS_KEY_ID")
    secret = data.get("R2_SECRET_ACCESS_KEY")
    check(
        key
        and secret
        and re.fullmatch(
            r"https://[0-9a-f]{32}(?:\.(?:eu|fedramp))?\.r2\.cloudflarestorage\.com",
            endpoint,
        )
        and re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", c.bucket),
        "R2_CONFIG",
    )
    client = boto3.session.Session().client(
        "s3",
        endpoint_url=endpoint,
        region_name="auto",
        aws_access_key_id=key,
        aws_secret_access_key=secret,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            connect_timeout=8,
            read_timeout=120,
            retries={"total_max_attempts": 1},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )
    return R2(client, c.bucket, endpoint)


class R2:
    def __init__(self, client, bucket, endpoint):
        self.client, self.bucket = client, bucket
        self.target = hashlib.sha256((endpoint + "/" + bucket).encode()).hexdigest()

    def inventory(self):
        pages = self.client.get_paginator("list_objects_v2").paginate(
            Bucket=self.bucket
        )
        result = {}
        for page in pages:
            for item in page.get("Contents", []):
                result[item["Key"]] = item["Size"]
                check(len(result) <= 100000, "INVENTORY_LIMIT")
        return result

    def head(self, b):
        try:
            r = self.client.head_object(Bucket=self.bucket, Key=b["object_key"])
        except Exception as e:
            if (
                getattr(e, "response", {})
                .get("ResponseMetadata", {})
                .get("HTTPStatusCode")
                == 404
            ):
                return False
            raise
        check(
            r["ContentLength"] == b["size"]
            and r["Metadata"].get("sha256") == b["sha"]
            and r["Metadata"].get("size") == str(b["size"]),
            "INTEGRITY_MISMATCH",
        )
        return True

    def upload(self, b, path, name):
        with path.open("rb") as body:
            self.client.put_object(
                Bucket=self.bucket,
                Key=b["object_key"],
                Body=body,
                ContentLength=b["size"],
                Metadata={"sha256": b["sha"], "size": str(b["size"])},
                IfNoneMatch="*",
                ContentType="application/octet-stream",
                ContentDisposition=attachment(name),
            )

    def verify(self, b):
        if not self.head(b):
            raise Fault("OBJECT_MISSING", True)
        h = hashlib.sha256()
        stream = self.client.get_object(Bucket=self.bucket, Key=b["object_key"])["Body"]
        try:
            for chunk in stream.iter_chunks(chunk_size=262144):
                h.update(chunk)
        finally:
            stream.close()
        check(h.hexdigest() == b["sha"], "INTEGRITY_MISMATCH")

    def sign(self, b, ttl):
        return self.client.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self.bucket,
                "Key": b["object_key"],
                "ResponseContentDisposition": attachment(b["name"]),
            },
            ExpiresIn=ttl,
            HttpMethod="GET",
        )


def attachment(name):
    return (
        'attachment; filename="download.'
        + name.rsplit(".", 1)[1].lower()
        + "\"; filename*=UTF-8''"
        + quote(name, safe="")
    )


async def remote(fn, *args):
    import asyncio

    try:
        return await asyncio.to_thread(fn, *args)
    except Fault:
        raise
    except Exception as e:
        status = (
            getattr(e, "response", {})
            .get("ResponseMetadata", {})
            .get("HTTPStatusCode", 0)
        )
        if status in (401, 403):
            raise Fault("R2_DENIED") from None
        raise Fault(
            "R2_UNAVAILABLE", status in (0, 408, 409, 412, 429) or status >= 500
        ) from None
