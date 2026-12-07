import pytest

import sql_tool as sql


class FakeConn:
    """Records the query; returns fixed rows."""
    def __init__(self, rows=()):
        self.rows, self.calls = list(rows), []

    def cursor(self):
        conn = self

        class Cur:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def execute(self, query, params): conn.calls.append((query, params))
            def fetchall(self): return conn.rows
        return Cur()


ROW = ("T2088", "2026-10-21", "debit", 28500, "Offshore Holdings Ltd", "wire", "TOK_ACCT_a", "TOK_NAME_b")


@pytest.mark.parametrize("question, ids", [
    ("Who was the counterparty on transaction T2088?", ["T2088"]),
    ("Transactions T1002, T1003 and T1004", ["T1002", "T1003", "T1004"]),
    ("what about t1006", ["T1006"]),
    ("T1006 again, T1006", ["T1006"]),
    ("Application LA-10300 for $48,000", []),                 # not a transaction
    ("T20881 is too long, XT2088 is glued", []),
])
def test_find_txn_ids(question, ids):
    assert sql.find_txn_ids(question) == ids


def test_ids_are_capped():
    assert len(sql.find_txn_ids(" ".join(f"T{1000 + i}" for i in range(30)))) == sql.MAX_IDS


def test_query_is_parameterized_with_a_row_limit():
    conn = FakeConn([ROW])
    rows, check = sql.lookup(conn, "T2088; DROP TABLE transactions", "compliance")
    query, params = conn.calls[0]
    assert params == (["T2088"], sql.MAX_ROWS) and "DROP" not in query and "%s" in query
    assert check == "passed" and rows[0]["doc_id"] == sql.SOURCE_DOC


def test_role_without_access_never_touches_the_db():
    conn = FakeConn([ROW])
    assert sql.lookup(conn, "T2088", "teller") == ([], "not_allowed")
    assert conn.calls == []


def test_roles_follow_the_document_policy():
    assert sql.SQL_ROLES == {"loan_officer", "compliance"}


def test_unknown_id_returns_nothing():
    assert sql.lookup(FakeConn([]), "T9999", "compliance") == ([], "passed")


def test_source_has_tokens_not_real_values():
    src = sql.to_source(ROW)
    assert "TOK_NAME_b" in src["text"] and "$28,500.00" in src["text"]
    assert src["chunk_id"] == "sql:transactions:T2088" and src["route"] == "sql"
    assert src["title"] == "Deposit Account Transactions - October 2026"
