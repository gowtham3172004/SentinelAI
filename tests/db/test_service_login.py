"""Service logins: never privileged, limited to one group role, idempotent to (re)create."""

from __future__ import annotations

import secrets
from collections.abc import Iterator

import psycopg
import pytest
from psycopg import sql
from typer.testing import CliRunner

from sentinelai.adapters.db.authority import load_matrix
from sentinelai.adapters.db.roles import LoginRoleError, ensure_login
from sentinelai.adapters.db.session import tenant_transaction
from sentinelai.adapters.db.telemetry_store import resolve_tenant
from sentinelai.cli.main import app

pytestmark = pytest.mark.db
GROUPS = set(load_matrix().roles)


@pytest.fixture
def login_name(db_url: str) -> Iterator[str]:
    name = "svc_test_" + secrets.token_hex(4)
    yield name
    with psycopg.connect(db_url, autocommit=True) as conn:
        conn.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(name)))


def _as(db_url: str, name: str, password: str) -> psycopg.Connection:
    return psycopg.connect(psycopg.conninfo.make_conninfo(db_url, user=name, password=password))


def test_login_is_unprivileged_and_limited_to_its_group(db_url: str, login_name: str) -> None:
    password = secrets.token_urlsafe(24)
    with psycopg.connect(db_url, autocommit=True) as admin:
        assert ensure_login(admin, login_name, "r_telemetry", password, GROUPS) is True

    with _as(db_url, login_name, password) as conn:
        flags = conn.execute(
            "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb FROM pg_roles "
            "WHERE rolname = current_user"
        ).fetchone()
        assert flags == (False, False, False, False)
        tenant = resolve_tenant(conn, "default")
        with tenant_transaction(conn, tenant, role="r_telemetry"):
            conn.execute("SELECT count(*) FROM log_events").fetchone()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SET ROLE r_api")
        conn.rollback()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SET ROLE sentinel_owner")


def test_rerun_rotates_password(db_url: str, login_name: str) -> None:
    old, new = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    with psycopg.connect(db_url, autocommit=True) as admin:
        ensure_login(admin, login_name, "r_telemetry", old, GROUPS)
        assert ensure_login(admin, login_name, "r_telemetry", new, GROUPS) is False
    with _as(db_url, login_name, new) as conn:
        assert conn.execute("SELECT current_user").fetchone() == (login_name,)
    with pytest.raises(psycopg.OperationalError):
        _as(db_url, login_name, old).close()


@pytest.mark.parametrize(
    ("name", "group", "password", "match"),
    [
        ("postgres", "r_telemetry", "x" * 20, "invalid login name"),
        ("r_sneaky", "r_telemetry", "x" * 20, "invalid login name"),
        ("Bad-Name", "r_telemetry", "x" * 20, "invalid login name"),
        ("svc_ok", "sentinel_owner", "x" * 20, "unknown group role"),
        ("svc_ok", "r_telemetry", "short", "at least 16"),
    ],
)
def test_rejects_unsafe_requests(
    db_url: str, name: str, group: str, password: str, match: str
) -> None:
    with (
        psycopg.connect(db_url, autocommit=True) as admin,
        pytest.raises(LoginRoleError, match=match),
    ):
        ensure_login(admin, name, group, password, GROUPS)


def test_cli_reads_password_from_environment_and_never_prints_it(
    db_url: str, login_name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    password = secrets.token_urlsafe(24)
    monkeypatch.setenv("SENTINELAI_ADMIN_DATABASE_URL", db_url)
    monkeypatch.setenv("TEST_LOGIN_PASSWORD", password)
    args = ["db", "create-login", login_name, "--group", "r_telemetry",
            "--password-env", "TEST_LOGIN_PASSWORD"]  # fmt: skip
    first = CliRunner().invoke(app, args)
    second = CliRunner().invoke(app, args)
    assert first.exit_code == 0, first.output
    assert "created" in first.output
    assert "updated" in second.output
    assert password not in first.output + second.output

    monkeypatch.delenv("TEST_LOGIN_PASSWORD")
    missing = CliRunner().invoke(app, args)
    assert missing.exit_code == 2
    assert "TEST_LOGIN_PASSWORD is not set" in missing.output
