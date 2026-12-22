"""管理员有意放入的本地文件。仅一层，禁止跟随符号链接。"""

import hashlib
import os
import stat
from pathlib import Path

from .config import Fault, check
from .security import filename, space


def folder(c, root, g):
    check(c.inbox_enabled and g in c.allowed_group_ids)
    base = root / "inbox"
    path = base / g
    check(not base.is_symlink() and not path.is_symlink(), "UNSAFE_PATH")
    check(path.is_dir(), "INBOX_EMPTY")
    return path


def info(c, name, st):
    check(stat.S_ISREG(st.st_mode) and st.st_nlink == 1, "UNSAFE_PATH")
    check(filename(c, name) == name, "BAD_NAME")
    check(0 < st.st_size <= c.max_file_bytes, "SIZE_LIMIT")
    return dict(
        kind="inbox",
        name=name,
        size=st.st_size,
        owner="",
        message="",
        inode=st.st_ino,
        mtime=st.st_mtime_ns,
    )


def scan(c, root, g):
    items = []
    with os.scandir(folder(c, root, g)) as entries:
        for i, entry in enumerate(entries):
            if i >= 1000:
                break
            try:
                items.append(info(c, entry.name, os.lstat(entry.path)))
            except (OSError, Fault):
                continue
    return sorted(items, key=lambda s: s["name"])


def copy(c, root, g, s, out):
    directory = folder(c, root, g)
    name = s["name"]
    check(Path(name).name == name and filename(c, name) == name, "UNSAFE_PATH")
    src = directory / name
    check(info(c, name, src.lstat()) == s, "SOURCE_CHANGED")

    def opener(path, flags):
        return os.open(
            path, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        )

    space(c, out, s["size"])
    sha = hashlib.sha256()
    n = 0
    with open(src, "rb", opener=opener) as f, out.open("wb") as target:
        check(info(c, name, os.fstat(f.fileno())) == s, "SOURCE_CHANGED")
        while data := f.read(262144):
            n += len(data)
            check(n <= s["size"], "SIZE_LIMIT")
            space(c, out, len(data))
            sha.update(data)
            target.write(data)
        check(
            n == s["size"] and info(c, name, os.fstat(f.fileno())) == s,
            "SOURCE_CHANGED",
        )
    return sha.hexdigest(), n
