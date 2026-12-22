import asyncio
import time
from datetime import datetime, timedelta, timezone

from . import inbox
from .config import Fault, allowed, check
from .r2_backend import remote
from .security import label

DENIED = "资料不存在或无访问权限"
HELP = "资料 帮助｜目录 [页]｜搜索 关键词 [页]｜分类 类别 [页]｜详情 编号｜下载 编号｜状态 任务号｜取消 任务号"
ADMIN = "QQ列表 [页]｜导入 候选号｜容量｜健康｜复核 任务号｜下架 编号 确认"
EDIT = "回复单个文件后发 资料 归档｜设置分类 编号 分类｜设置标签 编号 标签"


def brief(f):
    day = datetime.fromtimestamp(f["created"], timezone(timedelta(hours=8))).strftime(
        "%Y-%m-%d"
    )
    return f"#{f['id']} {f['name']} · {f['category']} · {f['size']} B · {day} READY"


def page_num(value):
    n = int(value)
    check(1 <= n <= 100000, "BAD_PAGE")
    return n


class Commands:
    def __init__(self, worker, groups):
        self.w = worker
        self.groups = groups
        self.rates = {}
        self.scan_lock = asyncio.Lock()

    def throttle(self, g, u):
        ts = int(time.monotonic() / 60)
        if self.rates.get("minute") != ts:
            self.rates = {"minute": ts}
        for key, limit in ((g, 100), ((g, u), 20)):
            count = self.rates.get(key, 0)
            check(count < limit, "RATE_LIMIT")
            self.rates[key] = count + 1

    async def handle(self, g, u, text, reply_id=None):
        if not allowed(self.w.c, g, u):
            return None
        try:
            self.throttle(g, u)
            check(len(text) <= 180, "TOO_LONG")
            admin = await self.w.qq.member(g, u)
            return await self.execute(g, u, admin, text.split() or ["帮助"], reply_id)
        except Fault as e:
            if e.code == "NO_QQ_LIST":
                return "官方适配器未提供旧群文件枚举。管理员可使用 /资料 待导入 或回复带附件的消息。"
            if e.code == "PRIVATE_REQUIRED":
                return "请先私聊本机器人发送 /资料 接收，再于 90 秒内在此群重新请求下载。如仍失败请管理员核对身份绑定。"
            if e.code == "AUTH_DENIED":
                return DENIED
            if e.code in ("QQ_ACTION_FAILED", "QQ_UNSUPPORTED"):
                return "QQ 接口不可用或不支持，请管理员核对适配器和权限"
            return "操作未完成 " + e.code
        except (ValueError, IndexError, OverflowError):
            return "参数有误，请查看 /资料 帮助"
        except TimeoutError:
            return "请求超时，请稍后重试"
        except Exception:
            return "操作失败，请管理员检查服务"

    async def execute(self, g, u, admin, parts, reply):
        w = self.w
        c, db, qq = w.c, w.db, w.qq
        gid = self.groups[g]
        cmd, *args = parts
        if cmd == "帮助":
            tips = ["先私聊机器人发送 /资料 接收，再回群下载"] if c.official else []
            if admin and c.inbox_enabled:
                tips.append("待导入 [页]｜导入 候选号")
            return "\n".join(
                tips
                + [HELP]
                + ([EDIT] if admin or c.allow_self_archive else [])
                + ([ADMIN] if admin else [])
            )
        if cmd in (
            "复核",
            "待导入",
            "健康",
            "容量",
            "QQ列表",
            "导入",
            "下架",
            "发布公开",
            "删除归档",
        ):
            check(admin)
        if cmd in ("发布公开", "删除归档"):
            return "已禁用公开发布和删除"
        if cmd == "复核":
            check(w.store and not w.error, "R2_UNAVAILABLE")
            await db.run(db.recheck, gid, u, args[0])
            w.wake.set()
            return "已排队复核，请查询原任务状态。"
        if cmd == "健康":
            msg = await db.run(db.health, gid)
            if w.warned:
                msg += f"，容量告警 {w.warned}%"
            if not c.source_hosts:
                msg += "，未配置 QQ 下载域名"
            return msg + "，R2 " + (w.error or "已核对清单")
        if cmd == "容量":
            usage = await db.run(db.usage, None if u in c.admin_qq_ids else gid)
            cap = c.storage_quota_bytes if u in c.admin_qq_ids else c.group_quota_bytes
            scope = "全库" if u in c.admin_qq_ids else "本群（另受总额度限制）"
            return f"{scope}，单位 B，已用 {usage[0]}，预留 {usage[1]}，未核对 {usage[2]}，剩余 {max(0, cap - sum(usage))}/{cap}"
        if cmd in ("状态", "取消"):
            return await db.run(db.status, gid, u, admin, args[0], cmd == "取消")
        if cmd in ("QQ列表", "待导入"):
            page = page_num(args[0] if args else 1)
            check(not self.scan_lock.locked(), "BUSY")
            async with self.scan_lock:
                items = (
                    await asyncio.to_thread(inbox.scan, c, w.temp.parent, g)
                    if cmd == "待导入"
                    else await asyncio.wait_for(qq.scan(g), 25)
                )
            n = c.search_page_size
            rows = await db.run(db.candidates, gid, items[(page - 1) * n : page * n])
            return f"候选第 {page} 页（15 分钟有效，仅接口可见范围）\n" + (
                "\n".join(f"{i} {s['name']} {s['size']} B" for i, s in rows)
                or "本页无可导入文件"
            )
        if cmd in ("归档", "导入"):
            check(admin or c.allow_self_archive)
            if w.error or (cmd == "归档" and not c.source_hosts) or c.require_scan:
                return (
                    ("暂不可归档 " + (w.error or "请检查域名或扫描配置"))
                    if admin
                    else "暂不可归档"
                )
            if cmd == "导入":
                s = await db.run(db.candidate, gid, int(args[0]))
                if s.get("kind") == "inbox":
                    check(c.inbox_enabled)
                else:
                    await qq.verify(g, s)
            else:
                check(not args, "REPLY_REQUIRED")
                s = await qq.reply(g, reply)
                check(admin or s["owner"] == u)
            job = await db.run(db.submit, gid, u, s)
            w.wake.set()
            return f"任务 {job}\n/资料 状态 {job}"
        if cmd in ("目录", "搜索", "分类"):
            page = 1
            if args and (len(args) > 1 or cmd == "目录") and args[-1].isdigit():
                page = page_num(args.pop())
            term = " ".join(args)
            check(len(term) <= 64 and (term or cmd == "目录"), "BAD_QUERY")
            rows = await db.run(db.query, gid, term, page, cmd == "分类")
            return f"第 {page} 页\n" + ("\n".join(map(brief, rows)) or "本页无结果")
        if cmd in ("设置分类", "设置标签", "下架"):
            field = {"设置分类": "category", "设置标签": "tags", "下架": "status"}[cmd]
            value = label(" ".join(args[1:]), 60)
            if field == "status":
                check(value == "确认", "CONFIRM_REQUIRED")
                value = "HIDDEN"
            await db.run(db.edit, gid, u, admin, int(args[0]), field, value)
            return "已更新"
        if cmd not in ("详情", "下载"):
            return "请查看 /资料 帮助"
        f = await db.run(db.get, gid, int(args[0].lstrip("#")))
        if cmd == "详情":
            return brief(f) + "\n标签 " + (f["tags"] or "无") + "，限本群，未经病毒扫描"
        check(w.store and not w.error, "R2_UNAVAILABLE")
        if c.official:
            qq.recipient(u)
        try:
            if not await remote(w.store.head, f):
                await db.run(db.missing, f["blob"])
                raise Fault("OBJECT_MISSING")
        except Fault as e:
            if e.code == "INTEGRITY_MISMATCH":
                await db.run(db.missing, f["blob"])
            raise
        await qq.member(g, u)
        f = await db.run(db.get, gid, f["id"])
        url = await remote(w.store.sign, f, c.download_ttl_seconds)
        try:
            await qq.private(
                u,
                f"资料 #{f['id']}，{c.download_ttl_seconds} 秒有效，请勿转发。附件未扫描。\n{url}",
            )
        except Exception:
            await db.run(db.log, gid, u, "DOWNLOAD", str(f["id"]), "DM_FAILED")
            return "私聊发送失败，请先联系机器人或管理员，再重新请求下载。"
        await db.run(db.log, gid, u, "DOWNLOAD", str(f["id"]))
        return "短期下载链接已提交私聊发送，请查收。"
