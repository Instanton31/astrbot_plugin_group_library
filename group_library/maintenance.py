"""独立维护命令。备份和恢复只创建新文件，对账只读。"""

import argparse
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from .config import check
from .r2_backend import make_store


def readonly(src):
    return sqlite3.connect(src.resolve().as_uri() + "?mode=ro", uri=True)


def copy_db(src, dst):
    with closing(readonly(src)) as source:
        check(
            source.execute("SELECT count(*) FROM schema_migrations").fetchone()[0],
            "NO_SCHEMA",
        )
        fd = os.open(dst, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        with closing(sqlite3.connect(dst)) as target:
            source.backup(target)
            check(
                target.execute("PRAGMA integrity_check").fetchall() == [("ok",)],
                "DB_DAMAGED",
            )
            check(
                not target.execute("PRAGMA foreign_key_check").fetchall(), "FK_DAMAGED"
            )


def compare(src, store, full=False):
    with closing(readonly(src)) as db:
        db.row_factory = sqlite3.Row
        check(
            db.execute(
                "SELECT 1 FROM inventory WHERE target=?", (store.target,)
            ).fetchone(),
            "WRONG_BUCKET",
        )
        rows = db.execute("SELECT * FROM blobs").fetchall()
    objects = store.inventory()
    missing = bad = pending = 0
    for b in rows:
        if b["state"] != "READY":
            pending += 1
        if objects.pop(b["object_key"], None) is None:
            missing += 1
        else:
            try:
                if full:
                    store.verify(b)
                else:
                    check(store.head(b), "MISSING")
            except Exception:
                bad += 1
    print(
        f"记录 {len(rows)}，缺失 {missing}，核验失败 {bad}，非 READY {pending}，未知对象 {len(objects)}，未知字节 {sum(objects.values())}"
    )
    return not (missing or bad or pending or objects)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["backup", "restore", "check"])
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", help="新数据库路径，check 时为专用桶名")
    parser.add_argument(
        "--full", action="store_true", help="回读所有对象，可能产生费用"
    )
    args = parser.parse_args()
    try:
        if args.action == "check":
            store = make_store(
                SimpleNamespace(bucket=args.destination), args.source.parent
            )
            if not compare(args.source, store, args.full):
                raise SystemExit(2)
        else:
            copy_db(args.source, Path(args.destination))
            print("新副本完整性与外键检查通过")
    except Exception:
        raise SystemExit(
            "维护失败，请检查路径、权限、数据库和存储配置。失败副本不得用于恢复。"
        ) from None


if __name__ == "__main__":
    main()
