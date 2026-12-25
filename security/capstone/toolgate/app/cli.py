"""Small command-line helper for verifying the audit chain."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .audit import verify_audit_log
from .config import DEFAULT_AUDIT_PATH


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    subparsers = parser.add_subparsers(dest="command", required=True)
    verify_parser = subparsers.add_parser("verify-audit", help="verify the JSONL hash chain")
    verify_parser.add_argument(
        "--path",
        default=os.environ.get("TOOLGATE_AUDIT_LOG", str(DEFAULT_AUDIT_PATH)),
        help="path to audit.jsonl",
    )
    args = parser.parse_args(argv)

    if args.command == "verify-audit":
        result = verify_audit_log(Path(args.path))
        print(json.dumps(result.as_dict(), indent=2))
        return 0 if result.ok else 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
