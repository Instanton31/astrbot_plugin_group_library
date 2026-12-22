"""管理员在容器 TTY 中手工执行，使用专用插件数据路径，绝不覆盖。"""

import getpass
import json
import os
import sys
from pathlib import Path


def main():
    if os.name != "posix" or not sys.stdin.isatty() or not sys.stdout.isatty():
        raise SystemExit("必须在 Linux 交互终端中运行")
    root = Path("/AstrBot/data/plugin_data/astrbot_plugin_group_library")
    if root.is_symlink():
        raise SystemExit("拒绝符号链接")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.stat().st_uid != os.geteuid() or root.stat().st_mode & 0o077:
        raise SystemExit("请先确认目录属主为当前容器用户，权限为 0700")
    data = {
        k: getpass.getpass(k + " > ").strip()
        for k in ("R2_ENDPOINT", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")
    }
    if not all(data.values()):
        raise SystemExit("输入不完整，未写入")
    try:
        fd = os.open(
            root / "r2.private.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
        )
    except FileExistsError:
        raise SystemExit("已有密钥文件，未覆盖") from None
    with os.fdopen(fd, "w", encoding="utf8") as f:
        json.dump(data, f)
    print("已写入专属配置。请在维护窗口重载此插件。")


if __name__ == "__main__":
    main()
