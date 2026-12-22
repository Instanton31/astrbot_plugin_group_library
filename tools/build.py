"""可复现打包。白名单之外的文件不进入发行包。"""

import hashlib
import re
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "astrbot_plugin_group_library"
FILES = """main.py metadata.yaml ruff.toml requirements.txt requirements-dev.txt _conf_schema.json config.example.json
.env.example .gitignore README.md docs/deployment.md docs/backup_restore.md docs/acceptance.md
docs/design.md tools/build.py tools/configure_r2.py tools/preflight.py
group_library/__init__.py group_library/commands.py group_library/config.py group_library/inbox.py
group_library/github_sync.py group_library/job_worker.py group_library/maintenance.py
group_library/migrations/001.sql group_library/migrations/002.sql group_library/official.py group_library/qq_adapter.py
group_library/r2_backend.py group_library/repository.py group_library/security.py
tests/test_library.py tests/test_security.py tests/test_astrbot.py tests/test_operations.py""".split()


def build():
    dest = ROOT / "dist" / (NAME + "-v1.0.0.zip")
    dest.parent.mkdir(exist_ok=True)
    content = {}
    for name in FILES:
        path = ROOT / name
        if path.resolve() != path or path.is_symlink():
            raise ValueError(name)
        data = path.read_text("utf8")
        if re.search(
            r"(?i)X-Amz-Signature[=]|github_pat_[a-z0-9_]{20}|gh[pousr]_[a-z0-9]{30}|AKIA[A-Z0-9]{16}|-----BEGIN [A-Z ]*PRIVATE KEY|^R2_(SECRET_ACCESS_KEY|ACCESS_KEY_ID)=\S|^Cookie:\s*\S",
            data,
            re.M,
        ):
            raise ValueError(name)
        content[name] = data.encode()
    with zipfile.ZipFile(dest, "w") as z:
        for name, body in sorted(content.items()):
            info = zipfile.ZipInfo(NAME + "/" + name)
            info.external_attr = 0o100644 << 16
            z.writestr(info, body, compress_type=zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(dest) as z:
        assert z.testzip() is None and len(z.namelist()) == len(FILES)
    digest = hashlib.sha256(dest.read_bytes()).hexdigest()
    dest.with_suffix(".zip.sha256").write_text(
        digest + "  " + dest.name + "\n", encoding="ascii"
    )
    print(dest.name, len(content), digest)
    return dest


if __name__ == "__main__":
    build()
