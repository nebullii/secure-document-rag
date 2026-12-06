import io
import json
import logging
import pathlib

import pytest

from load_transactions import COLUMNS, LoadError, run
from pii import PiiTokenizer

HEADER = ",".join(COLUMNS)
GOOD = [
    "T1001,2026-10-01,4821-9934-0071,Jordan A,credit,3120.00,Acme Payroll,ACH",
    "T1002,2026-10-02,5530-1187-0042,Maria L.,debit,184.32,Corner Market,card",
    "T1003,2026-10-03,4821-9934-0071,Jordan A,wire_out,9200.00,Overseas Ltd,wire",
]


def csv_text(rows):
    return "\n".join([HEADER, *rows]) + "\n"


class FakeVault:
    def __init__(self):
        self.items = {}

    def store(self, token, label, value):
        self.items[token] = (label, value)


class FakeS3:
    def __init__(self, text):
        self.data = text.encode()

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.data), "ContentLength": len(self.data)}


class FakeConn:
    """Mimics psycopg: rows only become visible in `table` when the transaction commits."""

    def __init__(self, table, fail=False):
        self.table, self.fail, self.pending = table, fail, None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def transaction(self):
        conn = self

        class Tx:
            def __enter__(self):
                conn.pending = {}

            def __exit__(self, exc_type, *rest):
                if exc_type is None:
                    conn.table.update(conn.pending)
                conn.pending = None
                return False
        return Tx()

    def cursor(self):
        conn = self

        class Cur:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def executemany(self, sql, records):
                assert "%s" in sql and "ON CONFLICT (txn_id)" in sql   # parameterized upsert only
                for r in records:
                    conn.pending[r[0]] = r
                if conn.fail:
                    raise RuntimeError("db down")
        return Cur()


@pytest.fixture
def tok():
    # analyzer never built: the loader must only call token_for
    return PiiTokenizer(b"test-key-not-a-real-secret", FakeVault())


def load(text, tok, table, fail=False):
    return run(FakeS3(text), tok, lambda: FakeConn(table, fail), bucket="b", key="k")


def test_good_csv_loads_all_rows_with_tokens(tok):
    table = {}
    stats = load(csv_text(GOOD), tok, table)
    assert stats["rows_loaded"] == 3 and stats["rows_rejected"] == 0
    assert tok._analyzer is None
    blob = repr(table)
    for real in ("Jordan A", "Maria L.", "4821-9934-0071", "5530-1187-0042"):
        assert real not in blob
    t = table["T1001"]
    assert t[2].startswith("TOK_ACCT_") and t[3].startswith("TOK_NAME_") and t[8] == "TXN-2026-10"
    assert tok.vault.items[t[3]] == ("NAME", "Jordan A")


def test_same_name_same_token_and_matches_documents(tok):
    table = {}
    load(csv_text(GOOD), tok, table)
    assert table["T1001"][3] == table["T1003"][3]
    assert table["T1001"][2] == table["T1003"][2]
    assert table["T1001"][3] != table["T1002"][3]
    # same token the document worker would produce for this person
    assert table["T1001"][3] == tok.token_for("NAME", "jordan  a")


@pytest.mark.parametrize("bad", [
    "X1004,2026-10-04,4821-9934-0071,Jordan A,credit,10.00,Shop,card",     # bad txn_id
    "T1004,2026-10-04,4821-9934-0071,Jordan A,credit,ten,Shop,card",       # bad amount
    "T1004,2026-10-04,4821-9934-0071,Jordan A,credit,1.005,Shop,card",     # too many decimals
    "T1004,2026-13-04,4821-9934-0071,Jordan A,credit,10.00,Shop,card",     # bad date
    "T1004,2026-10-04,4821-9934-0071,,credit,10.00,Shop,card",             # missing name
    "T1001,2026-10-04,4821-9934-0071,Jordan A,credit,10.00,Shop,card",     # duplicate txn_id
])
def test_one_bad_row_rejects_whole_load(tok, bad):
    table = {}
    with pytest.raises(LoadError) as e:
        load(csv_text(GOOD + [bad]), tok, table)
    assert table == {} and e.value.rejected == 1
    assert tok.vault.items == {}          # nothing tokenized before validation passes


def test_wrong_header_rejected(tok):
    with pytest.raises(LoadError):
        load("txn_id,amount\nT1001,1.00\n", tok, {})


def test_db_failure_mid_load_writes_nothing(tok):
    table = {}
    with pytest.raises(RuntimeError):
        load(csv_text(GOOD), tok, table, fail=True)
    assert table == {}


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(self.format(record))


@pytest.fixture
def logs():
    from worker import JsonFormatter, log
    h = Capture()
    h.setFormatter(JsonFormatter())
    log.addHandler(h)
    yield h.lines
    log.removeHandler(h)


def test_log_lines_have_counts_and_no_pii(tok, logs):
    table = {}
    load(csv_text(GOOD), tok, table)
    with pytest.raises(LoadError):
        load(csv_text(GOOD + ["T1004,2026-10-04,9999-8888-7777,Secret Person,credit,ten,Shop,card"]), tok, {})
    assert len(logs) == 2
    ok, bad = (json.loads(line) for line in logs)
    assert ok["rows_loaded"] == 3 and ok["rows_rejected"] == 0 and "ms" in ok
    assert bad["rows_loaded"] == 0 and bad["rows_rejected"] == 1
    tokens = {v for r in table.values() for v in r[2:4]}
    text = "\n".join(logs)
    for secret in ["Jordan", "Maria", "Secret Person", "4821-9934-0071", "9999-8888-7777", "TOK_", *tokens]:
        assert secret not in text, secret


def test_real_file_validates_if_mounted():
    from load_transactions import parse_rows
    path = pathlib.Path("/data/raw/restricted/transactions/transactions_2026-10.csv")
    if not path.exists():
        pytest.skip("data folder not mounted")
    assert len(parse_rows(path.read_text())) == 220
