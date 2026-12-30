#!/usr/bin/env python3
"""Import pg_data_import.sql into a PostgreSQL database using psycopg (already in requirements).

Usage (from backend/ directory):
    python scripts/import_to_pg.py "postgresql://USER:PASS@HOST/DBNAME?sslmode=require"
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

SQL_FILE = Path(__file__).resolve().parent.parent / "pg_data_import_utf8.sql"


def main() -> None:
    if len(sys.argv) < 2:
        print("Usage: python scripts/import_to_pg.py \"<database_url>\"")
        sys.exit(1)

    db_url = sys.argv[1]
    # Normalise URL for psycopg
    if db_url.startswith("postgres://"):
        db_url = db_url.replace("postgres://", "postgresql://", 1)

    if not SQL_FILE.exists():
        print(f"ERROR: {SQL_FILE} not found. Run export_sqlite_to_pg.py first.")
        sys.exit(1)

    file_size_mb = SQL_FILE.stat().st_size / 1_048_576
    print(f"SQL file: {SQL_FILE} ({file_size_mb:.1f} MB)")
    print(f"Connecting to: {db_url[:40]}...")

    try:
        import psycopg  # psycopg3
    except ImportError:
        try:
            import psycopg2 as psycopg  # fallback
        except ImportError:
            print("ERROR: neither psycopg nor psycopg2 is installed.")
            print("Install with: pip install psycopg[binary]")
            sys.exit(1)

    print("Reading SQL file...")
    sql_content = SQL_FILE.read_text(encoding="utf-8-sig", errors="replace")  # utf-8-sig strips BOM automatically

    # Remove superuser-only commands not available on Neon/Supabase free tier.
    # Data is inserted in correct FK order so disabling FK triggers is not required.
    sql_content = sql_content.replace("SET session_replication_role = replica;", "-- SET session_replication_role = replica; (removed - not needed)")
    sql_content = sql_content.replace("SET session_replication_role = DEFAULT;", "-- SET session_replication_role = DEFAULT; (removed - not needed)")

    print("Connecting to database...")
    try:
        conn = psycopg.connect(db_url)
    except Exception as e:
        print(f"ERROR connecting: {e}")
        sys.exit(1)

    print("Connected. Executing import (this may take a few minutes)...")
    start = time.time()

    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(sql_content)
        elapsed = time.time() - start
        print(f"\nImport completed successfully in {elapsed:.1f}s")
    except Exception as e:
        print(f"\nERROR during import: {e}")
        conn.close()
        sys.exit(1)
    finally:
        conn.close()

    # Verify
    print("\nVerifying row counts...")
    try:
        conn2 = psycopg.connect(db_url)
        with conn2:
            with conn2.cursor() as cur:
                for table in ["websites", "pages", "seo_issues", "users"]:
                    cur.execute(f'SELECT COUNT(*) FROM "{table}"')
                    count = cur.fetchone()[0]
                    print(f"  {table}: {count} rows")
        conn2.close()
    except Exception as e:
        print(f"Verification error: {e}")

    print("\nDone. Your data is now in PostgreSQL.")


if __name__ == "__main__":
    main()
