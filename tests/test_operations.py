import asyncio

import pytest
from test_library import DATA, cmd, submit
from test_library import env as env

from group_library.config import Fault, settings
from group_library.repository import Repository


def test_daemon(env):
    e = env

    async def exercise():
        runner = asyncio.create_task(e.w.run())
        try:
            answer = await e.cmd.handle("10", "2", "归档", "42")
            job = answer.split()[1]
            for _ in range(120):
                state = await e.db.run(e.db.status, e.g, "2", False, job)
                if "READY" in state:
                    break
                await asyncio.sleep(0.05)
            assert "READY" in state
        finally:
            e.w.stopped = True
            e.w.wake.set()
            await runner

    asyncio.run(exercise())
    assert e.store.puts == 1


def test_daily_and_group_limit(env):
    e = env
    e.c.per_user_daily_bytes = len(DATA) - 1
    assert "DAILY" in cmd(e, "归档")
    e.c.per_user_daily_bytes = 100
    e.c.group_quota_bytes = len(DATA) - 1
    assert "QUOTA" in cmd(e, "归档")
    assert not e.api.urls and e.store.puts == 0


def test_candidate_timeout(env):
    e = env
    assert "外尔" in cmd(e, "QQ列表")
    e.db.transaction(lambda db: db.execute("UPDATE candidates SET expires=0"))
    assert "INVALID" in cmd(e, "导入 1")


def test_rebind(env):
    e = env
    e.c.platform_id = "another"
    r = Repository(e.db.path, e.c)
    with pytest.raises(Fault, match="PLATFORM_CHANGED"):
        r.transaction(r.init)
    e.store.target = "elsewhere"
    with pytest.raises(Fault, match="BUCKET_CHANGED"):
        asyncio.run(e.w.refresh())


def test_policy(env):
    e = env
    e.c.require_scan = True
    assert "暂不可归档" in cmd(e, "归档")
    assert "禁用" in cmd(e, "删除归档 1")
    assert "禁用" in cmd(e, "发布公开 1")
    for _ in range(17):
        cmd(e, "目录")
    assert "RATE_LIMIT" in cmd(e, "目录")
    assert not e.api.urls and not e.store.puts
    with pytest.raises(Fault):
        settings(dict(storage_quota_bytes=100000000001))
    assert not settings(dict(allow_self_archive=True)).allow_self_archive


def test_mismatch_after_put(env, monkeypatch):
    e = env
    j = submit(e)

    def corrupt(b, p, name):
        e.store.objects[b["object_key"]] = b"x" * len(DATA)

    monkeypatch.setattr(e.store, "upload", corrupt)
    asyncio.run(e.w.step())
    assert "INTEGRITY_MISMATCH" in cmd(e, "状态 " + j)
    assert "无结果" in cmd(e, "目录")
    assert e.db.transaction(e.db.usage) == (0, 0, len(DATA))


def test_no_secret_in_sqlite(env):
    e = env
    submit(e)
    asyncio.run(e.w.step())
    cmd(e, "下载 1")
    dump = e.db.transaction(lambda db: "\n".join(db.iterdump()))
    assert "PRIVATE_BEARER" not in dump and "https://" not in dump


@pytest.mark.parametrize("missing", [True, False])
def test_recheck_when_full(env, monkeypatch, missing):
    e = env
    e.c.storage_quota_bytes = len(DATA)
    e.c.max_attempts = 1
    job = submit(e)

    def timeout(b):
        raise TimeoutError()

    with monkeypatch.context() as patch:
        patch.setattr(e.store, "verify", timeout)
        asyncio.run(e.w.step())
    assert e.db.transaction(e.db.usage) == (0, 0, len(DATA))
    if missing:
        e.store.objects.clear()
    assert "无访问权限" in cmd(e, "复核 " + job, "2")
    assert "无访问权限" in cmd(e, "复核 " + job, g="20")
    assert "已排队" in cmd(e, "复核 " + job)
    assert e.db.transaction(e.db.usage) == (0, 0, len(DATA))
    asyncio.run(e.w.step())
    assert e.api.urls == e.store.puts == 1
    assert ("OBJECT_MISSING" if missing else "READY") in cmd(e, "状态 " + job)
    assert e.db.transaction(e.db.usage) == (
        (0, 0, len(DATA)) if missing else (len(DATA), 0, 0)
    )
