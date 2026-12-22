"""Load the production secrets into Railway (Stage 12.9): run by the owner, prints no value.

    uv run python scripts/railway_secrets.py [--dry-run] [--only PREFIX]

It reads the files below, makes the three that are only random (once: a second run reuses them),
and sends each value to the Railway CLI on its standard input, so none is in a command line or
this script's output. ``--skip-deploys``: nothing starts. ``--only LANGFUSE`` sends just the
variables whose names start so. The non-secret settings and the whole
list are in deploy/railway.md.
"""

import argparse
import json
import os
import secrets
import subprocess
import sys
from pathlib import Path

from codegraph.api.auth import hash_key, new_key

PROJECT = "aef86b62-b859-4134-aa14-d7b52921458d"  # codegraph-demo, and only it
ENVIRONMENT = "36a025e4-2a07-4799-8fa3-b8948eafd5e9"  # production
LOCAL = Path("secrets")
PRODUCTION = LOCAL / "production"  # apart from the files the local demo stack mounts

GENERATED = {
    "qdrant_api_key": lambda: secrets.token_hex(32),
    "ui_api_key": new_key,
    "ui_storage_secret": lambda: secrets.token_hex(32),
}
BY_HAND = {
    "app_database_url": (LOCAL, "postgresql://codegraph_app."),
    "resend_api_key": (LOCAL, "re_"),
    "serve_fetch_token": (LOCAL, "github_pat_"),
    "app_admin_email": (PRODUCTION, ""),
    "anthropic_api_key": (PRODUCTION, "sk-ant-"),
    "voyage_api_key": (PRODUCTION, ""),
    "typesafe_api_key": (PRODUCTION, ""),
    "langfuse_public_key": (PRODUCTION, "pk-lf-"),
    "langfuse_secret_key": (PRODUCTION, "sk-lf-"),
}
PROVIDERS = (
    "anthropic_api_key",
    "voyage_api_key",
    "typesafe_api_key",
    "langfuse_public_key",
    "langfuse_secret_key",
)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8").strip() if path.is_file() else ""


def collect() -> tuple[dict[str, str], list[str]]:
    """The hand-made values, and what is wrong with them (never the values)."""
    values, problems = {}, []
    for name, (folder, prefix) in BY_HAND.items():
        value = values[name] = _read(folder / name)
        if not value:
            problems.append(f"{folder / name} is missing or empty")
        elif len(value) % 2 == 0 and value[: len(value) // 2] == value[len(value) // 2 :]:
            problems.append(f"{folder / name} holds the same value twice: it was pasted twice")
        elif not value.startswith(prefix) or len(value.split()) != 1:
            problems.append(
                f"{folder / name} does not look right (expected {prefix or 'one word'})"
            )
    if values["app_admin_email"] and "@" not in values["app_admin_email"]:
        problems.append(f"{PRODUCTION / 'app_admin_email'} is not an email address")
    for name in PROVIDERS:
        if values[name] and values[name] == _read(LOCAL / name):
            problems.append(f"{PRODUCTION / name} is your development key: make one for the demo")
    return values, problems


def generate() -> dict[str, str]:
    values = {}
    for name, make in GENERATED.items():
        path = PRODUCTION / name
        if not _read(path):
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
                out.write(make())
            print(f"made {path}")
        values[name] = _read(path)
    return values


def variables(v: dict[str, str]) -> list[tuple[str, str, str]]:
    entry = {"id": "web", "sha256": hash_key(v["ui_api_key"]), "kind": "ui"}
    return [
        ("qdrant", "QDRANT__SERVICE__API_KEY", v["qdrant_api_key"]),
        ("api", "QDRANT_API_KEY", v["qdrant_api_key"]),
        ("api", "SERVE_FETCH_TOKEN", v["serve_fetch_token"]),
        ("api", "APP_DATABASE_URL", v["app_database_url"]),
        ("api", "APP_ADMIN_EMAIL", v["app_admin_email"]),
        ("api", "RESEND_API_KEY", v["resend_api_key"]),
        ("api", "ANTHROPIC_API_KEY", v["anthropic_api_key"]),
        ("api", "VOYAGE_API_KEY", v["voyage_api_key"]),
        ("api", "TYPESAFE_API_KEY", v["typesafe_api_key"]),
        ("api", "LANGFUSE_PUBLIC_KEY", v["langfuse_public_key"]),
        ("api", "LANGFUSE_SECRET_KEY", v["langfuse_secret_key"]),
        ("api", "APP_API_KEYS", json.dumps([entry])),
        ("ui", "UI_API_KEY", v["ui_api_key"]),
        ("ui", "UI_STORAGE_SECRET", v["ui_storage_secret"]),
        ("db-backup", "BACKUP_DATABASE_URL", v["app_database_url"]),
    ]


def send(service: str, name: str, value: str) -> bool:
    command = ["railway", "variable", "set", name, "--stdin", "--skip-deploys"]
    command += ["-p", PROJECT, "-e", ENVIRONMENT, "-s", service]
    # The CLI's own output is dropped: it may repeat the value.
    return subprocess.run(command, input=value, text=True, capture_output=True).returncode == 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="check the files, change nothing")
    parser.add_argument("--only", metavar="PREFIX", default="", help="only variables named so")
    args = parser.parse_args()
    values, problems = collect()
    if problems:
        print("nothing was sent:", *problems, sep="\n  ", file=sys.stderr)
        return 1
    if args.dry_run:
        print("every file is there; run it again without --dry-run to send them")
        return 0
    chosen = [v for v in variables(values | generate()) if v[1].startswith(args.only)]
    if not chosen:
        print(f"no variable starts with {args.only}", file=sys.stderr)
        return 1
    for service, name, value in chosen:
        if not send(service, name, value):
            print(f"failed at {service} {name}: is 'railway login' valid?", file=sys.stderr)
            return 1
        print(f"set {service:<9} {name}")
    print(f"{len(chosen)} set; nothing was deployed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
