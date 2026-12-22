import asyncio
import hashlib
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from group_library import security
from group_library.commands import DENIED, Commands
from group_library.config import Fault, allowed, settings
from group_library.job_worker import Worker
from group_library.maintenance import compare, copy_db
from group_library.qq_adapter import OneBot
from group_library.repository import Repository

DATA = "瞬子".encode()
SHA = hashlib.sha256(DATA).hexdigest()
FILE = dict(
    file_name="外尔 Weyl.txt", file_id="ref", file_size=len(DATA), busid=7, uploader=2
)


class API:
    def __init__(self):
        self.api = self
        self.messages = []
        self.left = False
        self.dm_fail = False
        self.urls = 0
        self.item = FILE.copy()

    async def call_action(self, action, **kw):
        act = action
        if act == "get_group_member_info":
            assert kw["no_cache"]
            return dict(
                group_id=kw["group_id"],
                user_id=0 if self.left else kw["user_id"],
                role="member",
            )
        if act == "get_msg":
            return dict(
                message_id=kw["message_id"],
                group_id=10,
                sender=dict(user_id=2),
                message=[dict(type="file", data=self.item)],
            )
        if act == "get_group_root_files":
            return dict(folders=[dict(folder_id="f")])
        if act == "get_group_files_by_folder":
            return dict(files=[self.item])
        if act == "get_group_file_url":
            assert kw["busid"] == 7
            self.urls += 1
            return dict(url="https://download.example/mock")
        if act == "send_private_msg":
            if self.dm_fail:
                raise RuntimeError("sensitive")
            self.messages.append((kw["user_id"], kw["message"][0]["data"]["text"]))
            return {"message_id": 9}
        raise AssertionError(act)


class Store:
    target = "test"

    def __init__(self):
        self.objects = {}
        self.puts = 0
        self.signed = 0

    def inventory(self):
        return {k: len(v) for k, v in self.objects.items()}

    def head(self, b):
        return b["object_key"] in self.objects

    def upload(self, b, p, name):
        assert b["object_key"] not in self.objects
        self.puts += 1
        self.objects[b["object_key"]] = p.read_bytes()

    def verify(self, b):
        if hashlib.sha256(self.objects[b["object_key"]]).hexdigest() != b["sha"]:
            raise Fault("INTEGRITY_MISMATCH")

    def sign(self, b, ttl):
        assert ttl == 300
        self.signed += 1
        return "PRIVATE_BEARER"


@pytest.fixture
def env(tmp_path, monkeypatch):
    c = settings(
        dict(
            enabled=True,
            adapter="aiocqhttp",
            platform_id="mock",
            bot_qq_id="3",
            allowed_group_ids=["10", "20"],
            admin_qq_ids=["1"],
            source_hosts=["download.example"],
            allow_self_archive=True,
        )
    )
    db = Repository(tmp_path / "db.sqlite3", c)
    groups = db.transaction(db.init)
    api = API()
    store = Store()
    worker = Worker(c, db, OneBot(c, api), store, tmp_path)
    asyncio.run(worker.refresh())

    async def download(c, url, p, n):
        p.write_bytes(DATA)
        return SHA, len(DATA)

    monkeypatch.setattr(security, "download", download)
    return SimpleNamespace(
        w=worker,
        db=db,
        c=c,
        cmd=Commands(worker, groups),
        api=api,
        store=store,
        g=groups["10"],
        other=groups["20"],
        path=tmp_path,
    )


def run(coro):
    return asyncio.run(coro)


def cmd(e, text, u="1", g="10"):
    return run(e.cmd.handle(g, u, text, "42"))


def submit(e):
    msg = cmd(e, "归档", "2")
    assert msg.startswith("任务 "), msg
    return msg.split()[1]


def test_roundtrip(env):
    e = env
    j = submit(e)
    assert submit(e) == j
    assert "QUEUED" in cmd(e, f"状态 {j}", "2")
    assert run(e.w.step())
    assert "READY" in cmd(e, f"状态 {j}")
    assert "外尔" in cmd(e, "搜索 weYL 1")
    assert "#1" in cmd(e, "搜索 外")
    assert "无结果" in cmd(e, "搜索 %")
    assert "无结果" in cmd(e, "目录 2")
    assert "已更新" in cmd(e, "设置标签 1 引力")
    assert "#1" in cmd(e, "搜索 引力")
    assert "已更新" in cmd(e, "设置分类 1 几何", "2")
    assert "#1" in cmd(e, "分类 几何")
    assert "私聊" in cmd(e, "下载 1", "2")
    assert e.api.messages[-1][0] == 2 and "PRIVATE_BEARER" in e.api.messages[-1][1]
    assert cmd(e, "下架 1 确认", "2") == DENIED
    assert "已更新" in cmd(e, "下架 1 确认")
    assert cmd(e, "下载 1") == DENIED and len(e.store.objects) == 1


def test_auth(env):
    e = env
    assert cmd(e, "归档", "4") == DENIED
    for name in ("容量", "健康", "导入 1", "发布公开 1", "删除归档 1", "QQ列表"):
        assert cmd(e, name, "2") == DENIED
    assert cmd(e, "目录", g="30") is None
    j = submit(e)
    assert cmd(e, "状态 " + j, "4") == DENIED
    assert cmd(e, "归档", g="20") == DENIED
    e.api.left = True
    run(e.w.step())
    assert not e.store.puts and not e.api.urls
    assert not allowed(settings({}), "10", "1")


