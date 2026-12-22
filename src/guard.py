"""Checks a query before it reaches the engine."""
import sqlglot
from sqlglot import exp

class Rejected(ValueError):
    """The message is shown to the model, so it says how to fix the query."""

def check(sql: str, tables: set[str]) -> list[str]:
    """Return the lakehouse tables a query reads (with repeats), or raise Rejected."""
    try:
        statements = [s for s in sqlglot.parse(sql, read="duckdb") if s]
    except sqlglot.errors.ParseError as e:
        raise Rejected(f"Could not parse the SQL: {str(e).splitlines()[0]}")
    if len(statements) != 1:
        raise Rejected("Send exactly one statement.")
    tree = statements[0]
    if not isinstance(tree, exp.Query):
        raise Rejected("Only SELECT queries are allowed.")
    ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    used = []
    for t in tree.find_all(exp.Table):
        name = t.name.lower()
        if not isinstance(t.this, exp.Identifier) or t.db or t.catalog:
            raise Rejected(f"Table functions, files and other schemas are not allowed. Use: {', '.join(sorted(tables))}.")
        if name in tables:
            used.append(name)
        elif name not in ctes:
            raise Rejected(f"Unknown table '{name}'. Use: {', '.join(sorted(tables))}.")
    return used
