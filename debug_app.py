"""Use one stable Debug app path while preserving checkout-specific data."""

import argparse
import hashlib
import os
from pathlib import Path
import re

from project import require


def add_commands(commands):
    app = commands.add_parser("debug-app", help="Coordinate Debug launches and hosted tests across checkouts")
    app.add_argument("--bundle-id", help="Debug bundle identifier (default: <bundle_id>.debug)")
    app.add_argument("--data-key", help="Info.plist checkout key (default: <name>DataIdentifier)")
    actions = app.add_subparsers(dest="operation", required=True)
    actions.add_parser("path", help="Print the shared path to the Debug app")
    actions.add_parser("data-id", help="Print the data identifier to embed before signing")
    actions.add_parser("open", help="Stage and launch this checkout's Debug app")
    actions.add_parser("quit", help="Quit only the Debug app owned by this checkout")
    actions.add_parser("quit-release", help="Quit only the release app staged in this checkout's dist/")
    smoke = actions.add_parser("smoke", help="Launch and quit the staged Debug app with fresh data")
    smoke.add_argument("--ready-file", help="Optional path under the data directory to await, e.g. {data_id}.sqlite")
    test = actions.add_parser("test", help="Temporarily stage a signed XCTest host while running COMMAND")
    test.add_argument("host", type=Path)
    test.add_argument("command", nargs=argparse.REMAINDER)


def execute(settings, args):
    name, prefix, release_id = (settings[key] for key in ("name", "prefix", "bundle_id"))
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._ -]*", name), "Invalid app filename.")
    require(re.fullmatch(r"[A-Z][A-Z0-9_]*", prefix), "Invalid environment variable prefix.")
    bundle_id = args.bundle_id or f"{release_id}.debug"
    require(re.fullmatch(r"[A-Za-z0-9.-]+", bundle_id) and bundle_id.lower() != release_id.lower(),
            "Use a valid Debug identifier distinct from the release identifier.")
    checkout = hashlib.sha256(os.fsencode(Path.cwd())).hexdigest()[:8]
    data_id = f"{bundle_id}.{checkout}"
    app = Path.home() / "Library/Developer" / name / "Debug" / f"{name}.app"
    source = Path.cwd() / "dist" / app.name
    if args.operation == "path":
        return print(app)
    if args.operation == "data-id":
        return print(data_id)

    swift = ["/usr/bin/swift", Path(__file__).with_name("staged-app.swift")]
    if args.operation == "quit-release":
        os.execv(swift[0], [*swift, source, release_id])
    command = [*swift, app, bundle_id, prefix, args.data_key or f"{name}DataIdentifier", data_id, args.operation]
    if args.operation == "test":
        require(args.command, "Supply a command to run with the staged test host.")
        command.extend([args.host.absolute(), *args.command])
    elif args.operation == "open":
        command.append(source)
    elif args.operation == "smoke":
        ready = (args.ready_file or "").replace("{data_id}", data_id)
        require(not Path(ready).is_absolute() and ".." not in Path(ready).parts and (not ready or Path(ready).name),
                "The readiness file must be relative to the isolated data directory.")
        command.extend([source, ready])
    os.execv(swift[0], command)
