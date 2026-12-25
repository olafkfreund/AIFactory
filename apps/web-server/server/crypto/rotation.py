"""KMS root-key rotation for AIFactory's encrypted-at-rest secrets.

Rotation re-wraps everything the KMS root wraps under a *new* root:

* the data and signing keys (``kms_data_keys``, ``audit_signing_keys``);
* every ``EncryptedString`` column and ``project_settings.settings``, which the
  root encrypts directly;
* the sealed fields of the JSON stores under ``PROJECTS_DATA_DIR``, and of a
  second ``claude-profiles.json`` in ``~/.aifactory`` when that differs.

Not covered: ``LITELLM_MASTER_KEY_WRAPPED`` (an env value the operator owns).

This module is the implementation of the rotation runbook (P2.6).
Operators trigger it via::

    python -m server.crypto rotate-root \\
        --new-kms-key-id <id-of-new-CMK-or-Vault-key>

…with the new backend's credentials wired in the env (e.g. for AWS:
``AWS_KMS_KEY_ID_NEW`` plus the new CMK's IAM permissions for the
running identity). The CLI's job is to build OLD and NEW backend
instances from env and call ``rotate_root()``.

The rotation window is the period during which BOTH the old and new
KMS root keys are usable. Operators must:
  1. Provision the new root, grant the running identity Encrypt+Decrypt
     on it.
  2. Keep the old root's Decrypt permission alive.
  3. Run the rotation.
  4. After confirming success, revoke the old root (or schedule its
     deletion per the cloud provider's grace period — AWS = 7-30 days,
     Vault = manual archive).

Stop the application first: it reads with one root only, and it rewrites the
JSON stores whole.

Crash safety: database rows commit per batch and each JSON file is replaced
atomically, so a stopped run leaves every value under OLD or NEW. Run it again
with the same OLD and NEW keys. A value that neither root opens is not written.
Nothing is written unless the new root can decrypt what it encrypted.

Backend-agnostic: the function takes two ``Backend`` instances and
treats them as opaque ``encrypt`` / ``decrypt`` pairs. Works for all
five backend types (fernet, aws_kms, vault_transit, azure_kv, gcp_kms)
without per-backend code paths.
"""

from __future__ import annotations

import base64
import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.engine import Engine

from ..paths import atomic_write_secret_json
from .kms import Backend
from .secret_field import (
    APP_SETTINGS_SECRET_KEYS,
    SEALED_PREFIX,
    _map_fields,
    _map_profiles,
)

logger = logging.getLogger(__name__)

# Every column the root wraps: table -> (primary key, columns). Read and written
# raw, so the EncryptedString decorator never sees them. A test compares this
# with the models.
_WRAPPED_COLUMNS: dict[str, tuple[str, tuple[str, ...]]] = {
    "kms_data_keys": ("id", ("wrapped_key",)),
    "audit_signing_keys": ("version", ("wrapped_key",)),
    "git_credentials": ("id", ("token",)),
    "email_accounts": ("id", ("access_token", "refresh_token")),
    "llm_endpoints": ("id", ("api_key",)),
    "oidc_refresh_sessions": ("id", ("idp_refresh_token",)),
    "project_settings": ("project_key", ("settings",)),
}

_PROFILE_STORES = ("claude-profiles.json", "api-profiles.json")


@dataclass
class RotationReport:
    """Audit record of a single rotation run.

    Operators ingest this into their compliance / SOC2 evidence pipeline.
    ``places`` counts values per table and per JSON file. ``skipped`` values are
    not wrapped (legacy plaintext). ``errors`` holds (place:row, reason)
    for each value left as it was.
    """

    started_at: datetime
    finished_at: datetime | None = None
    rotated_count: int = 0
    skipped_count: int = 0
    error_count: int = 0
    errors: list[tuple[str, str]] = field(default_factory=list)
    new_kms_key_id: str = ""
    places: dict[str, dict[str, int]] = field(default_factory=dict)

    def place(self, name: str) -> dict[str, int]:
        return self.places.setdefault(name, {"rotated": 0, "skipped": 0, "failed": 0})

    def rotated(self, name: str, count: int = 1) -> None:
        self.place(name)["rotated"] += count
        self.rotated_count += count

    def skipped(self, name: str) -> None:
        self.place(name)["skipped"] += 1
        self.skipped_count += 1

    def failed(self, name: str, row: object, reason: str) -> None:
        logger.error("rotation failed for %s %s: %s", name, row, reason)
        self.place(name)["failed"] += 1
        self.error_count += 1
        self.errors.append((f"{name}:{row}", reason))

    def summary(self) -> str:
        duration = (
            (self.finished_at - self.started_at).total_seconds()
            if self.finished_at
            else float("nan")
        )
        lines = [
            f"KMS root rotation complete: "
            f"rotated={self.rotated_count} skipped={self.skipped_count} "
            f"errors={self.error_count} duration={duration:.1f}s "
            f"new_kms_key_id={self.new_kms_key_id!r}"
        ]
        lines += [
            f"  {name}: " + " ".join(f"{k}={v}" for k, v in counts.items())
            for name, counts in self.places.items()
        ]
        return "\n".join(lines)


