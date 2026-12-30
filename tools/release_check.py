"""Inspect files selected for release, without printing secret values. No network."""
from hashlib import sha256
from pathlib import Path, PurePosixPath
import re
import subprocess
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
EXCLUDED = {".git", ".venv", ".local", ".runtime", ".idea", ".verification", "verification-run",
            "uploads", "output", "image", "video", "tmp", "knowledge_data", "税号查询", ".impeccable",
            "dist", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".cache", "node_modules", "__pycache__"}
PROTECTED = re.compile(r"(?i)\.(?:db|sqlite3?|key|pfx|pem|p12|bin|log|mp4|webm|mkv|mov|zip|tar|gz|bak|docx|pdf|csv|xlsx)$")
MATCHES = {
    "credential": re.compile(r"(?i)\b(?:sk-[a-z\d_-]{18,}|LTAI[a-z\d]{12,}|AKIA[A-Z0-9]{16}|gh[pousr]_[a-z\d]{25,})"
                             r"|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"
                             r"|(?:appcode|HAZARD_DB_PASSWORD|DASHSCOPE_API_KEY|DEEPSEEK_API_KEY)"
                             r"\s*=\s*['\x22]?[a-z\d+/=_-]{18,}"),
    "machine path": re.compile(r"(?i)\b[A-Z]:[\\/](?:Users|anquanjianguan[_\\/-])"),
}
WEIGHT = "models/object_detection_nanodet_2022nov.onnx"
DEMO_VIDEO = "docs/demo/safety-workbench.mp4"
DEMO_VIDEO_SHA256 = "5c8d01c27974b5a9f20da968edf5fb14035e7d4a6bf6919829673707751896ac"


def tracked():
    if (ROOT / ".git").exists():
        output = subprocess.check_output(["git", "ls-files", "--cached", "-z"], cwd=ROOT)
        return [item.decode("utf-8") for item in output.split(b"\0") if item]
    return [p.relative_to(ROOT).as_posix() for p in ROOT.rglob("*")
            if p.is_file() and p.relative_to(ROOT).parts[0] not in EXCLUDED
            and "__pycache__" not in p.parts and p.name != ".env"]


def inspect_files(files):
    errors = []
    for required in (".gitignore", ".gitattributes", "main.py", ".env.example", "README.md",
                     DEMO_VIDEO, "docs/demo/zh-CN.srt", "docs/screenshots/demo-cover.jpg",
                     "requirements.txt", "sql/schema.sql", "sql/seed.sql", "web/index.html",
                     "web/lucide-LICENSE.txt", WEIGHT, "models/nanodet-license.txt", "demo/assets/checklist.json"):
        if required not in files:
            errors.append("Missing " + required)
    for name in sorted(files):
        path = ROOT / name
        parts = PurePosixPath(name).parts
        if (parts[0] in EXCLUDED or "__pycache__" in parts or "node_modules" in parts
                or ("面试" in name and parts[0]=="docs") or (PROTECTED.search(name) and name != DEMO_VIDEO)
                or (path.name.startswith(".env") and name != ".env.example")
                or (name.endswith(".onnx") and name != WEIGHT)):
            errors.append(f"{name} — exclude local material")
            continue
        if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(ROOT):
            errors.append(f"{name} — not a regular repository file")
            continue
        if path.stat().st_size > 10 * 1024 * 1024:
            errors.append(name + " — over this project's 10 MiB review threshold")
            continue
        if name == DEMO_VIDEO:
            if sha256(path.read_bytes()).hexdigest() != DEMO_VIDEO_SHA256:
                errors.append(name + " — review video and update approved SHA-256 before packaging")
            continue
        if name == WEIGHT:
            if sha256(path.read_bytes()).hexdigest() not in (ROOT / "models/README.md").read_text("utf-8"):
                errors.append(name + " — model checksum mismatch")
            continue
        if path.suffix in (".jpg", ".png", ".webp"):
            if not name.startswith(("docs/screenshots/", "demo/assets/")):
                errors.append(name + " — review image location")
            continue
        try:
            content = path.read_text("utf-8-sig")
        except UnicodeDecodeError:
            errors.append(name + " — unreviewed binary")
            continue
        for i, line in enumerate(content.splitlines(), 1):
            for label, pattern in MATCHES.items():
                if pattern.search(line):
                    errors.append(f"{name} line {i} — review {label}")
            if name == ".env.example" and re.match(r"\w*(?:KEY|PASSWORD|SECRET|TOKEN)\s*=\s*\S", line):
                errors.append(f"{name} line {i} — example must have empty credentials")
            if path.suffix == ".md":
                for link in re.findall(r"\]\(([^)\s]+)\)", line):
                    if link.startswith(("#", "http://", "https://", "mailto:")):
                        continue
                    dest = (path.parent / unquote(link.split("#")[0])).resolve()
                    if not dest.is_relative_to(ROOT) or not any(
                            k == dest.relative_to(ROOT).as_posix() or k.startswith(dest.relative_to(ROOT).as_posix() + "/")
                            for k in files):
                        errors.append(f"{name} line {i} — missing local target {link}")
        if name == "sql/schema.sql":
            if len(re.findall(r"(?m)^CREATE TABLE ", content)) != 45 or re.search(
                    r"(?im)^\s*(?:INSERT|DROP|USE|GRANT|CREATE DATABASE|REPLACE)\s|AUTO_INCREMENT=\d+|DEFINER\s*=", content):
                errors.append(name + " — expected a schema-only fresh install")
    return errors


if __name__ == "__main__":
    names = set(tracked())
    failures = inspect_files(names)
    if failures:
        raise SystemExit("\n".join(failures))
    print(f"Release check OK: {len(names)} files. Automated patterns do not replace manual privacy review.")
