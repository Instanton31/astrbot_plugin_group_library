"""仅处理指定平台实例的资料指令。"""

import asyncio
import os
import time

from astrbot.api import AstrBotConfig
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.message_components import Reply
from astrbot.api.star import Context, Star, StarTools

from .group_library.commands import Commands
from .group_library.config import allowed, settings
from .group_library.job_worker import Worker
from .group_library.official import Official, current
from .group_library.qq_adapter import OneBot
from .group_library.r2_backend import make_store
from .group_library.repository import Repository

NAME = "astrbot_plugin_group_library"


class Library(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.c = settings(config)
        self.lock = asyncio.Lock()
        self.commands = None
        self.guard = None
        self.closed = False

    async def start(self, bot):
        root = StarTools.get_data_dir(NAME)
        temp = root / "temp"
        if root.is_symlink() or temp.is_symlink():
            raise RuntimeError("UNSAFE_PATH")
        temp.mkdir(mode=0o700, exist_ok=True)
        if os.name == "posix":
            import fcntl

            root.chmod(0o700)
            temp.chmod(0o700)
            self.guard = (root / ".worker.lock").open("a")
            fcntl.flock(self.guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for path in temp.glob("archive-*.part"):
            if (
                not path.is_symlink()
                and path.is_file()
                and time.time() - path.stat().st_mtime > 86400
            ):
                path.unlink()
        db = Repository(root / "library.sqlite3", self.c)
        groups = await db.run(db.init)
        try:
            store = await asyncio.to_thread(make_store, self.c, root)
        except Exception:
            store = None
        worker = Worker(
            self.c,
            db,
            (Official if self.c.official else OneBot)(self.c, bot),
            store,
            temp,
        )
        self.commands = Commands(worker, groups)
        self.task = asyncio.create_task(worker.run())

    @filter.command("资料")
    async def library(self, event: AstrMessageEvent):
        """群内学术资料库，使用 资料 帮助 查看指令。"""
        g, u = str(event.get_group_id()), str(event.get_sender_id())
        c = self.c
        if not (
            c.enabled
            and c.platform_id
            and c.allowed_group_ids
            and c.admin_qq_ids
            and event.get_platform_name() == c.adapter
            and event.get_platform_id() == c.platform_id
        ):
            return
        parts = event.get_message_str().strip().split(maxsplit=1)
        text = parts[1] if len(parts) > 1 else ""
        private = c.official and not event.get_group_id() and text == "接收"
        if not private and not allowed(c, g, u):
            return
        if not c.official and str(event.message_obj.self_id) != c.bot_qq_id:
            return
        event.should_call_llm(False)
        token = None
        try:
            async with self.lock:
                if self.closed:
                    return
                if not self.commands:
                    await self.start(event.bot)
            qq = self.commands.w.qq
            if qq.bot is not event.bot:
                return
            if private:
                qq.receive(event, u)
                msg = "接收窗口已开启，请在 90 秒内回原群发送 /资料 下载 编号。"
            else:
                if c.official:
                    token = qq.enter(event, g, u)
                reply = next(
                    (p.id for p in event.get_messages() if isinstance(p, Reply)), None
                )
                msg = await self.commands.handle(g, u, text, reply)
        except Exception:
            msg = (
                "资料库不可用，请检查实例、事件字段、目录与依赖"
                if u in c.admin_qq_ids
                else None
            )
        finally:
            if token is not None:
                current.reset(token)
        if msg:
            yield event.plain_result(msg)

    async def terminate(self):
        async with self.lock:
            self.closed = True
            if self.commands:
                w = self.commands.w
                w.stopped = True
                w.wake.set()
                await asyncio.shield(self.task)
                if w.store:
                    w.store.client.close()
            if self.guard:
                self.guard.close()
