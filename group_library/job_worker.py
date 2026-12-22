import asyncio
import json
import os
import random
import tempfile
import time
from contextlib import suppress
from pathlib import Path

from . import inbox, security
from .config import Fault, allowed, check
from .r2_backend import remote


class Worker:
    def __init__(self, c, repo, qq, store, temp):
        self.c, self.db, self.qq, self.store, self.temp = c, repo, qq, store, temp
        self.wake = asyncio.Event()
        self.stopped = False
        self.checked = 0
        self.error = "R2_CONFIG" if not store else "CHECKING"
        self.warned = 0

    async def refresh(self):
        objects = await remote(self.store.inventory)
        await self.db.run(self.db.reconcile, self.store.target, objects)
        self.checked = time.monotonic()
        self.error = ""

    async def run(self):
        if not self.store:
            return
        while not self.stopped:
            self.wake.clear()
            try:
                if not self.checked or time.monotonic() - self.checked >= 3600:
                    await self.refresh()
                    await self.warn()
                if await self.step():
                    continue
            except Exception as e:
                self.error = e.code if isinstance(e, Fault) else "LOCAL_ERROR"
                self.checked = 0
                await asyncio.sleep(1)
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.wake.wait(), 30 if self.error else 3)

    async def warn(self):
        total = sum(await self.db.run(self.db.usage))
        ratio = total / self.c.storage_quota_bytes
        level = 95 if ratio >= 0.95 else 80 if ratio >= 0.8 else 0
        if level > self.warned and self.c.official:
            import logging

            logging.getLogger("astrbot").warning(
                "群资料库容量含预留已达 %d%%，请管理员核对", level
            )
        if level > self.warned and not self.c.official:
            for u in self.c.admin_qq_ids:
                with suppress(Exception):
                    await self.qq.private(
                        u, f"资料库占用含预留已达 {level}%，请核对容量。"
                    )
        self.warned = level

    async def authorize(self, g, u, s):
        if self.c.official:
            check(allowed(self.c, g, u) and u in self.c.admin_qq_ids)
            return
        admin = await self.qq.member(g, u)
        check(admin or (self.c.allow_self_archive and s["message"] and s["owner"] == u))

    async def process(self, j):
        db = self.db
        s = json.loads(j["source"])
        g, u = j["qq"], j["actor"]
        await self.authorize(g, u, s)
        security.filename(self.c, s["name"])
        check(not self.c.require_scan, "SCAN_UNAVAILABLE")
        check(s["size"] <= self.c.max_file_bytes, "SIZE_LIMIT")
        b = await db.run(db.blob, j["blob"]) if j["blob"] else None
        if j["verify_only"]:
            check(b and await remote(self.store.head, b), "OBJECT_MISSING")
        elif not b or not await remote(self.store.head, b):
            local = s.get("kind") == "inbox"
            if not local:
                await self.qq.verify(g, s)
                url = await self.qq.url(g, s)
            fd, p = tempfile.mkstemp(dir=self.temp, prefix="archive-", suffix=".part")
            os.close(fd)
            path = Path(p)
            try:
                if local:
                    sha, size = await asyncio.to_thread(
                        inbox.copy, self.c, self.temp.parent, g, s, path
                    )
                else:
                    sha, size = await asyncio.wait_for(
                        security.download(
                            self.c, url, path, None if s.get("estimate") else s["size"]
                        ),
                        self.c.source_download_timeout,
                    )
                await db.run(db.stage, j["id"], "HASHING")
                await asyncio.to_thread(security.inspect_file, self.c, path, s["name"])
                await self.authorize(g, u, s)
                b = await db.run(db.bind, j, sha, size)
                if not await remote(self.store.head, b):
                    await db.run(db.stage, j["id"], "UPLOADING")
                    await remote(self.store.upload, b, path, s["name"])
            finally:
                await asyncio.to_thread(path.unlink, missing_ok=True)
        await db.run(db.stage, j["id"], "VERIFYING")
        await remote(self.store.verify, b)
        await self.authorize(g, u, s)
        return await db.run(db.finish, j, b)

    async def step(self):
        db = self.db
        j = await db.run(db.claim)
        if not j:
            return False
        try:
            fid = await self.process(j)
            msg = f"READY 资料 #{fid}"
        except Exception as e:
            if isinstance(e, Fault):
                err = e
            elif isinstance(e, asyncio.TimeoutError):
                err = Fault("UPSTREAM_TIMEOUT", True)
            elif isinstance(e, security.aiohttp.ClientError):
                err = Fault("SOURCE_NETWORK", True)
            else:
                err = Fault("LOCAL_ERROR", True)
            delay = 0
            if err.retry and j["attempts"] + 1 < self.c.max_attempts:
                delay = min(5 * 6 ** j["attempts"], 120) + random.randint(0, 3)
            await db.run(db.fail, j, err.code, delay)
            if delay:
                return True
            msg = f"FAILED {err.code}"
        if not self.c.official:
            with suppress(Exception):
                await self.qq.member(j["qq"], j["actor"])
                await self.qq.private(j["actor"], f"资料任务 {j['id']} {msg}")
        await self.warn()
        return True
