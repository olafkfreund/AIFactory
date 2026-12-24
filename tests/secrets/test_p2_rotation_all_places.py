"""KMS root rotation covers everything the root wraps (#2451). Fernet only."""

from __future__ import annotations

import base64
import json
import secrets
import subprocess
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa

from tests.secrets.helpers import reimport_crypto

WEB_SERVER = Path(__file__).resolve().parents[2] / "apps" / "web-server"

pytestmark = pytest.mark.secrets


def _backend():
    from server.crypto.kms.fernet import FernetBackend

    return FernetBackend(secrets.token_bytes(32))


@pytest.fixture
def env():
    reimport_crypto(
        {
            "KMS_BACKEND": "fernet",
            "KMS_FERNET_KEY": base64.urlsafe_b64encode(
                secrets.token_bytes(32)
            ).decode(),
        }
    )
    from server.database.models import Base

    engine = sa.create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return engine, _backend(), _backend()


def _columns():
    """Every column of the models that holds a root-wrapped value."""
    from server.database.models import Base

    found = {
        (t.name, c.name)
        for t in Base.metadata.sorted_tables
        for c in t.columns
        if type(c.type).__name__ in ("EncryptedString", "LargeBinary")
    }
    return found | {("project_settings", "settings")}


def _insert(engine, table, **row) -> None:
    """Put one row in ``table`` with raw values, filling required columns."""
    from server.database.models import Base

    for c in Base.metadata.tables[table].columns:
        if c.name in row or c.nullable or c.server_default:
            continue
        kind = c.type.python_type if type(c.type).__name__ != "EncryptedString" else str
        if kind.__name__ == "datetime":
            row[c.name] = kind(2026, 1, 1)
        else:
            row[c.name] = 1 if kind in (int, bool) else f"{table}-{c.name}"
    raw = sa.table(table, *[sa.column(n) for n in row])
    with engine.begin() as conn:
        conn.execute(sa.insert(raw).values(**row))


def _read(engine, table, column):
    t = sa.table(table, sa.column(column))
    with engine.connect() as conn:
        return conn.execute(sa.select(t.c[column])).scalar_one()


def _wrap(table, backend, plain: bytes):
    if table == "project_settings":
        return "enc.v1:" + base64.urlsafe_b64encode(backend.encrypt(plain)).decode()
    return backend.encrypt(plain)


def _unwrap(table, backend, value) -> bytes:
    if table == "project_settings":
        value = base64.urlsafe_b64decode(value.removeprefix("enc.v1:"))
    return backend.decrypt(bytes(value))


def _rotate(engine, old, new, **kwargs):
    from server.crypto.rotation import rotate_root

    return rotate_root(
        engine, old_backend=old, new_backend=new, new_kms_key_id="new", **kwargs
    )


def test_every_wrapped_column_moves_to_the_new_root(env) -> None:
    engine, old, new = env
    for table in {t for t, _ in _columns()}:
        row = {
            c: _wrap(table, old, table.encode()) for t, c in _columns() if t == table
        }
        _insert(engine, table, **row)

    report = _rotate(engine, old, new)

    assert report.error_count == 0, report.errors
    for table, column in _columns():
        assert _unwrap(table, new, _read(engine, table, column)) == table.encode()
        assert report.places[table]["rotated"] >= 1
        assert f"{table}: " in report.summary()
    assert _read(engine, "kms_data_keys", "kms_key_id") == "new"
    assert _read(engine, "kms_data_keys", "rotated_at") is not None


def test_an_empty_batch_size_is_refused(env) -> None:
    with pytest.raises(ValueError, match="at least 1"):
        _rotate(*env, batch_size=0)


def test_second_run_finishes_and_loses_nothing(env) -> None:
    """A run that stopped half way: some values are already on the new root."""
    engine, old, new = env
    _insert(engine, "audit_signing_keys", wrapped_key=new.encrypt(b"done"))
    _insert(engine, "git_credentials", token=old.encrypt(b"todo"))

    report = _rotate(engine, old, new, batch_size=1)

    assert report.error_count == 0, report.errors
    assert new.decrypt(_read(engine, "audit_signing_keys", "wrapped_key")) == b"done"
    assert new.decrypt(_read(engine, "git_credentials", "token")) == b"todo"


