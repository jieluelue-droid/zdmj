from app.db import ROOT, connect


def migrate(db):
    """串行应用当前 schema 中尚未执行的 SQL 迁移，并在同一事务登记版本。"""
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(510221704)")
        db.execute("CREATE TABLE IF NOT EXISTS schema_versions (name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())")
        done = {row[0] for row in db.execute("SELECT name FROM schema_versions")}
        for path in sorted((ROOT / "migrations").glob("*.sql")):
            if path.name not in done:
                db.execute(path.read_text(encoding="utf-8"))
                db.execute("INSERT INTO schema_versions(name) VALUES (%s)", (path.name,))


if __name__ == "__main__":
    with connect() as connection:
        migrate(connection)
