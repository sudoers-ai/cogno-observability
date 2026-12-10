"""``redact_dsn`` removes a DSN password and keeps the address. Pure; synthetic DSNs only."""

from __future__ import annotations

import pytest

from cogno_observability import redact_dsn


@pytest.mark.parametrize("dsn,gone,kept", [
    ("postgresql://user:s3cret@db:5432/app", "s3cret", "db:5432/app"),
    # A password containing `@` and `:` — the case a naive `[^@]*@` regex truncates, leaking its
    # tail. The authority is cut at the first `/` and the userinfo at the LAST `@`.
    ("postgresql://u:p@ss:w0rd@db:5432/app", "p@ss:w0rd", "db:5432/app"),
    ("postgres://u:pw@h/app?sslmode=require", "pw", "sslmode=require"),
    ("host=db port=5432 user=user password=s3cret dbname=app", "s3cret", "dbname=app"),
    ("host=db password='sp aced' dbname=app", "sp aced", "dbname=app"),
    ("postgresql://db:5432/app", "", "db:5432/app"),             # no credentials at all
    ("postgresql://user@db/app", "", "user@db/app"),             # user, no password
])
def test_redact_dsn_removes_the_password_and_keeps_the_address(dsn, gone, kept):
    """Pure, and tested on the IRREGULAR spellings — that is where the leak lives.

    KILLED BY: replacing the parse with a single `://[^:]*:[^@]*@` regex; the `p@ss:w0rd` row
    then keeps `ss:w0rd` in the output and fails.
    """
    out = redact_dsn(dsn)
    if gone:
        assert gone not in out
        assert "***" in out
    assert kept in out


def test_redact_dsn_is_total_on_empty():
    assert redact_dsn("") == ""


def test_a_key_that_merely_ends_in_password_is_left_alone():
    """``(?<![\\w-])`` so ``extrapassword=`` (a key that ends in ``password``) is not the field."""
    dsn = "host=db extrapassword=keepme dbname=app"
    assert redact_dsn(dsn) == dsn
