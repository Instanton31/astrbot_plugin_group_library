"""实装 AstrBot 4.30.3 类，模拟 QQ 事件。无线上账户，无网络。"""

import asyncio
import importlib
import itertools
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import yaml


def test_entry(tmp_path, monkeypatch):
    monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path))
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root.parent))
    monkeypatch.chdir(tmp_path)
    for key in ("R2_ENDPOINT", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"):
        monkeypatch.delenv(key, raising=False)
    pytest.importorskip("astrbot")
    from astrbot.core.platform.sources.qqofficial.qqofficial_platform_adapter import (
        MessageType,
        PatchedC2CMessage,
        PatchedGroupMessage,
        PlatformMetadata,
        QQOfficialMessageEvent,
        QQOfficialPlatformAdapter,
    )
    from astrbot.core.star.star import star_map
    from astrbot.core.star.updater import _PluginUpdater as PluginUpdater

    PluginUpdater.validate_plugin_metadata(
        yaml.safe_load((root / "metadata.yaml").read_text("utf8")), "metadata.yaml"
    )
    mod = importlib.import_module(root.name + ".main")
    assert star_map[mod.__name__].star_cls_type is mod.Library
    schema = json.loads((root / "_conf_schema.json").read_text("utf8"))
    config = mod.AstrBotConfig(
        config_path=str(tmp_path / "library.json"), schema=schema
    )
    assert dict(config) == json.loads((root / "config.example.json").read_text("utf8"))
    config.update(
        enabled=True,
        platform_id="test",
        allowed_group_ids=["G"],
        admin_qq_ids=["A"],
        inbox_enabled=True,
        source_hosts=["cdn.example"],
    )
    plugin = mod.Library(None, config)
    bot = object()
    messages = itertools.count()

    async def event(text, member="A", platform="test", private=False, quote=False):
        mid = str(next(messages))
        payload = dict(
            id=mid,
            content="资料 " + text,
            timestamp=datetime.now(UTC).isoformat(),
            author={"member_openid": member, "user_openid": member},
        )
        if quote:
            payload.update(
                message_type=103,
                msg_elements=[
                    dict(
                        id="original",
                        attachments=[
                            dict(
                                filename="讲义.txt",
                                size=6,
                                url="https://cdn.example/t",
                                content_type="text/plain",
                            )
                        ],
                    )
                ],
            )
        if private:
            raw = PatchedC2CMessage(None, None, payload)
        else:
            payload.update(group_openid="G")
            raw = PatchedGroupMessage(None, None, payload)
        obj = await QQOfficialPlatformAdapter._parse_from_qqofficial(
            raw, MessageType.FRIEND_MESSAGE if private else MessageType.GROUP_MESSAGE
        )
        meta = PlatformMetadata(name="qq_official", description="mock", id=platform)
        return QQOfficialMessageEvent(obj.message_str, obj, meta, mid, bot)

    async def send(ev):
        return "".join([x.chain[0].text async for x in plugin.library(ev)])

    async def exercise():
        for other in ("other1", "other2"):
            assert not await send(await event("帮助", platform=other))
        assert plugin.commands is None
        assert "搜索" in await send(await event("帮助"))
        assert "R2_CONFIG" in await send(await event("健康"))
        assert "未提供" in await send(await event("QQ列表"))
        assert "无访问权限" in await send(await event("归档", "B"))
        w = plugin.commands.w
        from test_library import DATA, Store

        w.store = Store()
        await w.refresh()
        group = w.temp.parent / "inbox" / "G"
        group.mkdir(parents=True)
        (group / "外尔.txt").write_bytes(DATA)
        assert "外尔" in await send(await event("待导入"))
        assert "任务" in await send(await event("导入 1"))
        assert await w.step()
        assert "外尔" in await send(await event("搜索 外尔", "B"))
        assert "先私聊" in await send(await event("下载 1", "B"))
        assert not w.store.signed
        private = await event("接收", "B", private=True)
        private.post_c2c_message = AsyncMock(return_value=SimpleNamespace(id="sent"))
        assert "窗口" in await send(private)
        assert "先私聊" in await send(await event("下载 1", "C"))
        out = await send(await event("下载 1", "B"))
        assert "PRIVATE" not in out and "已提交" in out
        args = private.post_c2c_message.await_args.kwargs
        assert args["openid"] == "B" and "PRIVATE_BEARER" in args["content"]
        assert "先私聊" in await send(await event("下载 1", "B"))
        ev = await event("归档", quote=True)
        assert "任务" in await send(ev)
        assert "任务" not in await send(ev)
        security = importlib.import_module(root.name + ".group_library.security")

        async def fetch(c, url, p, n):
            import hashlib

            assert url == "https://cdn.example/t"
            p.write_bytes(DATA)
            return hashlib.sha256(DATA).hexdigest(), len(DATA)

        monkeypatch.setattr(security, "download", fetch)
        assert await w.step()
        assert "讲义" in await send(await event("搜索 讲义", "B"))
        assert w.store.puts == 1
        assert not await send(private)
        assert not await send(await event("下载 1", "B", private=True))
        w.store = None
        await plugin.terminate()

    asyncio.run(exercise())
