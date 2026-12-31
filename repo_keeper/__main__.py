import argparse
import os
import sys
from pathlib import Path

from .archive import restore, verify
from .github import discover
from .runner import run, serve
from .settings import load


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(prog="repo-keeper")
    parser.add_argument("--root", type=Path, default=Path(os.getenv("RK_ROOT", ".")))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve", help="Run immediately if due, then on a daily schedule")
    dashboard = commands.add_parser("web", help="Run the authenticated dashboard and scheduler")
    dashboard.add_argument("--host", default=os.getenv("RK_WEB_HOST", "127.0.0.1"))
    dashboard.add_argument("--port", type=int, default=os.getenv("PORT", "8080"))
    commands.add_parser("run", help="Back up all authorized repositories once")
    commands.add_parser("list", help="Preview the repository inventory without cloning")
    check = commands.add_parser("verify", help="Verify required snapshot files and hashes")
    check.add_argument("manifest", type=Path)
    check.add_argument("--zip", action="store_true", help="Check the optional ZIP too")
    recover = commands.add_parser("restore", help="Restore to a new offline directory")
    recover.add_argument("manifest", type=Path)
    recover.add_argument("dest", type=Path)
    recover.add_argument("--mirror", action="store_true")
    args = parser.parse_args()
    if args.command == "restore":
        restore(args.manifest, args.dest, args.mirror)
        print("Restored", args.dest)
    elif args.command == "verify":
        print("Verified", verify(args.manifest, args.zip)["full_name"])
    else:
        cfg = load(args.root)
        if args.command == "list":
            for item in discover(cfg):
                print(item["id"], item["full_name"])
        elif args.command == "serve":
            serve(cfg)
        elif args.command == "web":
            from .web import web
            web(cfg, args.host, args.port)
        elif not run(cfg):
            return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BlockingIOError:
        sys.exit("Another backup is running")
    except Exception as error:
        sys.exit(f"repo-keeper: {error}")