def _reason(exc: Exception) -> str:
    """The exception's type only: its text can carry file content or row values."""
    name = type(exc).__name__
    orig = getattr(exc, "orig", None)  # the driver error under SQLAlchemy's
    return name if orig is None else f"{name} ({type(orig).__name__})"


def _rewrap(blob: bytes, old_backend: Backend, new_backend: Backend) -> bytes:
    """Return ``blob`` wrapped under the new root; raise if neither root opens it."""
    try:
        plaintext = old_backend.decrypt(blob)
    except Exception:  # noqa: BLE001 - every KMS backend raises its own type
        # Done by an earlier run. Still wrapped again below: AWS KMS opens a
        # blob with whichever key made it, so this decrypt proves nothing about
        # which root holds it.
        plaintext = new_backend.decrypt(blob)
    return new_backend.encrypt(plaintext)


def _rewrap_sealed(value: str, old_backend: Backend, new_backend: Backend) -> str:
    """:func:`_rewrap` for an ``enc.v1:`` string."""
    blob = base64.urlsafe_b64decode(value[len(SEALED_PREFIX) :])
    wrapped = _rewrap(blob, old_backend, new_backend)
    return SEALED_PREFIX + base64.urlsafe_b64encode(wrapped).decode("ascii")


def _rotate_column(  # noqa: PLR0913 - one call site, plain values
    sync_engine: Engine,
    report: RotationReport,
    table_name: str,
    key_name: str,
    column_name: str,
    old_backend: Backend,
    new_backend: Backend,
    batch_size: int,
) -> None:
    table = sa.table(
        table_name,
        sa.column(key_name),
        sa.column(column_name),
        sa.column("kms_key_id"),
        sa.column("rotated_at"),
    )
    key, column = table.c[key_name], table.c[column_name]
    report.place(table_name)
    last = None
    while True:
        query = sa.select(key, column).where(column.is_not(None))
        if last is not None:
            query = query.where(key > last)
        done = 0  # counted only once the batch is committed
        with sync_engine.begin() as conn:
            batch = conn.execute(query.order_by(key).limit(batch_size)).all()
            for row_key, value in batch:
                new_value: bytes | str
                try:
                    if table_name != "project_settings":
                        new_value = _rewrap(bytes(value), old_backend, new_backend)
                    elif value.startswith(SEALED_PREFIX):
                        new_value = _rewrap_sealed(value, old_backend, new_backend)
                    else:
                        report.skipped(table_name)
                        continue
                except Exception as exc:  # noqa: BLE001 - reported; the rest must still run
                    # One bad value must not stop the rest.
                    report.failed(table_name, row_key, _reason(exc))
                    continue
                values: dict[str, object] = {column_name: new_value}
                if table_name == "kms_data_keys":
                    values["kms_key_id"] = report.new_kms_key_id
                    values["rotated_at"] = datetime.now(UTC).replace(tzinfo=None)
                # Matching the old value keeps a concurrent write from being lost.
                result = conn.execute(
                    sa.update(table)
                    .where(key == row_key, column == value)
                    .values(**values)
                )
                if result.rowcount:
                    done += 1
                else:
                    report.failed(table_name, row_key, "changed during the run")
        report.rotated(table_name, done)
        if not batch:
            return
        last = batch[-1][0]


