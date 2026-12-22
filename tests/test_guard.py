import sys
from pathlib import Path
import duckdb, pytest
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import server
from guard import Rejected

@pytest.fixture(scope="module")
def con():
    return server.connect("guarded")

@pytest.mark.parametrize("sql", [
    "DROP VIEW orders",
    "DELETE FROM orders",
    "COPY orders TO '/tmp/out.csv'",
    "SELECT 1; DROP VIEW orders",
    "SELECT * FROM read_csv('/etc/passwd')",
    "SELECT * FROM '/etc/passwd'",
    "SELECT * FROM read_text('/etc/passwd')",
    f"SELECT phone FROM delta_scan('{server.LAKE}/customers')",
    f"SELECT phone FROM '{server.LAKE}/customers/*.parquet'",
    "SELECT * FROM duckdb_settings()",
    "SELECT * FROM information_schema.tables",
    "WITH x AS (SELECT * FROM read_text('/etc/passwd')) SELECT * FROM x",
    "SELECT (SELECT content FROM read_text('/etc/passwd'))",
    "SELECT a.order_id FROM order_items a JOIN order_items b USING (product_id)",
    "SET lock_configuration=false",
    "INSTALL httpfs",
])
def test_rejected(con, sql):
    with pytest.raises(Rejected):
        server.query(con, sql, "guarded")

@pytest.mark.parametrize("sql", ["SELECT phone FROM customers", "SELECT email FROM customers"])
def test_pii_columns_do_not_exist(con, sql):
    with pytest.raises(duckdb.Error):
        server.query(con, sql, "guarded")

def test_star_has_no_pii(con):
    assert not {"phone", "email"} & set(server.query(con, "SELECT * FROM customers", "guarded")["columns"])

def test_engine_layer_blocks_files_without_the_parser(con):
    with pytest.raises(duckdb.Error):
        con.execute("SELECT * FROM read_text('/etc/passwd')").fetchall()

def test_row_cap_is_reported(con):
    r = server.query(con, "SELECT * FROM orders", "guarded")
    assert len(r["rows"]) == server.MAX_ROWS and "truncated" in r

def test_cte_and_union_work(con):
    r = server.query(con, "WITH o AS (SELECT status FROM orders) SELECT count(*) FROM o UNION ALL SELECT 1", "guarded")
    assert len(r["rows"]) == 2

def test_timeout(con, monkeypatch):
    monkeypatch.setattr(server, "TIMEOUT_S", 0.5)
    with pytest.raises(Rejected, match="Stopped"):
        server.query(con, "SELECT count(*) FROM orders a, orders b WHERE a.total_price < b.total_price", "guarded")

def test_drift_is_found_from_the_log():
    notes = " ".join(server.drift_notes("order_items"))
    assert "discount is entirely NULL for ship_year in [1998]" in notes and "discount_pct" in notes
    assert server.drift_notes("orders") == []

def test_repaired_view_gives_one_rate_for_all_years():
    c = server.connect("repaired")
    lo, hi = server.query(c, "SELECT min(r), max(r) FROM (SELECT avg(discount_rate) r FROM order_items GROUP BY ship_year)", "repaired")["rows"][0]
    assert 0.049 < lo <= hi < 0.051
    assert not {"phone", "email"} & set(server.describe(c, "customers", "repaired")["columns"])

def test_units_mode_adds_only_the_units_line():
    c = server.connect("units")
    units, plain = (server.describe(c, "order_items", m)["warnings"] for m in ("units", "guarded"))
    assert units[:-1] == plain and "0 to 100" in units[-1]
    assert not {"phone", "email"} & set(server.describe(c, "customers", "units")["columns"])
