"""仅离线导出人工编写的公开清单，不读取 SQLite，不持有 GitHub 凭据。"""

import argparse
import json
import re
from pathlib import Path

from .config import check


def catalog(rows):
    check(isinstance(rows, list) and len(rows) <= 1000, "INVALID")
    approved = []
    for row in rows:
        check(
            isinstance(row, dict)
            and set(row) == {"title", "license", "tags", "approved"}
            and row["approved"] is True,
            "APPROVAL",
        )
        check(isinstance(row["tags"], list) and len(row["tags"]) <= 10, "INVALID")
        for text in [row["title"], row["license"], *row["tags"]]:
            check(
                isinstance(text, str)
                and re.fullmatch(r"[\u4e00-\u9fffA-Za-z0-9 +()《》-]{1,60}", text)
                and not re.search(
                    r"\d{5}|[a-zA-Z0-9]{20}|secret|token|cookie|https?|QQ|signature",
                    text,
                    re.I,
                ),
                "INVALID",
            )
        approved.append({k: row[k] for k in ("title", "license", "tags")})
    return json.dumps(approved, ensure_ascii=False, indent=2)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("input", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--confirm-public", action="store_true", required=True)
    args = p.parse_args()
    result = catalog(json.loads(args.input.read_text("utf8")))
    with args.output.open("x", encoding="utf8") as f:
        f.write(result + "\n")


if __name__ == "__main__":
    main()
