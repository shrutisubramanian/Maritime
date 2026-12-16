#!/usr/bin/env python
"""Create a deterministic 44-row legacy fixture for rehearsal and tests.

Loads ops/legacy_migration/legacy_schema.sql into an EMPTY scratch database and
inserts exactly the production row counts (44 total):
users 7, profiles 3, documents 4, jobs 2, notifications 1, quotes 3,
reviews 1, service_categories 19, service_requests 4.

This is synthetic data shaped like production. It contains NO production
records. Ids are fixed so validations are reproducible.

    python ops/legacy_migration/make_legacy_fixture.py --url "$LEGACY_URL"

Refuses to touch a database that already has the `users` table.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import sys
import uuid

import psycopg2

SCHEMA_SQL = pathlib.Path(__file__).with_name("legacy_schema.sql")

NS = uuid.UUID("11111111-2222-3333-4444-555555555555")


def uid(*parts: str) -> str:
    return str(uuid.uuid5(NS, ":".join(parts)))


NOW = dt.datetime(2026, 6, 1, 12, 0, 0, tzinfo=dt.timezone.utc)


def build_rows():
    users = []
    roles = ["client", "provider", "provider", "admin", "supplier", "client", "provider"]
    for i, role in enumerate(roles):
        users.append(dict(
            id=uid("user", str(i)), email=f"user{i}@example.com",
            password_hash="$2b$12$" + "x" * 50, role=role,
            full_name=f"User {i}", phone=None if i % 2 else f"+65900000{i:02d}",
            is_verified=(i % 2 == 0), created_at=NOW, last_login=NOW if i else None,
        ))

    categories = []
    groups = ["Inspection", "Repair", "Logistics", "Crewing", "Compliance"]
    for i in range(19):
        categories.append(dict(
            id=uid("cat", str(i)), name=f"Category {i:02d}",
            category_group=groups[i % len(groups)],
        ))

    # persisted enum NAMES are lowercase for native PG enums
    profiles = []
    for i in range(3):
        profiles.append(dict(
            id=uid("profile", str(i)), user_id=users[i + 1]["id"],
            position="Director", company_name=f"Company {i}",
            bio=None, years_experience=5 + i,
            skills=json.dumps(["inspection", "repair"]) if i == 0 else None,
            ports_served=json.dumps(["Singapore", "Fujairah"]) if i == 1 else None,
            availability_status=["available", "busy", "unavailable"][i],
            verification_status=["pending", "verified", "rejected"][i],
            badge_label="Top Rated" if i == 0 else None,
            rating_avg=4.5 - i * 0.5, jobs_completed=10 + i,
            created_at=NOW, updated_at=NOW,
        ))

    doc_types = ["cdc", "coc", "surveyor_license", "other"]
    documents = []
    for i in range(4):
        documents.append(dict(
            id=uid("doc", str(i)), user_id=users[1 + i % 3]["id"],
            document_type=doc_types[i],
            file_url=f"documents/user{i}.pdf",
            ocr_extracted=json.dumps({"raw": f"payload-{i}"}) if i % 2 == 0 else None,
            verification_score=0.9 if i == 0 else None,
            status=["pending", "verified", "rejected", "pending"][i],
            created_at=NOW, updated_at=NOW,
        ))

    requests = []
    for i in range(4):
        requests.append(dict(
            id=uid("req", str(i)), client_id=users[0]["id"],
            service_type=["Hull Inspection", "Engine Repair", "Supply", "Survey"][i],
            port=["Singapore", "Fujairah", "Rotterdam", "Mumbai"][i],
            description=f"Request {i}" if i % 2 == 0 else None,
            urgency=["low", "medium", "high", "medium"][i],
            status=["open", "quoted", "assigned", "completed"][i],
            created_at=NOW, updated_at=NOW,
        ))

    # 'pending' deliberately present: it has no QuoteStatus member and must be
    # resolved explicitly by the operator.
    quotes = []
    for i in range(3):
        quotes.append(dict(
            id=uid("quote", str(i)), request_id=requests[i]["id"],
            provider_id=users[1]["id"], amount=1000.0 + i * 250,
            currency="USD", message=f"Quote {i}" if i else None,
            status=["accepted", "rejected", "pending"][i],
            created_at=NOW, updated_at=NOW,
        ))

    jobs = []
    for i in range(2):
        jobs.append(dict(
            id=uid("job", str(i)), request_id=requests[i]["id"],
            provider_id=users[1]["id"], quote_id=quotes[i]["id"],
            status=["active", "completed"][i],
            started_at=NOW, completed_at=NOW if i else None,
            created_at=NOW,
        ))

    reviews = [dict(
        id=uid("review", "0"), job_id=jobs[1]["id"], reviewer_id=users[0]["id"],
        reviewed_user_id=users[1]["id"], rating=5, comment="Good work",
        created_at=NOW,
    )]

    notifications = [dict(
        id=uid("notif", "0"), user_id=users[0]["id"], title="New quote",
        message="You received a quote", type="quote", is_read=False,
        created_at=NOW,
    )]

    return {
        "users": users, "service_categories": categories, "profiles": profiles,
        "documents": documents, "service_requests": requests, "quotes": quotes,
        "jobs": jobs, "reviews": reviews, "notifications": notifications,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", required=True, help="empty scratch database URL")
    args = ap.parse_args(argv)

    conn = psycopg2.connect(args.url)
    conn.autocommit = False
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT to_regclass('public.users')")
            if cur.fetchone()[0] is not None:
                print("REFUSED: this database already has a `users` table.", file=sys.stderr)
                return 1
            cur.execute(SCHEMA_SQL.read_text())

        data = build_rows()
        for table in ["users", "service_categories", "profiles", "documents",
                      "service_requests", "quotes", "jobs", "reviews", "notifications"]:
            rows = data[table]
            cols = list(rows[0].keys())
            sql = (f'INSERT INTO "{table}" ({", ".join(cols)}) '
                   f'VALUES ({", ".join(["%s"] * len(cols))})')
            with conn.cursor() as cur:
                for row in rows:
                    cur.execute(sql, [row[c] for c in cols])
        conn.commit()

        with conn.cursor() as cur:
            total = 0
            for table in data:
                cur.execute(f'SELECT count(*) FROM "{table}"')
                n = cur.fetchone()[0]
                total += n
                print(f"{table:22} {n:>3}")
            print(f"{'TOTAL':22} {total:>3}")
        return 0
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        print(f"FAILED: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
