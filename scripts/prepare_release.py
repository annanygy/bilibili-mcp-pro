"""Resolve a published release to an audited main-branch commit and distribution pair."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import tomllib

FIRST = {
    "bilibili_mcp_pro-0.2.0a1-py3-none-any.whl": "910f3b1d2c0d0bb7bff1bb13841777c19bf667ab06ac26ee8848caa497dd8db4",
    "bilibili_mcp_pro-0.2.0a1.tar.gz": "ff5918de44800ae949c74306431fd99a3f1502bf1b266bc3c298e81f2b10e51b",
}


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def resolve(tag):
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+(?:(?:a|b|rc)[0-9]+)?", tag):
        raise SystemExit("Expected a version tag such as v1.0.0 or v1.0.0rc1")
    commit = output("git", "rev-parse", f"refs/tags/{tag}^{{commit}}")
    subprocess.run(["git", "merge-base", "--is-ancestor", commit, "origin/main"], check=True)
    if os.environ["GITHUB_EVENT_NAME"] == "release" and commit != os.environ["GITHUB_SHA"]:
        raise SystemExit("Release tag moved")
    project = tomllib.loads(output("git", "show", f"{commit}:pyproject.toml"))["project"]
    if project["name"] != "bilibili-mcp-pro" or project["version"] != tag[1:]:
        raise SystemExit("Unexpected package name or version")
    return commit


def assets(release, tag):
    preview = bool(re.search("[a-z]", tag[1:]))
    if (release["tag_name"] != tag or release["draft"] or not release["published_at"]
            or release["prerelease"] != preview):
        raise SystemExit("Release must be published with matching tag and prerelease status")
    stem = "bilibili_mcp_pro-" + tag[1:]
    files = {a["name"]: a.get("digest") for a in release["assets"]
             if a["name"].endswith((".whl", ".tar.gz"))}
    if files and set(files) != {stem + "-py3-none-any.whl", stem + ".tar.gz"}:
        raise SystemExit("Expected exactly the wheel and sdist for this version")
    if tag == "v0.2.0a1" and files != {k: "sha256:" + v for k, v in FIRST.items()}:
        raise SystemExit("Original distributions are missing or changed")
    return files


if __name__ == "__main__":
    tag = os.environ["TAG"]
    commit = resolve(tag)
    repo = os.environ["GITHUB_REPOSITORY"]
    release = json.loads(output("gh", "api", f"repos/{repo}/releases/tags/{tag}"))
    files = assets(release, tag)
    if files:
        dest = Path(os.environ["RUNNER_TEMP"]) / "distributions"
        subprocess.run(["gh", "release", "download", tag, "-R", repo, "-D", dest,
                        "-p", "*.whl", "-p", "*.tar.gz"], check=True)
        if set(p.name for p in dest.iterdir()) != set(files):
            raise SystemExit("Asset list changed")
        for name, digest in files.items():
            if "sha256:" + sha256((dest / name).read_bytes()).hexdigest() != digest:
                raise SystemExit(f"Digest mismatch for {name}")
    print(f"{tag} at {commit}, {len(files)} distribution assets")
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        print(f"sha={commit}\nversion={tag[1:]}\nassets={int(bool(files))}", file=out)