def test_value_neither_root_opens_is_left_as_it_is(env) -> None:
    engine, old, new = env
    lost = _backend().encrypt(b"other root")
    _insert(engine, "audit_signing_keys", wrapped_key=lost)
    _insert(engine, "git_credentials", token=lost)
    # A bad row does not stop the next one; plaintext settings are left alone.
    _insert(engine, "git_credentials", id="z", token=old.encrypt(b"good"))
    _insert(engine, "project_settings", settings='{"theme": "dark"}')

    report = _rotate(engine, old, new)

    assert report.error_count == 2
    assert report.places["git_credentials"]["rotated"] == 1
    assert report.places["project_settings"]["skipped"] == 1
    assert _read(engine, "project_settings", "settings") == '{"theme": "dark"}'
    t = sa.table("git_credentials", sa.column("id"), sa.column("token"))
    with engine.connect() as conn:
        kept = sa.select(t.c.token).where(t.c.id != "z")
        assert conn.execute(kept).scalar_one() == lost
    assert report.places["audit_signing_keys"] == {
        "rotated": 0,
        "skipped": 0,
        "failed": 1,
    }
    assert _read(engine, "audit_signing_keys", "wrapped_key") == lost


def test_json_stores_move_to_the_new_root(env, tmp_path) -> None:
    engine, old, new = env
    lost = _wrap("project_settings", _backend(), b"x")
    (tmp_path / "settings.json").write_text(
        json.dumps(
            {
                "globalAnthropicApiKey": _wrap("project_settings", old, b"a"),
                "globalOpenAIApiKey": "plain",
                "theme": "dark",
            }
        )
    )
    (tmp_path / "claude-profiles.json").write_text(
        json.dumps({"profiles": [{"oauthToken": _wrap("project_settings", old, b"b")}]})
    )
    (tmp_path / "api-profiles.json").write_text(
        json.dumps({"profiles": [{"apiKey": lost}]})
    )

    report = _rotate(engine, old, new, data_dir=tmp_path)

    def load(name):
        return json.loads((tmp_path / name).read_text())

    app = load("settings.json")
    assert _unwrap("project_settings", new, app["globalAnthropicApiKey"]) == b"a"
    assert app["globalOpenAIApiKey"] == "plain" and app["theme"] == "dark"
    token = load("claude-profiles.json")["profiles"][0]["oauthToken"]
    assert _unwrap("project_settings", new, token) == b"b"
    assert load("api-profiles.json")["profiles"][0]["apiKey"] == lost
    assert report.places["settings.json"] == {"rotated": 1, "skipped": 1, "failed": 0}
    assert report.places["api-profiles.json"]["failed"] == 1


def test_rotation_list_matches_the_models(env) -> None:
    """A new encrypted column must be added to the rotation."""
    from server.crypto.rotation import _WRAPPED_COLUMNS

    listed = {(t, c) for t, (_, columns) in _WRAPPED_COLUMNS.items() for c in columns}
    assert listed == _columns()


