import pytest

from app.db import transaction


@pytest.fixture
def table(conn):
    conn.execute("CREATE TABLE t (x INTEGER)")
    return conn


def test_transaction_commits_on_success(table):
    with transaction(table):
        table.execute("INSERT INTO t VALUES (1)")
    assert table.execute("SELECT count(*) FROM t").fetchone()[0] == 1


def test_transaction_rolls_back_everything_on_error(table):
    with pytest.raises(RuntimeError):
        with transaction(table):
            table.execute("INSERT INTO t VALUES (1)")
            table.execute("INSERT INTO t VALUES (2)")
            raise RuntimeError("fail mid-transaction")
    assert table.execute("SELECT count(*) FROM t").fetchone()[0] == 0
