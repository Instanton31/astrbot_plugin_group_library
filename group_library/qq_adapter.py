"""所有外部 ID 仅来自受信事件或 OneBot 查询。"""

import asyncio
from collections import deque

from .config import Fault, allowed, check
from .security import filename


class OneBot:
    def __init__(self, c, bot):
        self.c, self.bot = c, bot

    async def call(self, action, **kw):
        try:
            r = await asyncio.wait_for(
                self.bot.call_action(
                    action=action, self_id=int(self.c.bot_qq_id), **kw
                ),
                12,
            )
        except TimeoutError:
            raise Fault("UPSTREAM_TIMEOUT", True) from None
        except Exception:
            raise Fault("QQ_ACTION_FAILED", True) from None
        check(isinstance(r, dict), "QQ_UNSUPPORTED")
        if "retcode" in r:
            check(
                r["retcode"] == 0 and isinstance(r.get("data"), dict), "QQ_UNSUPPORTED"
            )
            r = r["data"]
        return r

    async def member(self, g, u):
        check(allowed(self.c, g, u))
        m = await self.call(
            "get_group_member_info", group_id=int(g), user_id=int(u), no_cache=True
        )
        check(
            str(m.get("user_id")) == u
            and str(m.get("group_id")) == g
            and m.get("role") in ("member", "admin", "owner")
        )
        return u in self.c.admin_qq_ids or (
            self.c.allow_group_admin and m["role"] in ("owner", "admin")
        )

    def source(self, d, g, folder="", message="", owner=""):
        check(str(d.get("group_id", g)) == g)
        fid = d.get("file_id") or d.get("id")
        check(
            fid
            and len(str(fid)) <= 256
            and not any(x in str(fid) for x in ("?", "http:", "https:")),
            "QQ_UNSUPPORTED",
        )
        n = int(d.get("file_size") or d.get("size") or 0)
        check(0 < n <= self.c.max_file_bytes, "SIZE_LIMIT")
        name = d.get("file_name") or d.get("name") or d.get("file")
        bus = d.get("busid")
        return dict(
            fid=str(fid),
            name=filename(self.c, name),
            size=n,
            owner=str(owner or d.get("uploader", "")),
            folder=folder,
            message=message,
            busid=int(bus) if bus is not None else None,
        )

    async def reply(self, g, mid):
        check(mid and str(mid).lstrip("-").isdigit(), "REPLY_REQUIRED")
        m = await self.call("get_msg", message_id=int(mid))
        check(
            str(m.get("group_id")) == g
            and str(m.get("message_id")) == str(mid)
            and m.get("message_type", "group") == "group"
        )
        owner = str(m.get("sender", {}).get("user_id", ""))
        check(owner.isdecimal() and str(m.get("user_id", owner)) == owner)
        parts = [p["data"] for p in m["message"] if p["type"] == "file"]
        check(len(parts) == 1, "REPLY_REQUIRED")
        return self.source(parts[0], g, message=str(mid), owner=owner)

    async def folder(self, g, f):
        args = dict(group_id=int(g))
        if f:
            r = await self.call("get_group_files_by_folder", **args, folder_id=f)
        else:
            r = await self.call("get_group_root_files", **args)
        check("files" in r or "folders" in r, "QQ_UNSUPPORTED")
        return r.get("files") or [], r.get("folders") or []

    async def scan(self, g):
        queue = deque([("", 0)])
        seen = set()
        items = []
        count = 0
        while queue and len(seen) < 40 and count < 1000:
            f, depth = queue.popleft()
            if f in seen:
                continue
            seen.add(f)
            files, folders = await self.folder(g, f)
            for d in files[: 1000 - count]:
                count += 1
                try:
                    items.append(self.source(d, g, f))
                except (Fault, ValueError, TypeError):
                    continue
            if depth < 4:
                for d in folders[:40]:
                    if d.get("folder_id"):
                        queue.append((str(d["folder_id"]), depth + 1))
        return items

    async def verify(self, g, s):
        if s["message"]:
            check(await self.reply(g, s["message"]) == s, "SOURCE_CHANGED")
        else:
            files, _ = await self.folder(g, s["folder"])
            check(
                any(
                    self.source(d, g, s["folder"]) == s
                    for d in files[:1000]
                    if str(d.get("file_id")) == s["fid"]
                ),
                "SOURCE_CHANGED",
            )

    async def url(self, g, s):
        args = dict(group_id=int(g), file_id=s["fid"])
        if s["busid"] is not None:
            args["busid"] = s["busid"]
        return (await self.call("get_group_file_url", **args))["url"]

    async def private(self, u, text):
        r = await self.call(
            "send_private_msg",
            user_id=int(u),
            message=[{"type": "text", "data": {"text": text}}],
        )
        check(r.get("message_id") is not None, "DM_FAILED")
