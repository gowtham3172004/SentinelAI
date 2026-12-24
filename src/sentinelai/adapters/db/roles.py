"""Service login roles (docs/guides/deploying.md).

Every Sentinel service connects with its own login role, which is a member of exactly one
group role from the authority matrix (for example ``r_telemetry``). The login is never a
superuser and never bypasses row-level security. The services also switch to their group role
in every transaction, so the login's own privileges never widen what a transaction can do.
"""

from __future__ import annotations

import re

import psycopg
from psycopg import sql

from sentinelai.adapters.redaction import register_secret

_LOGIN_NAME = re.compile(r"^[a-z][a-z0-9_]{2,62}$")
_RESERVED = frozenset({"postgres", "sentinel_owner", "public"})
MIN_PASSWORD_CHARS = 16


class LoginRoleError(ValueError):
    pass


def ensure_login(
    conn: psycopg.Connection, name: str, group: str, password: str, known_groups: set[str]
) -> bool:
    """Create or update login ``name`` as a member of ``group``. Returns True if created.

    Idempotent: re-running rotates the password and re-asserts the safe attributes.
    """
    if not _LOGIN_NAME.match(name) or name in _RESERVED or name.startswith("r_"):
        raise LoginRoleError(
            f"invalid login name '{name}' (lowercase letters, digits and _; not r_*, postgres "
            "or sentinel_owner)"
        )
    if group not in known_groups:
        raise LoginRoleError(
            f"unknown group role '{group}' (known: {', '.join(sorted(known_groups))})"
        )
    if len(password) < MIN_PASSWORD_CHARS:
        raise LoginRoleError(f"password must be at least {MIN_PASSWORD_CHARS} characters")
    register_secret(password)

    login = sql.Identifier(name)
    attributes = sql.SQL(
        "LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD {}"
    ).format(sql.Literal(password))
    with conn.transaction():
        exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (name,)).fetchone()
        verb = sql.SQL("ALTER ROLE") if exists else sql.SQL("CREATE ROLE")
        conn.execute(sql.SQL("{} {} WITH {}").format(verb, login, attributes))
        conn.execute(sql.SQL("GRANT {} TO {}").format(sql.Identifier(group), login))
    return exists is None
