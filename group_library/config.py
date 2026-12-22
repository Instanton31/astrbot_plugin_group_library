import json
import re
from pathlib import Path
from types import SimpleNamespace

SCHEMA = json.loads(
    (Path(__file__).resolve().parents[1] / "_conf_schema.json").read_text("utf8")
)
LIMITS = {
    "storage_quota_bytes": 10**11,
    "group_quota_bytes": 10**11,
    "max_file_bytes": 4 * 1024**3,
    "download_ttl_seconds": 900,
    "search_page_size": 50,
    "max_attempts": 8,
    "max_pending": 500,
    "source_download_timeout": 3600,
}


class Fault(Exception):
    def __init__(self, code, retry=False):
        self.code, self.retry = code, retry
        super().__init__(code)


def check(ok, code="AUTH_DENIED"):
    if not ok:
        raise Fault(code)


def settings(raw):
    values = {}
    for k, item in SCHEMA.items():
        default = item["default"]
        v = raw.get(k, default)
        check(type(v) is type(default), "CONFIG")
        if type(v) is int:
            check(0 < v <= LIMITS.get(k, 10**13), "CONFIG")
        if isinstance(v, list):
            v = frozenset(map(str, v))
        values[k] = v
    c = SimpleNamespace(**values)
    check(c.adapter in ("qq_official", "aiocqhttp"), "CONFIG")
    c.official = c.adapter == "qq_official"
    c.pattern = r"[a-zA-Z0-9_-]{1,128}" if c.official else r"[1-9][0-9]{0,17}"
    c.bindings = {}
    for item in c.c2c_bindings:
        a, sep, b = item.partition("=")
        check(
            sep
            and re.fullmatch(c.pattern, a)
            and re.fullmatch(c.pattern, b)
            and a not in c.bindings
            and b not in c.bindings.values(),
            "CONFIG",
        )
        c.bindings[a] = b
    if c.official:
        c.allow_self_archive = c.allow_group_admin = False
    for n in [*c.allowed_group_ids, *c.admin_qq_ids, c.bot_qq_id]:
        check(not n or re.fullmatch(c.pattern, n), "CONFIG")
    check("" not in c.allowed_group_ids | c.admin_qq_ids, "CONFIG")
    c.allowed_extensions = frozenset(c.allowed_extensions.split())
    check(
        c.allowed_extensions <= set(SCHEMA["allowed_extensions"]["default"].split()),
        "CONFIG",
    )
    return c


def allowed(c, g, u):
    return (
        c.enabled
        and c.platform_id
        and (c.official or c.bot_qq_id)
        and c.admin_qq_ids
        and g in c.allowed_group_ids
        and bool(re.fullmatch(c.pattern, u) and u not in ("None", "unknown"))
    )