def test_cli_rotates_database_and_data_dir(env, tmp_path, monkeypatch, capsys) -> None:
    from server.crypto import __main__ as cli
    from server.crypto.kms.fernet import FernetBackend
    from server.database.models import Base

    old_key, new_key = (secrets.token_bytes(32) for _ in range(2))
    old, new = FernetBackend(old_key), FernetBackend(new_key)
    url = f"sqlite:///{tmp_path / 'db.sqlite'}"
    engine = sa.create_engine(url)
    Base.metadata.create_all(engine)
    _insert(engine, "audit_signing_keys", wrapped_key=old.encrypt(b"sign"))
    store = tmp_path / "settings.json"
    store.write_text(
        json.dumps({"globalOpenAIApiKey": _wrap("project_settings", old, b"a")})
    )
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("KMS_FERNET_KEY", base64.urlsafe_b64encode(old_key).decode())
    monkeypatch.setenv("KMS_FERNET_KEY_NEW", base64.urlsafe_b64encode(new_key).decode())
    monkeypatch.setenv("APP_PROJECTS_DATA_DIR", str(tmp_path))
    hidden = []
    real = cli.rotate_root

    def spy(sync_engine, **kwargs):
        hidden.append(sync_engine.hide_parameters)
        return real(sync_engine, **kwargs)

    monkeypatch.setattr(cli, "rotate_root", spy)
    # The app data directory holds a second profiles file (credentials import).
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    imported = tmp_path / "home" / ".aifactory" / "claude-profiles.json"
    imported.parent.mkdir(parents=True)
    imported.write_text(
        json.dumps({"profiles": [{"oauthToken": _wrap("project_settings", old, b"i")}]})
    )

    assert cli.main(["rotate-root", "--new-kms-key-id", "new"]) == 0
    assert hidden == [True]

    assert new.decrypt(_read(engine, "audit_signing_keys", "wrapped_key")) == b"sign"
    token = json.loads(store.read_text())["globalOpenAIApiKey"]
    assert _unwrap("project_settings", new, token) == b"a"
    token = json.loads(imported.read_text())["profiles"][0]["oauthToken"]
    assert _unwrap("project_settings", new, token) == b"i"
    out = capsys.readouterr().out
    assert f"Data folder: {tmp_path}\n" in out
    assert "audit_signing_keys: rotated=1" in out
    assert f"{imported}: rotated=1" in out


def test_cli_uses_the_drivers_the_image_ships() -> None:
    from server.crypto.__main__ import _async_url

    for url in ("postgresql://u:p@h/d", "postgresql+asyncpg://u:p@h/d"):
        assert _async_url(url).drivername == "postgresql+asyncpg"
    assert _async_url("sqlite:////x.db").drivername == "sqlite+aiosqlite"


class _Either:
    """Like AWS KMS: decrypt works with whichever key made the blob."""

    def __init__(self, own, other) -> None:
        self.own, self.other = own, other

    def encrypt(self, plain: bytes) -> bytes:
        return self.own.encrypt(plain)

    def decrypt(self, blob: bytes) -> bytes:
        try:
            return self.own.decrypt(blob)
        except Exception:
            return self.other.decrypt(blob)


def test_a_value_the_new_root_opens_is_still_wrapped_again(env) -> None:
    engine, old, new = env
    _insert(engine, "git_credentials", token=old.encrypt(b"t"))

    for _ in range(2):
        report = _rotate(engine, _Either(old, new), _Either(new, old))
        assert report.error_count == 0, report.errors
        assert new.decrypt(_read(engine, "git_credentials", "token")) == b"t"


def test_new_root_that_cannot_decrypt_changes_nothing(env) -> None:
    engine, old, new = env
    blob = old.encrypt(b"t")
    _insert(engine, "git_credentials", token=blob)

    class EncryptOnly:
        encrypt = new.encrypt

        def decrypt(self, _blob: bytes) -> bytes:
            raise PermissionError("no decrypt grant")

    report = _rotate(engine, old, EncryptOnly())

    assert report.error_count == 1 and "new root" in report.places
    assert _read(engine, "git_credentials", "token") == blob


def test_database_error_is_reported_and_the_rest_still_runs(env) -> None:
    engine, old, new = env
    _insert(engine, "git_credentials", token=old.encrypt(b"t"))
    with engine.begin() as conn:
        conn.execute(sa.text("DROP TABLE audit_signing_keys"))

    report = _rotate(engine, old, new)

    assert report.places["audit_signing_keys"]["failed"] == 1
    assert report.places["git_credentials"]["rotated"] == 1
    assert new.decrypt(_read(engine, "git_credentials", "token")) == b"t"


