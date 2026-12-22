"""在目标容器内运行，只读检查版本、持久卷及运行接口。不访问网络或现有凭据。"""

import ast
import importlib.metadata
import importlib.util
import os
import platform
import shutil
import sqlite3
import sys
from pathlib import Path


def main():
    print(
        "系统",
        platform.system(),
        platform.machine(),
        "Python",
        platform.python_version(),
        "SQLite",
        sqlite3.sqlite_version,
    )
    ok = sys.version_info[:2] == (3, 12)
    for package in ("astrbot", "qq-botpy", "aiohttp", "boto3", "botocore"):
        try:
            version = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            version = "缺少包元数据，请核实"
            if package != "astrbot":
                ok = False
        print(package, version)
    spec = importlib.util.find_spec("astrbot")
    if not spec or not spec.origin:
        raise SystemExit("当前解释器无法找到 AstrBot")
    root = Path(spec.origin).parent
    for file, required in (
        ("core/star/star_tools.py", ["get_data_dir"]),
        (
            "core/platform/astr_message_event.py",
            ["get_platform_id", "get_sender_id", "get_group_id", "should_call_llm"],
        ),
        (
            "core/platform/sources/qqofficial/qqofficial_platform_adapter.py",
            ["PatchedGroupMessage", "PatchedC2CMessage"],
        ),
        (
            "core/platform/sources/qqofficial/qqofficial_message_event.py",
            ["post_c2c_message"],
        ),
    ):
        src = root / file
        names = set()
        if src.is_file():
            names = {
                n.name
                for n in ast.walk(ast.parse(src.read_text("utf8")))
                if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
            }
        missing = set(required) - names
        print(file, "已找到" if not missing else "需复核 " + " ".join(sorted(missing)))
        if missing:
            ok = False
    data = Path("/AstrBot/data")
    if data.is_dir():
        free = shutil.disk_usage(data).free
        print("数据卷可写", os.access(data, os.W_OK), "可用字节", free)
        ok = ok and os.access(data, os.W_OK) and free >= 2684354560
    else:
        print("请核对容器数据卷路径")
        ok = False
    print("仍须核对平台实例、白名单、网络、API 权限和备份。")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