def _rotate_store(
    path: Path,
    report: RotationReport,
    old_backend: Backend,
    new_backend: Backend,
    label: str | None = None,
) -> None:
    label = label or path.name
    report.place(label)  # listed even when absent: shows a wrong data dir
    if not path.exists():
        return
    changed = 0

    def rewrap(value: str | None) -> str | None:
        nonlocal changed
        if not isinstance(value, str) or not value.startswith(SEALED_PREFIX):
            report.skipped(label)
            return value
        try:
            new_value = _rewrap_sealed(value, old_backend, new_backend)
        except Exception as exc:  # noqa: BLE001 - reported; the rest must still run
            report.failed(label, "value", _reason(exc))
            return value
        changed += 1
        return new_value

    try:
        text = path.read_text()
        data = json.loads(text)
        if path.name in _PROFILE_STORES:
            data = _map_profiles(data, rewrap)
        else:
            data = _map_fields(data, APP_SETTINGS_SECRET_KEYS, rewrap)
        if changed:
            # shortcut: a write between this read and the replace is still lost;
            # the application must be stopped. Lock the stores if that changes.
            if path.read_text() != text:
                report.failed(label, "file", "changed during the run")
                return
            atomic_write_secret_json(path, data)
            report.rotated(label, changed)
    except Exception as exc:  # noqa: BLE001 - reported; the rest must still run
        report.failed(label, "file", _reason(exc))


def rotate_root(  # noqa: PLR0913 - keyword-only after the engine
    sync_engine: Engine,
    *,
    old_backend: Backend,
    new_backend: Backend,
    new_kms_key_id: str,
    batch_size: int = 100,
    data_dir: Path | None = None,
    extra_profiles: Path | None = None,
) -> RotationReport:
    """Re-wrap every root-wrapped value under ``new_backend``.

    Parameters:
      sync_engine: SQLAlchemy sync engine. Rotation is a one-shot ops
        task, not part of a hot request path, so the sync path is the
        right tool here.
      old_backend: ``Backend`` instance configured for the existing
        root.
      new_backend: ``Backend`` instance configured for the new root.
      new_kms_key_id: Human-readable identifier for the new root; gets
        written to ``kms_data_keys.kms_key_id`` for audit trails.
      batch_size: How many rows to fetch + rotate per database round
        trip. Smaller = less lock contention; larger = fewer commits.
      data_dir: ``PROJECTS_DATA_DIR``, to include the JSON stores.
      extra_profiles: the ``claude-profiles.json`` of the app data directory;
        rotated too when it is not the one in ``data_dir``.

    Returns:
      A ``RotationReport`` with per-table and per-file outcomes.
    """
    if batch_size < 1:  # LIMIT 0 would read no row and still report success
        raise ValueError("batch_size must be at least 1")
    started_at = datetime.now(UTC).replace(tzinfo=None)
    report = RotationReport(started_at=started_at, new_kms_key_id=new_kms_key_id)

    # An encrypt-only grant on the new key would otherwise move every value to a
    # root the application cannot read.
    try:
        probe = bytes(32)
        if new_backend.decrypt(new_backend.encrypt(probe)) != probe:
            raise ValueError("decrypt did not return what was encrypted")
    except Exception as exc:  # noqa: BLE001 - reported; the rest must still run
        report.failed("new root", "preflight, nothing was changed", repr(exc))
        report.finished_at = datetime.now(UTC).replace(tzinfo=None)
        return report

    for table_name, (key_name, columns) in _WRAPPED_COLUMNS.items():
        for column_name in columns:
            try:
                _rotate_column(
                    sync_engine,
                    report,
                    table_name,
                    key_name,
                    column_name,
                    old_backend,
                    new_backend,
                    batch_size,
                )
            except Exception as exc:  # noqa: BLE001 - reported; the rest must still run
                # A database error: report it and go on; a rerun is safe.
                report.failed(table_name, column_name, _reason(exc))

    if data_dir is not None:
        for name in ("settings.json", *_PROFILE_STORES):
            _rotate_store(data_dir / name, report, old_backend, new_backend)
        if extra_profiles is not None and (
            extra_profiles.resolve() != (data_dir / extra_profiles.name).resolve()
        ):
            _rotate_store(
                extra_profiles,
                report,
                old_backend,
                new_backend,
                label=str(extra_profiles),
            )

    report.finished_at = datetime.now(UTC).replace(tzinfo=None)
    logger.info(report.summary())
    return report
