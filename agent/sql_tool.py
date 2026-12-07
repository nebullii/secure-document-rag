"""SQL tool: transaction IDs in the question -> rows from Postgres, as extra sources for generate.

Not text-to-SQL. One fixed, parameterized query. The model never writes SQL.
Guardrails: role policy (same as documents), ID format, read-only DB user,
2 s statement timeout (set on the DB role), max rows.
"""
import os
import re

from chunk import allowed_roles               # the same access rule ingestion uses

SOURCE_DOC = "TXN-2026-10"                     # the file the table was loaded from
SOURCE_TITLE = "Deposit Account Transactions - October 2026"
SQL_ROLES = set(allowed_roles("restricted", "transactions"))
TXN_RE = re.compile(r"\bT\d{4}\b")             # IDs as people write them in questions
VALID_ID = re.compile(r"^T\d{4}$")             # checked again right before the query
MAX_IDS = 10
MAX_ROWS = 50
QUERY = ("SELECT txn_id, date, type, amount, counterparty, channel, account_token, customer_token "
         "FROM transactions WHERE txn_id = ANY(%s) ORDER BY txn_id LIMIT %s")


def find_txn_ids(question):
    """Up to 10 distinct transaction IDs, in the order they appear."""
    return list(dict.fromkeys(TXN_RE.findall(question.upper())))[:MAX_IDS]


def connect():
    """Read-only connection as agent_ro. Timeout and read-only mode are enforced by the DB role too."""
    import psycopg                             # imported here so tests need no database driver
    return psycopg.connect(os.environ["AGENT_DB_URL"], connect_timeout=3, autocommit=True,  # a failed query never poisons the next one
                           options="-c statement_timeout=2000 -c default_transaction_read_only=on")


def to_source(row):
    """One row -> one source the LLM can cite. Tokens stay tokens: no real PII."""
    txn_id, date, type_, amount, counterparty, channel, account, customer = row
    text = (f"Transaction {txn_id} on {date}: {type_} of ${amount:,.2f}, "
            f"counterparty {counterparty}, channel {channel}, account {account}, customer {customer}.")
    return {"chunk_id": f"sql:transactions:{txn_id}", "doc_id": SOURCE_DOC, "title": SOURCE_TITLE, "page": "table",
            "section": "transactions", "text": text, "route": "sql"}


def lookup(conn, question, role):
    """Returns (sources, check). check is 'passed', 'no_ids' or 'not_allowed'.
    A role that may not see transactions gets nothing, the same as an unknown ID,
    so the answer never reveals whether a transaction exists."""
    ids = find_txn_ids(question)
    if not ids:
        return [], "no_ids"
    if role not in SQL_ROLES:
        return [], "not_allowed"
    if not all(VALID_ID.match(i) for i in ids):       # defense in depth before touching the DB
        raise ValueError("bad transaction id")
    with conn.cursor() as cur:
        cur.execute(QUERY, (ids, MAX_ROWS))
        rows = cur.fetchall()
    return [to_source(r) for r in rows], "passed"
