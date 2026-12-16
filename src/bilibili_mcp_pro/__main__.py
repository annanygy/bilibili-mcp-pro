"""Entry point for stdio, local diagnostics and interactive QR login."""
import argparse
import json
import os
import shutil
import sys


def main():
    parser = argparse.ArgumentParser(prog="bilibili-mcp-pro", description="Bilibili MCP server (stdio by default)")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("doctor", help="check paths and media tools offline")
    login = commands.add_parser("login", help="sign in from a private interactive terminal")
    login.add_argument("--replace", action="store_true", help="confirm replacing an existing session")
    args = parser.parse_args()
    if os.name != "posix":
        parser.error("Use Linux, macOS or Docker")
    os.umask(0o077)
    try:
        from . import config
    except ValueError as exc:
        parser.error(str(exc))
    if args.command == "doctor":
        binaries = dict(ffmpeg=shutil.which(config.FFMPEG), ffprobe=shutil.which(config.FFPROBE))
        print(json.dumps(dict(state_dir=str(config.STATE), download_dir=str(config.ROOT), **binaries),
                         ensure_ascii=False, indent=2))
        return 0 if all(binaries.values()) else 1
    if args.command == "login":
        from .login import run
        return run(config.SESSION_FILE, args.replace)
    from .server import mcp
    mcp.run(transport="stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
