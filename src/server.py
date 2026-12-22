"""MCP server over a Delta lakehouse. MODE is one of:

  naive    any SQL, every column, every row
  guarded  read-only checks, limits, no PII, and warnings about schema drift
  units    guarded, plus a warning that states each column's unit
  repaired guarded, plus a view that merges the renamed column
"""
import json, os, threading
from pathlib import Path
import duckdb
import pyarrow as pa
from deltalake import DeltaTable
from mcp.server.fastmcp import FastMCP
from guard import Rejected, check

LAKE = Path(__file__).resolve().parent.parent / "lake"
TABLES = ["customers", "orders", "order_items", "support_tickets"]
HIDDEN = {"customers": ["phone", "email"]}
REPAIRED = {"order_items": "* EXCLUDE (discount, discount_pct), coalesce(discount, discount_pct / 100) AS discount_rate"}
UNITS = {"order_items": "Units: discount is a fraction from 0 to 1 (0.05 means 5%). discount_pct is a percentage from 0 to 100 (5.0 means 5%)."}
MODE = os.environ.get("MODE", "guarded")
MAX_ROWS = int(os.environ.get("MAX_ROWS", 50))
MAX_SCAN_ROWS = int(os.environ.get("MAX_SCAN_ROWS", 10_000_000))
TIMEOUT_S = float(os.environ.get("TIMEOUT_S", 10))

def connect(mode: str) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("INSTALL delta; LOAD delta")
    for t in TABLES:
        cols = "*"
        if mode != "naive" and t in HIDDEN:
            cols = f"* EXCLUDE ({', '.join(HIDDEN[t])})"
        if mode == "repaired":
            cols = REPAIRED.get(t, cols)
        con.execute(f"CREATE VIEW {t} AS SELECT {cols} FROM delta_scan('{LAKE / t}')")
    if mode != "naive":
        # Second layer: even if the parser check misses something, the engine can only read the lake.
        con.execute(f"SET allowed_directories=['{LAKE}']")
        con.execute("SET enable_external_access=false")
        con.execute("SET memory_limit='4GB'")
        con.execute("SET lock_configuration=true")
    return con

def file_stats(table: str) -> list[dict]:
    return pa.table(DeltaTable(str(LAKE / table)).get_add_actions(flatten=True)).to_pylist()

def row_count(table: str) -> int:
    return sum(f["num_records"] for f in file_stats(table))

def drift_notes(table: str) -> list[str]:
    """Find columns that are empty in some partitions but not others, from Delta file statistics.

    Reads only the transaction log, so it costs nothing at query time."""
    dt = DeltaTable(str(LAKE / table))
    parts = dt.metadata().partition_columns
    if not parts:
        return []
    key, notes, files = parts[0], [], file_stats(table)
    for field in dt.schema().fields:
        if field.name in parts:
            continue
        rows, nulls = {}, {}
        for f in files:
            p = f[f"partition.{key}"]
            n = f.get(f"null_count.{field.name}")
            rows[p] = rows.get(p, 0) + f["num_records"]
            nulls[p] = nulls.get(p, 0) + (f["num_records"] if n is None else n)
        empty = sorted(p for p in rows if nulls[p] == rows[p])
        if empty and len(empty) < len(rows):
            filled = sorted(set(rows) - set(empty))
            notes.append(f"{field.name} is entirely NULL for {key} in {empty}; it has values only for {key} in {filled}.")
    if notes:
        notes.append("Columns that swap like this were probably renamed. Compare their value ranges before combining them: units may differ.")
    return notes

def describe(con, table: str, mode: str) -> dict:
    if table not in TABLES:
        raise Rejected(f"Unknown table '{table}'. Use: {', '.join(TABLES)}.")
    out = {"table": table, "rows": row_count(table),
           "columns": {r[0]: r[1] for r in con.execute(f"DESCRIBE {table}").fetchall()}}
    if mode == "guarded" or (mode == "repaired" and table not in REPAIRED):
        out["warnings"] = drift_notes(table)
    if mode == "units":
        out["warnings"] = drift_notes(table) + ([UNITS[table]] if table in UNITS else [])
    return out

def query(con, sql: str, mode: str) -> dict:
    if mode == "naive":
        cur = con.execute(sql)
        return {"columns": [d[0] for d in cur.description or []], "rows": cur.fetchall()}
    scanned = sum(row_count(t) for t in check(sql, set(TABLES)))
    if scanned > MAX_SCAN_ROWS:
        raise Rejected(f"This query would read {scanned:,} rows; the limit is {MAX_SCAN_ROWS:,}. "
                       "Read each large table once, and aggregate instead of self-joining.")
    timer = threading.Timer(TIMEOUT_S, con.interrupt)
    timer.start()
    try:
        cur = con.execute(sql)
        rows = cur.fetchmany(MAX_ROWS + 1)
    except duckdb.InterruptException:
        raise Rejected(f"Stopped after {TIMEOUT_S:g}s. Filter or aggregate first.")
    finally:
        timer.cancel()
    out = {"columns": [d[0] for d in cur.description], "rows": rows[:MAX_ROWS]}
    if len(rows) > MAX_ROWS:
        out["truncated"] = f"Only the first {MAX_ROWS} rows are shown. Use COUNT or another aggregate for totals."
    return out

def build(mode: str) -> FastMCP:
    con, mcp = connect(mode), FastMCP("lakehouse", log_level="ERROR")

    def reply(fn) -> str:
        try:
            return json.dumps(fn(), default=str)
        except (Rejected, duckdb.Error) as e:
            return json.dumps({"error": str(e)})

    @mcp.tool()
    def list_tables() -> str:
        """List the tables in the lakehouse."""
        return json.dumps(TABLES)

    @mcp.tool()
    def describe_table(table: str) -> str:
        """Show a table's columns, types and row count. Call this before querying a table."""
        return reply(lambda: describe(con, table, mode))

    @mcp.tool()
    def run_sql(sql: str) -> str:
        """Run a DuckDB SQL query against the lakehouse and return the rows."""
        return reply(lambda: query(con, sql, mode))

    return mcp

if __name__ == "__main__":
    build(MODE).run()
