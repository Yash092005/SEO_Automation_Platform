#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SQLite -> PostgreSQL data export script.

Reads the local seo_automation.db SQLite database and generates a
PostgreSQL-compatible SQL INSERT dump.

Usage (from backend/ directory):
    python scripts/export_sqlite_to_pg.py > pg_data_import.sql 2>export_log.txt
    # Then import into Postgres:
    psql "$DATABASE_URL" < pg_data_import.sql

Safety:
  - Read-only: never modifies the source SQLite file.
  - Generates INSERT ... ON CONFLICT DO NOTHING (idempotent).
  - Skips alembic_version (Alembic manages that itself).
  - Uses session_replication_role=replica to skip FK triggers during bulk load.
"""

from __future__ import annotations

import io
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

# Path to the SQLite database (relative to this script's location)
SQLITE_PATH = Path(__file__).resolve().parent.parent / "seo_automation.db"

# Tables to skip - managed by Alembic or empty/ephemeral
SKIP_TABLES = {"alembic_version"}

# Tables in FK-safe insertion order (parents must come before children)
# Derived from: PRAGMA foreign_key_list() on every table
TABLE_ORDER = [
    # Level 0 — no FK dependencies
    "users",
    # Level 1 — depend only on users
    "websites",
    # Level 2 — depend on users + websites
    "website_members",
    "settings",
    "integrations",
    "jobs",
    "crawl_runs",         # -> users, websites
    "github_pull_requests",  # -> websites
    # Level 3 — depend on websites + crawl_runs + pages
    "pages",              # -> websites
    # Level 4 — depend on pages + crawl_runs
    "seo_audits",         # -> pages, crawl_runs
    "github_events",      # -> websites, crawl_runs
    "seo_roadmaps",       # -> websites, crawl_runs
    # Level 5 — depend on seo_audits / pages
    "seo_issues",         # -> pages, seo_audits
    "ga4_metrics",        # -> websites, pages
    "gsc_metrics",        # -> websites, pages
    "semrush_metrics",    # -> websites, pages
    "historical_metrics", # -> websites, pages
    "priority_scores",    # -> websites, pages
    # Level 6 — depend on github_pull_requests
    "github_commits",          # -> websites, github_pull_requests
    "deployment_analyses",     # -> websites, github_pull_requests
    # Level 7 — depend on deployment_analyses / pages
    "github_changes",          # -> websites, pages, deployment_analyses
    "seo_experiments",         # -> websites, pages, github_pull_requests, deployment_analyses
    # Level 8 — depend on seo_experiments
    "seo_experiment_checkpoints",  # -> seo_experiments
    # Level 9 — AI / recommendations
    "ai_recommendations",      # -> websites, pages, crawl_runs, seo_audits
    "recommendation_scores",   # -> websites, pages, crawl_runs, ai_recommendations
    # Level 10 — intent profiles (depend on pages, crawl_runs)
    "page_intent_profiles",    # -> websites, pages, crawl_runs
    # Level 11 — keyword_opportunities depends on page_intent_profiles
    "keyword_opportunities",   # -> websites, pages, page_intent_profiles
    # Level 12 — competitor analysis
    "competitor_analyses",     # -> websites, pages
    "competitor_results",      # -> competitor_analyses
]



def get_boolean_columns(cur: sqlite3.Cursor, table: str) -> set:
    """Return set of column names declared as BOOLEAN in SQLite schema."""
    cur.execute(f"PRAGMA table_info('{table}')")
    return {row[1] for row in cur.fetchall() if row[2].upper() in ("BOOLEAN", "BOOL")}


def pg_literal(value, is_bool: bool = False) -> str:
    """Convert a Python value to a PostgreSQL literal string."""
    if value is None:
        return "NULL"
    if is_bool:
        # SQLite stores booleans as 0/1 integers
        return "TRUE" if int(value) else "FALSE"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    s = str(value)
    s = s.replace("'", "''")
    return f"'{s}'"


def export_table(cur: sqlite3.Cursor, table: str, out, batch_size: int = 100) -> int:
    """Write INSERT statements for one table. Returns row count."""
    offset = 0
    count = 0
    columns = None
    bool_cols: set = set()

    while True:
        try:
            cur.execute(f'SELECT * FROM "{table}" LIMIT {batch_size} OFFSET {offset}')
            rows = cur.fetchall()
        except Exception as e:
            print(f"  WARNING: Error reading {table} at offset {offset}: {e}", file=sys.stderr)
            break

        if not rows:
            break

        if columns is None:
            columns = [d[0] for d in cur.description]
            bool_cols = get_boolean_columns(cur, table)

        col_list_str = ", ".join(f'"{c}"' for c in columns)

        for row in rows:
            try:
                values = ", ".join(
                    pg_literal(v, is_bool=(columns[i] in bool_cols))
                    for i, v in enumerate(row)
                )
                out.write(
                    f'INSERT INTO "{table}" ({col_list_str}) VALUES ({values}) ON CONFLICT DO NOTHING;\n'
                )
                count += 1
            except Exception as e:
                print(f"  WARNING: Skipping row in {table} at offset {offset + count}: {e}", file=sys.stderr)

        offset += len(rows)
        if len(rows) < batch_size:
            break

    return count


def main() -> None:
    if not SQLITE_PATH.exists():
        print(f"ERROR: SQLite database not found at {SQLITE_PATH}", file=sys.stderr)
        sys.exit(1)

    print(f"Opening SQLite database: {SQLITE_PATH}", file=sys.stderr)
    
    # Open with URI mode and immutable flag to avoid WAL issues
    try:
        conn = sqlite3.connect(f"file:{SQLITE_PATH}?mode=ro", uri=True, timeout=30)
    except Exception as e:
        print(f"WARNING: Could not open read-only, trying normal mode: {e}", file=sys.stderr)
        conn = sqlite3.connect(str(SQLITE_PATH), timeout=30)

    conn.row_factory = sqlite3.Row

    cur = conn.cursor()

    cur.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
    all_tables = {row[0] for row in cur.fetchall()}

    print(f"Found tables: {sorted(all_tables)}", file=sys.stderr)

    ordered = [t for t in TABLE_ORDER if t in all_tables]
    remaining = sorted(all_tables - set(ordered) - SKIP_TABLES)
    tables_to_export = ordered + remaining

    # Write directly to a UTF-8 file (avoids PowerShell BOM issue with > redirect)
    output_path = Path(__file__).resolve().parent.parent / "pg_data_import_utf8.sql"
    print(f"Writing to: {output_path}", file=sys.stderr)
    out = open(output_path, "w", encoding="utf-8", newline="\n")

    out.write("-- ============================================================\n")
    out.write("-- SEO Automation Platform - SQLite to PostgreSQL data dump\n")
    out.write(f"-- Generated: {datetime.now(timezone.utc).isoformat()}Z\n")
    out.write("-- Source: seo_automation.db\n")
    out.write("-- ============================================================\n\n")

    # Disable FK checks during bulk load; re-enable after
    out.write("SET session_replication_role = replica;  -- disables FK triggers\n")
    out.write("BEGIN;\n\n")

    total = 0
    for table in tables_to_export:
        if table in SKIP_TABLES:
            continue
        out.write(f"-- Table: {table}\n")
        n = export_table(cur, table, out)
        out.write("\n")
        print(f"  Exported {table}: {n} rows", file=sys.stderr)
        total += n

    out.write("COMMIT;\n\n")

    # Reset sequences to avoid PK collisions on future inserts
    out.write("-- Reset sequences to avoid PK conflicts on future inserts\n")
    seq_tables = [
        "users", "websites", "pages", "seo_issues", "seo_audits",
        "crawl_runs", "ai_recommendations", "recommendation_scores",
        "priority_scores", "ga4_metrics", "gsc_metrics", "integrations",
        "keyword_opportunities", "page_intent_profiles", "jobs",
        "historical_metrics", "seo_roadmaps", "seo_experiments",
        "competitor_analyses", "competitor_results",
    ]
    for table in seq_tables:
        if table in all_tables:
            out.write(
                f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), "
                f"COALESCE(MAX(id), 1)) FROM \"{table}\";\n"
            )

    out.write("\n-- Import complete.\n")
    out.flush()
    out.close()
    conn.close()
    print(f"\nTotal rows exported: {total}", file=sys.stderr)
    print(f"SQL file written to: {output_path}", file=sys.stderr)



if __name__ == "__main__":
    main()
