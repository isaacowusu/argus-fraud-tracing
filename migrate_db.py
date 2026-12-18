"""
Thin CLI around db.migrate(). Run as:  python migrate_db.py

Prints what the migration did. Idempotent — running it twice is a no-op.
Makes one backup of argus.db named argus.db.bak-<UTC timestamp> the first
time it touches an existing database.
"""
import db


def main():
    print(f"DB: {db.DB_PATH}")
    conn = db.connect()
    try:
        db.migrate(conn)
        print("Migration complete.")
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(cases)")}
        print("cases columns:", sorted(cols))
        users_cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)")}
        print("users columns:", sorted(users_cols))
        ctr = conn.execute("SELECT value FROM counters WHERE name='case'").fetchone()
        print("case counter:", ctr["value"] if ctr else "(unset)")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