def test_batch_that_does_not_commit_is_not_counted(env) -> None:
    engine, old, new = env
    blob = old.encrypt(b"t")
    _insert(engine, "git_credentials", token=blob)

    def refuse(conn) -> None:
        raise RuntimeError("commit failed")

    sa.event.listen(engine, "commit", refuse)
    try:
        report = _rotate(engine, old, new)
    finally:
        sa.event.remove(engine, "commit", refuse)

    assert report.places["git_credentials"] == {
        "rotated": 0,
        "skipped": 0,
        "failed": 1,
    }
    assert _read(engine, "git_credentials", "token") == blob


def test_value_changed_during_the_run_keeps_the_newer_value(env, tmp_path) -> None:
    _, old, new = env
    from server.database.models import Base

    engine = sa.create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}")
    Base.metadata.create_all(engine)
    _insert(engine, "git_credentials", token=old.encrypt(b"t"))
    newer = old.encrypt(b"newer")

    class Racing:
        decrypt = new.decrypt

        def encrypt(self, plain: bytes) -> bytes:
            if plain == b"t":
                table = sa.table("git_credentials", sa.column("token"))
                with engine.begin() as conn:
                    conn.execute(sa.update(table).values(token=newer))
            return new.encrypt(plain)

    report = _rotate(engine, old, Racing())

    assert report.places["git_credentials"]["failed"] == 1
    assert _read(engine, "git_credentials", "token") == newer


def _files(root) -> set[str]:
    return {str(p.relative_to(root)) for p in root.rglob("*")}


def _run(home, code: str, *args: str, **env: str):
    """Python in a fresh process with only HOME and ``env``: no server secrets."""
    return subprocess.run(
        [sys.executable, "-c", code, *args],
        cwd=WEB_SERVER,
        env={"HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1", **env},
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_data_dir_option_wins_and_the_folder_is_shown(tmp_path) -> None:
    keys = [base64.urlsafe_b64encode(secrets.token_bytes(32)).decode() for _ in "on"]
    url = f"sqlite:///{tmp_path / 'db.sqlite'}"
    from server.crypto.kms.fernet import FernetBackend
    from server.database.models import Base

    Base.metadata.create_all(sa.create_engine(url))
    old = FernetBackend(base64.urlsafe_b64decode(keys[0]))
    new = FernetBackend(base64.urlsafe_b64decode(keys[1]))
    home, chosen, other = (tmp_path / n for n in ("home", "chosen", "other"))
    for folder in (home, chosen, other):
        folder.mkdir()
    store = chosen / "settings.json"
    store.write_text(
        json.dumps({"globalOpenAIApiKey": _wrap("project_settings", old, b"a")})
    )

    done = _run(
        home,
        "import os, runpy, sys; sys.path.insert(0, os.getcwd()); "
        "os.chdir(sys.argv.pop(1)); "
        "runpy.run_module('server.crypto', run_name='__main__')",
        str(tmp_path),
        "rotate-root",
        "--new-kms-key-id",
        "new",
        "--data-dir",
        "chosen",
        DATABASE_URL=url,
        KMS_FERNET_KEY=keys[0],
        KMS_FERNET_KEY_NEW=keys[1],
        APP_PROJECTS_DATA_DIR=str(other),
    )

    assert done.returncode == 0, done.stdout + done.stderr
    token = json.loads(store.read_text())["globalOpenAIApiKey"]
    assert _unwrap("project_settings", new, token) == b"a"
    # A relative folder is shown in full.
    assert f"Data folder: {chosen}\n" in done.stdout
    assert "Not there: claude-profiles.json, api-profiles.json\n" in done.stdout
    # No ~/.aifactory is made just to look for the second profiles file.
    assert _files(home) == set()


@pytest.mark.parametrize("require", ["false", "true"])
def test_cli_needs_no_server_settings_and_creates_no_file(tmp_path, require) -> None:
    keys = [base64.urlsafe_b64encode(secrets.token_bytes(32)).decode() for _ in "on"]
    url = f"sqlite:///{tmp_path / 'db.sqlite'}"
    from server.database.models import Base

    Base.metadata.create_all(sa.create_engine(url))
    from server.crypto.kms.fernet import FernetBackend

    home = tmp_path / "home"
    (home / ".aifactory").mkdir(parents=True)
    old = FernetBackend(base64.urlsafe_b64decode(keys[0]))
    sealed = _wrap("project_settings", old, b"a")
    (home / ".aifactory" / "settings.json").write_text(
        json.dumps({"globalOpenAIApiKey": sealed})
    )
    (home / ".aifactory" / "claude-profiles.json").write_text('{"profiles": []}')
    before = _files(home)

    done = _run(
        home,
        "import runpy; runpy.run_module('server.crypto', run_name='__main__')",
        "rotate-root",
        "--new-kms-key-id",
        "new",
        DATABASE_URL=url,
        KMS_FERNET_KEY=keys[0],
        KMS_FERNET_KEY_NEW=keys[1],
        APP_REQUIRE_ENV_SECRETS=require,
    )

    assert done.returncode == 0, done.stdout + done.stderr
    # The default data folder is ~/.aifactory, and its profiles are listed once.
    assert f"Data folder: {home / '.aifactory'}\n" in done.stdout
    assert "Not there: api-profiles.json\n" in done.stdout
    assert "settings.json: rotated=1" in done.stdout
    assert done.stdout.count("claude-profiles.json:") == 1
    assert "audit_signing_keys: rotated=0" in done.stdout
    assert "First Run" not in done.stdout + done.stderr
    # A file with nothing sealed is not written again.
    profiles = home / ".aifactory" / "claude-profiles.json"
    assert profiles.read_text() == '{"profiles": []}'
    assert _files(home) == before


def test_errors_carry_no_file_content_or_row_values(env, tmp_path, caplog) -> None:
    engine, old, new = env
    _insert(engine, "git_credentials", token=old.encrypt(b"t"))
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "CREATE TRIGGER refuse BEFORE UPDATE ON git_credentials "
                "BEGIN SELECT RAISE(ABORT, 'MARKER-row-value'); END"
            )
        )
    # Not UTF-8: the decode error's repr holds the whole file.
    (tmp_path / "settings.json").write_bytes(b'{"k": "MARKER-plain-secret\xff"}')

    report = _rotate(engine, old, new, data_dir=tmp_path)

    assert report.places["git_credentials"]["failed"] == 1
    assert report.places["settings.json"]["failed"] == 1
    assert "MARKER" not in f"{report.errors} {report.summary()} {caplog.text}"