def test_download_denials(env):
    e = env
    submit(e)
    run(e.w.step())
    assert cmd(e, "下载 1", g="20") == DENIED
    assert "无结果" in cmd(e, "目录", g="20")
    e.api.left = True
    assert cmd(e, "下载 1") == DENIED and e.store.signed == 0
    e.api.left = False
    e.api.dm_fail = True
    msg = cmd(e, "下载 1")
    assert "失败" in msg and "PRIVATE" not in msg
    e.store.objects.clear()
    assert "MISSING" in cmd(e, "下载 1")
    assert cmd(e, "详情 1") == DENIED


def test_candidates_and_dedup(env):
    e = env
    submit(e)
    run(e.w.step())
    assert "1 外尔" in cmd(e, "QQ列表 1")
    assert "INVALID" in cmd(e, "导入 1", g="20")
    e.api.item["file_name"] = "不同.txt"
    assert "CHANGED" in cmd(e, "导入 1")
    assert "不同" in cmd(e, "QQ列表")
    assert "任务" in cmd(e, "导入 2")
    run(e.w.step())
    assert e.store.puts == 1
    assert "已用 6，" in cmd(e, "容量")
    assert "不同" in cmd(e, "QQ列表", g="20")
    assert "任务" in cmd(e, "导入 3", g="20")
    run(e.w.step())
    assert (
        len(e.store.objects) == 2
        and len({key.split("/")[1] for key in e.store.objects}) == 2
    )


def test_crash_after_upload(env, monkeypatch):
    e = env
    j = submit(e)
    with monkeypatch.context() as patch:
        patch.setattr(
            e.db, "finish", lambda *a: (_ for _ in ()).throw(asyncio.CancelledError())
        )
        with pytest.raises(asyncio.CancelledError):
            run(e.w.step())
    assert "未核对 6" in cmd(e, "容量")
    assert "无结果" in cmd(e, "目录")
    e.db.transaction(e.db.init)
    run(e.w.refresh())
    run(e.w.step())
    assert "READY" in cmd(e, "状态 " + j) and e.api.urls == e.store.puts == 1
    assert not list(e.path.glob("*.part"))


@pytest.mark.parametrize(
    "cause",
    [Fault("SOURCE_EXPIRED", True), Fault("SOURCE_BUSY", True), TimeoutError()],
)
def test_refresh_url(env, monkeypatch, cause):
    e = env
    j = submit(e)
    with monkeypatch.context() as patch:
        patch.setattr(security, "download", AsyncMock(side_effect=cause))
        run(e.w.step())
    assert "RETRY_WAIT" in cmd(e, "状态 " + j)
    assert not list(e.path.glob("*.part")) and e.store.puts == 0
    e.db.transaction(lambda db: db.execute("UPDATE jobs SET retry_at=0"))
    run(e.w.step())
    assert e.api.urls == 2 and "READY" in cmd(e, "状态 " + j)


def test_unconfirmed_full(env, monkeypatch):
    e = env
    e.c.max_attempts = 1
    e.c.storage_quota_bytes = 6
    submit(e)
    monkeypatch.setattr(
        e.store, "verify", lambda b: (_ for _ in ()).throw(RuntimeError("private"))
    )
    run(e.w.step())
    assert "未核对 6" in cmd(e, "容量") and "无结果" in cmd(e, "目录")
    assert "private" not in cmd(e, "健康")
    assert "QUOTA" in cmd(e, "归档")


def test_queue_cancel(env):
    e = env
    e.c.max_pending = 1
    j = submit(e)
    assert "FULL" in cmd(e, "归档")
    assert "已取消" in cmd(e, "取消 " + j)
    assert not run(e.w.step())
    assert "预留 0" in cmd(e, "容量")


def test_concurrent_budget_and_unknown(env):
    e = env
    e.c.storage_quota_bytes = 10
    e.store.objects["foreign"] = b"1234"
    run(e.w.refresh())

    async def race():
        return await asyncio.gather(
            *(e.cmd.handle("10", "2", "归档", str(i)) for i in range(6))
        )

    result = run(race())
    assert sum("QUOTA" in s for s in result) == 5
    assert e.db.transaction(e.db.usage) == (0, 6, 4)


def test_backup(env):
    e = env
    j = submit(e)
    run(e.w.step())
    copy_db(e.db.path, e.path / "backup")
    copy_db(e.path / "backup", e.path / "restored")
    with pytest.raises(FileExistsError):
        copy_db(e.db.path, e.path / "restored")
    db = Repository(e.path / "restored", e.c)
    db.transaction(db.init)
    assert db.transaction(db.query, e.g, "外", 1)
    assert not db.transaction(db.query, e.other, "外", 1)
    assert "READY" in db.transaction(db.status, e.g, "2", False, j)
    assert compare(db.path, e.store, True)
    e.store.objects.clear()
    assert not compare(db.path, e.store)


def test_search_10k(env):
    e = env
    submit(e)
    run(e.w.step())

    def fill(db):
        for i in range(1, 10000):
            db.execute(
                """INSERT INTO jobs(id,gid,actor,source,idem,stage,reserved,created,updated)
              VALUES(?,?,'2','{}',?,'READY',0,1,1)""",
                (str(i), e.g, str(i)),
            )
            db.execute(
                "INSERT INTO files(gid,blob,job,name,uploader,created,updated) VALUES(?,1,?,?,'2',1,1)",
                (e.g, str(i), f"外尔{i}.txt"),
            )

    e.db.transaction(fill)
    times = []
    for i in range(20):
        start = time.perf_counter()
        assert e.db.transaction(e.db.query, e.g, "外尔", 1 + 49 * i)
        times.append((time.perf_counter() - start) * 1000)
    print(f"10k records 20 queries p95={sorted(times)[18]:.1f} ms")
