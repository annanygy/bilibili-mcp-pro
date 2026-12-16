"""Fail closed on unexpected archives, private paths and common credential patterns."""
import argparse
import gzip
from hashlib import sha256
import io
import json
import os
import tempfile
from pathlib import Path
import re
import subprocess
import tarfile
import tomllib
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
STEM = "bilibili_mcp_pro-" + PROJECT["version"]
MODULES = {"bilibili_mcp_pro/" + name + ".py" for name in
           "__init__ __main__ alerts bili_channel config job login runtime server transfer worker".split()}
PUBLIC = set("""LICENSE LICENSE-Bilibili-Agent-mcp.txt core.sha256 NOTICE README.md README.en.md SECURITY.md pyproject.toml MANIFEST.in
CONTRIBUTING.md .github/pull_request_template.md
.github/ISSUE_TEMPLATE/01-bug.yml .github/ISSUE_TEMPLATE/02-feature.yml
.github/ISSUE_TEMPLATE/03-docs.yml .github/ISSUE_TEMPLATE/config.yml
Dockerfile compose.yaml .dockerignore .gitignore .github/workflows/ci.yml .github/workflows/publish.yml scripts/prepare_release.py
docs/operations.md examples/codex.toml examples/local.json examples/ssh.json examples/docker.json
scripts/check_release.py scripts/smoke_stdio.py""".split())
PUBLIC.update("src/" + item for item in MODULES)
PUBLIC.update("tests/test_" + name + ".py" for name in
              'article channel codec danmaku dedup discovery download extras formats integration integrity keepalive login matrix mcp_arguments overview protection publishing queue_guard search subtitles transfer transfer_guard worker'.split())
RULES = {
    "machine path": r"/(?:Users|volume\d+|private/tmp|home)/[^/\s]+/",
    "private address": r"\b(?:192\.168|10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b",
    "key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----|ssh-(?:rsa|ed25519) AAAA",
    "auth": r"(?i)(?:SESSDATA=|Bearer\s+|github_pat_|gh[pousr]_)[a-zA-Z0-9%+_=-]{12,}",
    "URL credentials": r"https?://[^\s/@:]+:[^\s/@]+@",
    "signed media": r"(?i)[?&](?:wstime|deadline|wssecret|token|access_key|sign)=[A-Za-z0-9%]{8,}",
}


def check(path, data):
    text = data.decode("utf-8")
    for kind, pattern in RULES.items():
        if re.search(pattern, text):
            raise SystemExit(f"Review {kind} in {path}")
    if str(path).endswith(".json"):
        json.loads(text)
    if str(path).endswith(".toml"):
        tomllib.loads(text)


def normalize():
    """Strip local account and filesystem metadata from our newly built source archive."""
    path = ROOT / "dist" / (STEM + ".tar.gz")
    if path.resolve() != path:
        raise SystemExit("Expected a local source archive")
    buffer = io.BytesIO()
    with tarfile.open(path) as src, tarfile.open(fileobj=buffer, mode="w") as dst:
        for member in src:
            if not (member.isfile() or member.isdir()) or member.size > 2 << 20:
                raise SystemExit("Unexpected archive member")
            stream = src.extractfile(member) if member.isfile() else None
            member.uname = member.gname = ""
            member.uid = member.gid = member.mtime = 0
            member.mode = 0o755 if member.isdir() else 0o644
            member.pax_headers.clear()
            dst.addfile(member, stream)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(gzip.compress(buffer.getvalue(), mtime=0))
    os.replace(tmp.name, path)


def audit():
    for path in sorted(PUBLIC):
        file = ROOT / path
        if file.resolve() != file or not file.is_file():
            raise SystemExit(f"Missing or linked file: {path}")
        check(path, file.read_bytes())
    shared = ("alerts", "bili_channel", "server", "transfer", "worker")
    files = [f"src/bilibili_mcp_pro/{name}.py" for name in shared]
    expected = "".join(f"{sha256((ROOT / path).read_bytes()).hexdigest()}  {path}\n" for path in files)
    if (ROOT / "core.sha256").read_text() != expected:
        raise SystemExit("Shared source changed. Review the core manifest before distributing.")
    if (ROOT / ".git").exists():
        names = subprocess.check_output(["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
                                        cwd=ROOT).decode().split("\0")
        if set(filter(None, names)) != PUBLIC:
            raise SystemExit("Unexpected or missing Git files. Review git status and the release list.")

    meta = {STEM + ".dist-info/" + name for name in
            "licenses/LICENSE licenses/LICENSE-Bilibili-Agent-mcp.txt licenses/NOTICE METADATA WHEEL entry_points.txt top_level.txt RECORD".split()}
    with zipfile.ZipFile(ROOT / "dist" / (STEM + "-py3-none-any.whl")) as wheel:
        if set(wheel.namelist()) != MODULES | meta or len(wheel.namelist()) != len(MODULES | meta):
            raise SystemExit("Unexpected wheel contents")
        for path in wheel.namelist():
            data = wheel.read(path)
            check(path, data)
            if path in MODULES and data != (ROOT / "src" / path).read_bytes():
                raise SystemExit(f"Stale wheel module: {path}")

    extra = {"PKG-INFO", "setup.cfg"}
    extra.update("src/bilibili_mcp_pro.egg-info/" + name for name in
                 "PKG-INFO SOURCES.txt dependency_links.txt entry_points.txt requires.txt top_level.txt".split())
    found = set()
    with tarfile.open(ROOT / "dist" / (STEM + ".tar.gz")) as archive:
        for member in archive:
            if (member.uid or member.gid or member.uname or member.gname or member.pax_headers
                    or member.mtime or ".." in Path(member.name).parts or Path(member.name).is_absolute()):
                raise SystemExit("Unnormalized source archive. Use --normalize on a fresh local build.")
            if member.isdir():
                continue
            path = member.name.removeprefix(STEM + "/")
            if (not member.isfile() or not member.name.startswith(STEM + "/") or path in found
                    or path not in PUBLIC | extra or member.size > 2 << 20):
                raise SystemExit("Unexpected sdist member")
            found.add(path)
            data = archive.extractfile(member).read()
            check(path, data)
            if path in PUBLIC and data != (ROOT / path).read_bytes():
                raise SystemExit(f"Stale sdist file: {path}")
    if PUBLIC - found:
        raise SystemExit(f"Missing source files: {sorted(PUBLIC - found)}")
    print(f"{STEM}: {len(PUBLIC)} project files, wheel and sdist passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--normalize", action="store_true", help="strip local metadata from the new sdist")
    if parser.parse_args().normalize:
        normalize()
    audit()