def test_row_and_value_errors_carry_no_exception_text(env, tmp_path) -> None:
    engine, old, new = env
    _insert(engine, "git_credentials", token=old.encrypt(b"t"))
    (tmp_path / "settings.json").write_text(
        json.dumps({"globalOpenAIApiKey": _wrap("project_settings", old, b"a")})
    )

    class Leaky:
        def encrypt(self, plain: bytes) -> bytes:
            if plain != bytes(32):  # the preflight probe
                raise ValueError(f"MARKER {plain!r}")
            return new.encrypt(plain)

        decrypt = new.decrypt

    report = _rotate(engine, old, Leaky(), data_dir=tmp_path)

    assert report.error_count == 2
    assert "MARKER" not in str(report.errors)


def test_json_store_written_during_the_run_keeps_the_newer_file(env, tmp_path) -> None:
    engine, old, new = env
    store = tmp_path / "settings.json"
    store.write_text(
        json.dumps({"globalOpenAIApiKey": _wrap("project_settings", old, b"a")})
    )

    class Racing:
        decrypt = new.decrypt

        def encrypt(self, plain: bytes) -> bytes:
            if plain == b"a":
                store.write_text('{"theme": "newer"}')
            return new.encrypt(plain)

    report = _rotate(engine, old, Racing(), data_dir=tmp_path)

    assert report.places["settings.json"] == {"rotated": 0, "skipped": 0, "failed": 1}
    assert store.read_text() == '{"theme": "newer"}'
