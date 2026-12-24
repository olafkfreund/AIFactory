"""CLI entry point for ``server.crypto``.

Subcommand::

    python -m server.crypto rotate-root --new-kms-key-id <audit-label>

The rotation re-wraps everything the OLD root wraps (the keys in the database,
the encrypted columns and the sealed JSON stores) under the NEW root. See
``rotation.py`` for the list. Stop the application first.

Configuring OLD vs NEW backends:
  - OLD = the current env (whatever ``APP_KMS_BACKEND`` currently
    selects, plus that backend's standard env vars).
  - NEW = the SAME backend type, but with the key-reference env var
    overlaid with a ``_NEW`` suffix. Concretely:

      | Backend       | OLD env (already set)   | NEW env (set before run) |
      | ------------- | ----------------------- | ------------------------ |
      | fernet        | KMS_FERNET_KEY          | KMS_FERNET_KEY_NEW       |
      | aws_kms       | AWS_KMS_KEY_ID          | AWS_KMS_KEY_ID_NEW       |
      | vault_transit | VAULT_TRANSIT_KEY       | VAULT_TRANSIT_KEY_NEW    |
      | azure_kv      | AZURE_KEYVAULT_KEY      | AZURE_KEYVAULT_KEY_NEW   |
      | gcp_kms       | GCP_KMS_KEY_NAME        | GCP_KMS_KEY_NAME_NEW     |

    The running identity must hold Encrypt+Decrypt on BOTH keys for
    the duration of the rotation (cloud backends) or both keys must
    be in the env (fernet). After rotation, operators flip the OLD
    env var to point at the new key and revoke the old.

Cross-backend rotation (e.g. fernet → aws_kms) is NOT supported by
the CLI. That's a higher-stakes ops migration with audit implications;
operators run a custom Python script using ``rotate_root()`` directly.
"""

# ruff: noqa: T201 - a command prints its result

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.util import greenlet_spawn

from .kms import get_backend, reset_backend_cache
from .rotation import RotationReport, rotate_root

# Per-backend env var that holds the key reference. The "_NEW" suffix
# is the convention for rotation.
_KEY_ENV_BY_BACKEND: dict[str, str] = {
    "fernet": "KMS_FERNET_KEY",
    "aws_kms": "AWS_KMS_KEY_ID",
    "vault_transit": "VAULT_TRANSIT_KEY",
    "azure_kv": "AZURE_KEYVAULT_KEY",
    "gcp_kms": "GCP_KMS_KEY_NAME",
}


@contextmanager
def _env_overlay(overrides: dict[str, str]) -> Iterator[None]:
    """Temporarily replace env vars; restore on exit."""
    original: dict[str, str | None] = {k: os.environ.get(k) for k in overrides}
    for k, v in overrides.items():
        os.environ[k] = v
    try:
        yield
    finally:
        for k, v in original.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _async_url(db_url: str) -> URL:
    """``db_url`` with the async driver the image ships (no psycopg2 there)."""
    url = make_url(db_url)
    drivers = {"postgresql": "postgresql+asyncpg", "sqlite": "sqlite+aiosqlite"}
    return url.set(drivername=drivers.get(url.get_backend_name(), url.drivername))


async def _rotate(db_url: str, **kwargs: Any) -> RotationReport:
    """Run the synchronous ``rotate_root`` over the async driver."""
    # hide_parameters: keep wrapped values out of error messages.
    engine = create_async_engine(_async_url(db_url), hide_parameters=True)
    try:
        return await greenlet_spawn(rotate_root, engine.sync_engine, **kwargs)
    finally:
        await engine.dispose()


def _cmd_rotate_root(args: argparse.Namespace) -> int:
    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        print("DATABASE_URL not set — required for rotation", file=sys.stderr)
        return 2

    backend_name = (
        (os.environ.get("APP_KMS_BACKEND") or os.environ.get("KMS_BACKEND") or "fernet")
        .strip()
        .lower()
    )

    key_env = _KEY_ENV_BY_BACKEND.get(backend_name)
    if key_env is None:
        print(
            f"unknown backend {backend_name!r}; "
            f"supported: {sorted(_KEY_ENV_BY_BACKEND)}",
            file=sys.stderr,
        )
        return 2

    new_key_env = f"{key_env}_NEW"
    new_key_value = os.environ.get(new_key_env)
    if not new_key_value:
        print(
            f"{new_key_env} is not set. To rotate the {backend_name} backend, "
            f"export {new_key_env}=<new-key-reference> before invoking.",
            file=sys.stderr,
        )
        return 2

    # Build OLD backend from the current env (factory cache).
    reset_backend_cache()
    old_backend = get_backend()

    # Build NEW backend by overlaying the *_NEW key onto the standard env
    # var, then asking the factory for a fresh instance.
    reset_backend_cache()
    with _env_overlay({key_env: new_key_value}):
        new_backend = get_backend()

    # Restore factory cache so future code paths see the OLD backend.
    reset_backend_cache()

    # Not from server.config: importing it writes token files and needs
    # APP_API_TOKEN. Same variable and default as its PROJECTS_DATA_DIR.
    app_dir = Path.home() / ".aifactory"
    data_dir = Path(
        args.data_dir or os.environ.get("APP_PROJECTS_DATA_DIR") or app_dir
    ).resolve()
    # Printed before the run: a wrong folder must be visible.
    print(f"Data folder: {data_dir}")
    stores = ("settings.json", "claude-profiles.json", "api-profiles.json")
    absent = [name for name in stores if not (data_dir / name).exists()]
    if absent:
        print(f"Not there: {', '.join(absent)}")

    report = asyncio.run(
        _rotate(
            db_url,
            old_backend=old_backend,
            new_backend=new_backend,
            new_kms_key_id=args.new_kms_key_id,
            batch_size=args.batch_size,
            data_dir=data_dir,
            extra_profiles=app_dir / "claude-profiles.json",
        )
    )

    print(report.summary())
    if os.environ.get("LITELLM_MASTER_KEY_WRAPPED"):
        print(
            "LITELLM_MASTER_KEY_WRAPPED is not rotated: wrap it with the new "
            "root before you retire the old one."
        )
    if report.errors:
        print("\nFailures (rerun after addressing):")
        for where, reason in report.errors:
            print(f"  {where}: {reason}")
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m server.crypto",
        description="KMS rotation + secrets utilities for AIFactory.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    rotate = sub.add_parser(
        "rotate-root",
        help="Re-wrap everything the KMS root wraps under a new root.",
    )
    rotate.add_argument(
        "--new-kms-key-id",
        required=True,
        help="Human-readable identifier for the new root (audit log).",
    )
    rotate.add_argument(
        "--batch-size",
        type=int,
        default=100,
        help="Rows per DB round trip (default: 100).",
    )
    rotate.add_argument(
        "--data-dir",
        help="Folder of the JSON stores (default: APP_PROJECTS_DATA_DIR, "
        "else ~/.aifactory). .env is not read.",
    )
    rotate.set_defaults(func=_cmd_rotate_root)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
