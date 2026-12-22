"""每次操作占用一个短事务。只有归档 worker 能变更对象和清单。"""

import asyncio
import hashlib
import json
import sqlite3
import time
import unicodedata
import uuid
from contextlib import closing
from pathlib import Path

from .config import check

ACTIVE = "stage NOT IN ('READY','FAILED','CANCELLED')"
VISIBLE = """FROM files f JOIN blobs b ON b.gid=f.gid AND b.id=f.blob
 WHERE f.gid=? AND f.status='READY' AND b.state='READY' AND f.visibility='group_private'"""


def now():
    return int(time.time())


def norm(s):
    return unicodedata.normalize("NFKC", str(s)).casefold()


def encode(s):
    return json.dumps(s, ensure_ascii=False, sort_keys=True)


class Repository:
    def __init__(self, path, c):
        self.path, self.c = path, c

    async def run(self, func, *args):
        return await asyncio.to_thread(self.transaction, func, *args)

    def transaction(self, func, *args):
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            db.create_function("norm", 1, norm)
            db.execute("PRAGMA foreign_keys=ON")
            if func == self.init:
                check(
                    db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal",
                    "WAL_REQUIRED",
                )
            with db:
                db.execute("BEGIN IMMEDIATE")
                return func(db, *args)

    def init(self, db):
        db.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY, applied INTEGER)"
        )
        version = db.execute(
            "SELECT coalesce(max(version),0) FROM schema_migrations"
        ).fetchone()[0]
        scripts = sorted(Path(__file__).with_name("migrations").glob("*.sql"))
        check(version <= len(scripts), "NEWER_DATABASE")
        for i, path in enumerate(scripts, 1):
            if i <= version:
                continue
            for sql in path.read_text("utf8").split(";"):
                if sql.strip():
                    db.execute(sql)
            db.execute("INSERT INTO schema_migrations VALUES (?,?)", (i, now()))
        identity = encode([self.c.adapter, self.c.platform_id, self.c.bot_qq_id])
        row = db.execute("SELECT identity FROM platform_binding").fetchone()
        check(not row or row[0] == identity, "PLATFORM_CHANGED")
        db.execute("INSERT OR IGNORE INTO platform_binding VALUES(?)", (identity,))
        for group in self.c.allowed_group_ids:
            db.execute(
                "INSERT OR IGNORE INTO groups(qq,scope,created) VALUES(?,?,?)",
                (group, uuid.uuid4().hex, now()),
            )
        db.execute(
            f"UPDATE jobs SET stage='QUEUED' WHERE {ACTIVE} AND stage!='RETRY_WAIT'"
        )
        db.execute("DELETE FROM audit WHERE created<?", (now() - 90 * 86400,))
        return dict(db.execute("SELECT qq,id FROM groups"))

    def log(self, db, g, u, action, ref="", result="OK"):
        db.execute(
            "INSERT INTO audit(gid,actor,action,ref,outcome,created) VALUES(?,?,?,?,?,?)",
            (g, u, action, ref, result, now()),
        )

    def candidates(self, db, g, items):
        db.execute("DELETE FROM candidates WHERE expires<=?", (now(),))
        result = []
        for s in items:
            cid = db.execute(
                "INSERT INTO candidates(gid,source,expires) VALUES(?,?,?)",
                (g, encode(s), now() + 900),
            ).lastrowid
            result.append((cid, s))
        return result

    def candidate(self, db, g, cid):
        row = db.execute(
            "SELECT source FROM candidates WHERE id=? AND gid=? AND expires>?",
            (cid, g, now()),
        ).fetchone()
        check(row, "CANDIDATE_INVALID")
        return json.loads(row[0])

    def usage(self, db, g=None):
        condition, args = (" WHERE gid=?", (g,)) if g else ("", ())
        used, pending = db.execute(
            """SELECT coalesce(sum(CASE WHEN state='READY' THEN size ELSE 0 END),0),
        coalesce(sum(CASE WHEN state!='READY' THEN size ELSE 0 END),0) FROM blobs"""
            + condition,
            args,
        ).fetchone()
        reserved = db.execute(
            "SELECT coalesce(sum(reserved),0) FROM jobs" + condition, args
        ).fetchone()[0]
        inv = db.execute("SELECT extra FROM inventory").fetchone()
        return used, reserved, pending + (inv[0] if inv and not g else 0)

    def budget(self, db, g, u, delta):
        c = self.c
        check(
            sum(self.usage(db)) + delta <= c.storage_quota_bytes
            and sum(self.usage(db, g)) + delta <= c.group_quota_bytes,
            "QUOTA_EXCEEDED",
        )
        midnight = (now() + 28800) // 86400 * 86400 - 28800
        daily = db.execute(
            """SELECT coalesce(sum(reserved+CASE WHEN updated>=? THEN charge ELSE 0 END),0)
        FROM jobs WHERE actor=?""",
            (midnight, u),
        ).fetchone()[0]
        check(daily + delta <= c.per_user_daily_bytes, "DAILY_LIMIT")

    def submit(self, db, g, u, s):
        raw = encode(s)
        key = hashlib.sha256(raw.encode()).hexdigest()
        row = db.execute(
            """SELECT id FROM jobs WHERE gid=? AND actor=? AND idem=? AND stage NOT IN ('FAILED','CANCELLED')""",
            (g, u, key),
        ).fetchone()
        if row:
            return row[0]
        check(
            db.execute(f"SELECT count(*) FROM jobs WHERE {ACTIVE}").fetchone()[0]
            < self.c.max_pending,
            "QUEUE_FULL",
        )
        n = s["size"]
        check(0 < n <= self.c.max_file_bytes, "SIZE_LIMIT")
        self.budget(db, g, u, n)
        job = uuid.uuid4().hex
        db.execute(
            """INSERT INTO jobs(id,gid,actor,source,idem,stage,reserved,created,updated)
        VALUES(?,?,?,?,?,'QUEUED',?,?,?)""",
            (job, g, u, raw, key, n, now(), now()),
        )
        self.log(db, g, u, "SUBMIT", job)
        return job

    def recheck(self, db, g, admin_id, job):
        """只重新核验已登记、仍占容量的对象，禁止补写或覆盖。"""
        row = db.execute(
            """SELECT actor,idem FROM jobs WHERE gid=? AND id=? AND stage='FAILED'
            AND blob IS NOT NULL AND reserved=0""",
            (g, job),
        ).fetchone()
        check(row)
        check(
            not db.execute(
                "SELECT 1 FROM jobs WHERE gid=? AND actor=? AND idem=? AND stage NOT IN ('FAILED','CANCELLED')",
                (g, row["actor"], row["idem"]),
            ).fetchone(),
            "ALREADY_SUBMITTED",
        )
        check(
            db.execute(f"SELECT count(*) FROM jobs WHERE {ACTIVE}").fetchone()[0]
            < self.c.max_pending,
            "QUEUE_FULL",
        )
        db.execute(
            """UPDATE jobs SET verify_only=1,stage='QUEUED',error='',retry_at=0,attempts=0,updated=? WHERE id=?""",
            (now(), job),
        )
        self.log(db, g, admin_id, "RECHECK", job)

    def status(self, db, g, u, admin, j, cancel=False):
        row = db.execute(
            """SELECT j.stage,j.error,f.id FROM jobs j LEFT JOIN files f ON j.id=f.job
         WHERE j.gid=? AND j.id=? AND (j.actor=? OR ?)""",
            (g, j, u, admin),
        ).fetchone()
        check(row)
        if cancel:
            check(row[0] in ("QUEUED", "RETRY_WAIT"), "BUSY")
            db.execute(
                "UPDATE jobs SET stage='CANCELLED',reserved=0,updated=? WHERE id=?",
                (now(), j),
            )
            self.log(db, g, u, "CANCEL", j)
            return "已取消，待核对对象仍计入容量"
        return " ".join(
            str(v) for v in (row[0], row[1], f"资料 #{row[2]}" if row[2] else "") if v
        )

    def claim(self, db):
        row = db.execute(
            """SELECT j.*,g.qq,g.scope FROM jobs j JOIN groups g ON j.gid=g.id
        WHERE stage IN ('QUEUED','RETRY_WAIT') AND retry_at<=? ORDER BY j.rowid LIMIT 1""",
            (now(),),
        ).fetchone()
        if not row:
            return None
        db.execute(
            "UPDATE jobs SET stage='DOWNLOADING',attempts=attempts+1,updated=? WHERE id=?",
            (now(), row["id"]),
        )
        return dict(row)

    def stage(self, db, j, stage):
        db.execute("UPDATE jobs SET stage=?,updated=? WHERE id=?", (stage, now(), j))

    def blob(self, db, b):
        return db.execute("SELECT * FROM blobs WHERE id=?", (b,)).fetchone()

    def bind(self, db, j, sha, size):
        g = j["gid"]
        source = json.loads(j["source"])
        check(
            size == source["size"]
            or (source.get("estimate") and 0 < size <= source["size"]),
            "SIZE_MISMATCH",
        )
        b = db.execute("SELECT * FROM blobs WHERE gid=? AND sha=?", (g, sha)).fetchone()
        if not b:
            check(not j["blob"], "SOURCE_CHANGED")
            key = f"groups/{j['scope']}/objects/{sha}"
            bid = db.execute(
                "INSERT INTO blobs(gid,sha,size,object_key,state) VALUES(?,?,?,?,'PENDING')",
                (g, sha, size, key),
            ).lastrowid
            b = self.blob(db, bid)
        check(
            b["size"] == size and (not j["blob"] or j["blob"] == b["id"]),
            "INTEGRITY_MISMATCH",
        )
        db.execute(
            "UPDATE jobs SET blob=?,reserved=0,charge=?,updated=? WHERE id=?",
            (b["id"], 0 if b["state"] == "READY" else size, now(), j["id"]),
        )
        self.budget(db, g, j["actor"], 0)
        return b

    def finish(self, db, j, b):
        s = json.loads(j["source"])
        db.execute(
            "UPDATE blobs SET state='READY',verified=? WHERE id=? AND gid=?",
            (now(), b["id"], j["gid"]),
        )
        fid = db.execute(
            """INSERT INTO files(gid,blob,job,name,uploader,created,updated)
         VALUES(?,?,?,?,?,?,?)""",
            (j["gid"], b["id"], j["id"], s["name"], s["owner"], now(), now()),
        ).lastrowid
        db.execute(
            "UPDATE jobs SET stage='READY',error='',updated=? WHERE id=?",
            (now(), j["id"]),
        )
        self.log(db, j["gid"], j["actor"], "READY", j["id"])
        return fid

    def fail(self, db, j, code, delay):
        stage = "RETRY_WAIT" if delay else "FAILED"
        db.execute(
            """UPDATE jobs SET stage=?,error=?,retry_at=?,updated=?,reserved=CASE WHEN ? THEN reserved ELSE 0 END
         WHERE id=?""",
            (stage, code, now() + delay, now(), delay, j["id"]),
        )
        self.log(db, j["gid"], j["actor"], stage, j["id"], code)

    def reconcile(self, db, target, objects):
        prev = db.execute("SELECT target FROM inventory").fetchone()
        check(not prev or prev[0] == target, "BUCKET_CHANGED")
        for b in db.execute("SELECT * FROM blobs"):
            n = objects.get(b["object_key"])
            if n == b["size"]:
                objects.pop(b["object_key"])
            elif b["state"] == "READY":
                db.execute("UPDATE blobs SET state='MISSING' WHERE id=?", (b["id"],))
        db.execute(
            "INSERT OR REPLACE INTO inventory VALUES(1,?,?,?)",
            (sum(objects.values()), now(), target),
        )
        self.log(db, None, None, "RECONCILE", str(len(objects)))

    def missing(self, db, b):
        db.execute("UPDATE blobs SET state='MISSING' WHERE id=?", (b,))
        self.log(db, None, None, "MISSING", str(b))

    def query(self, db, g, term, page, category=False):
        col = "category" if category else "name||' '||tags||' '||category"
        where = (
            " AND norm(category)=?"
            if category
            else f" AND (instr(norm({col}),?) OR cast(f.id as text)=?)"
        )
        args = [g, norm(term)]
        if not category:
            args.append(term.lstrip("#"))
        n = self.c.search_page_size
        return db.execute(
            "SELECT f.*,b.size "
            + VISIBLE
            + where
            + " ORDER BY f.id DESC LIMIT ? OFFSET ?",
            (*args, n, (page - 1) * n),
        ).fetchall()

    def get(self, db, g, fid):
        row = db.execute(
            "SELECT f.*,b.object_key,b.size,b.sha " + VISIBLE + " AND f.id=?", (g, fid)
        ).fetchone()
        check(row)
        return row

    def edit(self, db, g, u, admin, fid, field, value):
        f = self.get(db, g, fid)
        check(
            admin
            or (
                field != "status"
                and db.execute(
                    "SELECT actor FROM jobs WHERE id=?", (f["job"],)
                ).fetchone()[0]
                == u
            )
        )
        check(field in ("category", "tags", "status"))
        db.execute(
            f"UPDATE files SET {field}=?,updated=? WHERE gid=? AND id=?",
            (value, now(), g, fid),
        )
        self.log(db, g, u, field, str(fid))

    def health(self, db, g):
        n = db.execute(
            f"SELECT count(*) FROM jobs WHERE gid=? AND {ACTIVE}", (g,)
        ).fetchone()[0]
        last = db.execute(
            "SELECT error FROM jobs WHERE gid=? AND error!='' ORDER BY updated DESC LIMIT 1",
            (g,),
        ).fetchone()
        return (
            f"SQLite 正常，本群排队及处理中 {n}，最近错误 {last[0] if last else '无'}"
        )
