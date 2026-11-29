"""Run SQL against the silver Delta table in S3.

Usage: python sql.py "SELECT doc_id, version, count(*) FROM chunks GROUP BY ALL"
"""

import sys

import duckdb

TABLE = "s3://bank-rag-docs-219244752688/silver/chunks"

con = duckdb.connect()
for ext in ("httpfs", "aws", "delta"):
    con.install_extension(ext)
    con.load_extension(ext)
con.execute("CREATE SECRET (TYPE s3, PROVIDER credential_chain, REGION 'us-east-2')")
con.execute(f"CREATE VIEW chunks AS SELECT * FROM delta_scan('{TABLE}')")
print(con.sql(sys.argv[1]))
