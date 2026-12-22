"""QQ 官方 WS 版。群操作只信当前事件，私聊只能建立短时接收窗口。"""

import asyncio
import re
import time
from contextvars import ContextVar

from .config import Fault, allowed, check
from .security import filename, safe_url

current = ContextVar("library_event", default=None)


def field(obj, name, default=None):
    return (
        obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)
    )


class Official:
    def __init__(self, c, bot):
        self.c, self.bot = c, bot
        self.windows = {}
        self.links = {}
        self.seen = {}

    def recent(self, store, key, value, ttl, limit=512):
        now = time.monotonic()
        for k in list(store):
            if store[k][0] <= now:
                del store[k]
        check(len(store) < limit, "BUSY")
        store[key] = (now + ttl, value)

    def fresh(self, event, scope):
        from datetime import datetime

        raw = event.message_obj.raw_message
        mid = field(raw, "id")
        check(mid and str(mid) == str(event.message_obj.message_id))
        ts = field(raw, "timestamp")
        check(ts)
        at = ts if isinstance(ts, datetime) else datetime.fromisoformat(str(ts))
        check(at.tzinfo and abs(time.time() - at.timestamp()) <= 90)
        check((scope, mid) not in self.seen)
        self.recent(self.seen, (scope, mid), True, 120, 4096)

    def enter(self, event, g, u):
        raw = event.message_obj.raw_message
        check(
            allowed(self.c, g, u)
            and event.bot is self.bot
            and field(raw, "group_openid") == g
            and field(field(raw, "author"), "member_openid") == u
        )
        self.fresh(event, g)
        return current.set((g, u, time.monotonic(), raw))

    def receive(self, event, u):
        raw = event.message_obj.raw_message
        check(
            re.fullmatch(self.c.pattern, u)
            and event.bot is self.bot
            and not field(raw, "group_openid")
            and field(field(raw, "author"), "user_openid") == u
            and field(raw, "id")
        )
        self.fresh(event, None)
        self.recent(self.windows, u, (raw.id, event.post_c2c_message), 90)
        asyncio.get_running_loop().call_later(91, self.expire, self.windows, u)

    @staticmethod
    def expire(store, key):
        if store.get(key, (0,))[0] <= time.monotonic():
            store.pop(key, None)

    async def member(self, g, u):
        ctx = current.get()
        check(
            ctx
            and ctx[:2] == (g, u)
            and time.monotonic() - ctx[2] < 60
            and allowed(self.c, g, u)
        )
        return u in self.c.admin_qq_ids

    async def scan(self, g):
        raise Fault("NO_QQ_LIST")

    async def reply(self, g, mid):
        raw = current.get()[3]
        check(str(field(raw, "message_type")) == "103" and mid, "REPLY_REQUIRED")
        elements = field(raw, "msg_elements") or []
        check(elements, "REPLY_REQUIRED")
        quote = elements[0]
        ref = field(raw, "message_reference")
        ids = [
            str(v)
            for v in (
                field(ref, "message_id"),
                field(quote, "id") or field(quote, "message_id"),
            )
            if v
        ]
        check(
            ids
            and set(ids) == {str(mid)}
            and len(str(mid)) < 256
            and "?" not in str(mid),
            "REPLY_REQUIRED",
        )
        attachments = field(quote, "attachments") or []
        check(len(attachments) == 1, "REPLY_REQUIRED")
        a = attachments[0]
        name = filename(self.c, field(a, "filename") or field(a, "name"))
        n = int(field(a, "size") or 0)
        check(0 <= n <= self.c.max_file_bytes, "SIZE_LIMIT")
        url = field(a, "url", "")
        if url.startswith("//"):
            url = "https:" + url
        safe_url(url, self.c.source_hosts)
        key = (g, str(mid), name)
        self.recent(self.links, key, url, 600, 100)
        asyncio.get_running_loop().call_later(601, self.expire, self.links, key)
        return dict(
            name=name,
            message=str(mid),
            owner="",
            size=n or self.c.max_file_bytes,
            estimate=not n,
            kind="official",
        )

    async def verify(self, g, s):
        await self.url(g, s)

    async def url(self, g, s):
        key = (g, s["message"], s["name"])
        self.expire(self.links, key)
        check(key in self.links, "REPLY_AGAIN")
        return self.links[key][1]

    def recipient(self, u):
        dest = self.c.bindings.get(u, u)
        check(
            dest == u
            and dest not in self.c.bindings.values()
            or self.c.bindings.get(u) == dest
        )
        self.expire(self.windows, dest)
        check(dest in self.windows, "PRIVATE_REQUIRED")
        return dest

    async def private(self, u, text):
        dest = self.recipient(u)
        _, (mid, send) = self.windows.pop(dest)
        r = await asyncio.wait_for(
            send(openid=dest, msg_id=mid, msg_seq=2, msg_type=0, content=text), 15
        )
        check(field(r, "id"), "DM_FAILED")
