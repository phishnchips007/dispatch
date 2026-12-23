"""uv run python -m atlas.recorder capture <dir> --hardware TEXT [--account-id ID] [--version NAME=V] [--scenario S]"""

import argparse
import os
import sys
from pathlib import Path

from atlas.config import load_settings
from atlas.recorder.capture import capture
from atlas.sources.live import connect


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m atlas.recorder")
    sub = parser.add_subparsers(dest="command", required=True)
    cap = sub.add_parser(
        "capture", help="snapshot the live cluster as a replay bundle (reads as atlas-reader)"
    )
    cap.add_argument("dir", type=Path)
    cap.add_argument(
        "--hardware", required=True, help='what it ran on, stated by you, e.g. "2 x g6.xlarge (L4)"'
    )
    cap.add_argument(
        "--account-id", action="append", default=[], help="an AWS account ID to scrub (repeatable)"
    )
    cap.add_argument(
        "--version", action="append", default=[], metavar="NAME=VALUE", help="a component version"
    )
    cap.add_argument("--scenario", help="what the snapshot shows, recorded in the manifest")
    args = parser.parse_args(argv)

    if args.dir.exists() and any(args.dir.iterdir()):
        parser.error(f"{args.dir} is not empty")
    try:
        settings = load_settings(os.environ | {"ATLAS_MODE": "live"})
        source = connect(settings.kubeconfig, settings.prometheus_url)
        manifest = {
            "hardware": args.hardware,
            "versions": dict(v.split("=", 1) for v in args.version),
        }
        if args.scenario:
            manifest["scenario"] = args.scenario
        capture(source, settings, args.dir, manifest, set(args.account_id))
    except (ValueError, RuntimeError) as e:
        print(f"capture failed: {e}", file=sys.stderr)
        return 1
    print(f"wrote {args.dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
