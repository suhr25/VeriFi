from __future__ import annotations

import argparse
import sys
from pathlib import Path

from sqlalchemy import create_engine, func, inspect, select

from app.config import BASE_DIR
from app.storage.database import Base, engine, get_session, init_db
from app.storage.models import CompanyORM, DocumentORM, FinancialFactORM, IngestionRunORM, UserORM


def cmd_status(_args) -> None:
    db = get_session()
    try:
        print(f"Database: {engine.url.render_as_string(hide_password=True)}")
        for label, model in (("companies", CompanyORM), ("documents", DocumentORM), ("financial facts", FinancialFactORM),
                             ("users", UserORM), ("ingestion runs", IngestionRunORM)):
            print(f"  {label:16} {db.scalar(select(func.count()).select_from(model)):>6}")
        print("\nCompanies (last checked against the source):")
        for c in db.scalars(select(CompanyORM).order_by(CompanyORM.symbol)):
            docs = db.scalar(select(func.count()).select_from(DocumentORM).where(DocumentORM.company_id == c.company_id))
            latest = db.scalar(select(func.max(DocumentORM.period_end)).where(DocumentORM.company_id == c.company_id))
            print(f"  {c.symbol:11} {docs:>3} documents, latest quarter {latest}, synced {c.last_synced_at:%Y-%m-%d %H:%M}" if c.last_synced_at
                  else f"  {c.symbol:11} {docs:>3} documents, never synced")
    finally:
        db.close()


def cmd_sync(args) -> None:
    from app.datastore import sync
    from app.industry.universe import get_industry, list_industries

    summaries = [s for s in list_industries() if not args.industry or s.id == args.industry]
    if not summaries:
        sys.exit(f"No industry with id {args.industry!r}. Ids: {', '.join(s.id for s in list_industries())}")
    for summary in summaries:
        industry = get_industry(summary.id)
        missing, stale = sync.freshness(industry.companies)
        todo = industry.companies if args.all else missing + stale
        if not todo:
            print(f"{industry.name}: everything is up to date.")
            continue
        print(f"{industry.name}: syncing {len(todo)} companies...")
        warnings = sync.refresh(todo, industry.id)
        for w in warnings:
            print("  ! " + w)
    cmd_status(args)


def cmd_sync_listed(args) -> None:
    """Fetches filings for every NSE-listed company (the company directory and
    the NSE sector dashboards). Resumable: companies checked within
    --max-age-days are skipped, so an interrupted run picks up where it was."""
    import time
    from datetime import datetime, timedelta

    from app.datastore import store, sync
    from app.industry import listings
    from app.industry.universe import find_universe_company, industry_for_company

    companies = sorted(listings.directory().companies.values(), key=lambda c: c.symbol)
    if args.limit:
        companies = companies[: args.limit]
    cutoff = datetime.utcnow() - timedelta(days=args.max_age_days)
    db = get_session()
    try:
        checked = dict(db.execute(select(CompanyORM.company_id, CompanyORM.last_synced_at)).all())
    finally:
        db.close()
    todo = [c for c in companies if not (checked.get(store.company_id_for(c.symbol)) or datetime.min) > cutoff]
    print(f"{len(companies)} listed companies; {len(companies) - len(todo)} checked recently; fetching {len(todo)}.", flush=True)
    started, failed = time.time(), 0
    for i in range(0, len(todo), args.chunk):
        chunk = todo[i: i + args.chunk]
        refs = [find_universe_company(c.symbol) or c.ref() for c in chunk]
        # Dashboard companies keep their sector; everything else has none.
        by_industry: dict[str | None, list] = {}
        for ref in refs:
            industry = industry_for_company(ref.nse)
            by_industry.setdefault(industry.id if industry else None, []).append(ref)
        for industry_id, group in by_industry.items():
            failed += len(sync.refresh(group, industry_id))
        done = i + len(chunk)
        rate = done / max(time.time() - started, 1e-6)
        print(f"  {done}/{len(todo)}  failed {failed}  ~{(len(todo) - done) / rate / 60:.0f} min left", flush=True)
    print("Done.")


def cmd_reparse(args) -> None:
    """Drops the stored filings of the given companies and fetches them again,
    so they're read with the current parser (e.g. after support for a new
    results format). --empty picks every company whose filings yielded no revenue."""
    from sqlalchemy import delete

    from app.datastore import store, sync
    from app.industry.companies import ref_for
    from app.industry.universe import industry_for_company

    db = get_session()
    try:
        symbols = [s.upper() for s in args.symbols]
        if args.empty:
            with_rev = set(db.scalars(select(FinancialFactORM.company_id).where(FinancialFactORM.metric == "revenue").distinct()))
            stored = db.execute(select(CompanyORM.symbol, CompanyORM.company_id)
                                .join(DocumentORM, DocumentORM.company_id == CompanyORM.company_id).distinct()).all()
            symbols += [sym for sym, cid in stored if cid not in with_rev]
        for sym in dict.fromkeys(symbols):
            ref = ref_for(sym)
            if ref is None:
                print(f"  {sym}: not an NSE-listed company")
                continue
            cid = store.company_id_for(ref.nse)
            doc_ids = list(db.scalars(select(DocumentORM.document_id).where(DocumentORM.company_id == cid)))
            db.execute(delete(FinancialFactORM).where(FinancialFactORM.document_id.in_(doc_ids)))
            db.execute(delete(DocumentORM).where(DocumentORM.document_id.in_(doc_ids)))
            db.commit()
            home = industry_for_company(ref.nse)
            warnings = sync.refresh([ref], home.id if home else None)
            n = len(store.load_filings(db, cid))
            print(f"  {sym}: {len(doc_ids)} filings dropped, {n} quarters stored again" + (f" ({warnings[0]})" if warnings else ""))
    finally:
        db.close()


def cmd_classify(_args) -> None:
    """Rebuilds the NSE sector classification behind the generated sector
    dashboards. Run after sync-listed, so banks and insurers can be told apart
    by the format of their stored filings."""
    from collections import Counter

    from app.industry import sectors
    from app.industry.nse import _get
    from app.industry.universe import reload

    db = get_session()
    try:
        rows = db.execute(select(CompanyORM.symbol, FinancialFactORM.metric)
                          .join(FinancialFactORM, FinancialFactORM.company_id == CompanyORM.company_id)
                          .where(FinancialFactORM.metric.in_(("interest_earned", "solvency_ratio"))).distinct()).all()
    finally:
        db.close()
    formats = {sym: ("bank" if metric == "interest_earned" else "insurer") for sym, metric in rows}
    classification = sectors.build_classification(lambda url: _get(url).text, formats)
    sectors.save(classification)
    reload()
    print(f"Classified {len(classification)} companies into {len(set(v['sector'] for v in classification.values()))} NSE sectors.")
    for (sector, fmt), n in sorted(Counter((v["sector"], v["format"]) for v in classification.values()).items(), key=lambda x: -x[1]):
        print(f"  {n:>4}  {sector}{'' if fmt == 'indas' else f' ({fmt})'}")



def cmd_export_seed(args) -> None:
    """Writes stored filings to sample_data/filings_seed/ so offline (demo)
    mode and fresh databases can show the industry without the exchange."""
    import json
    from dataclasses import asdict

    from app.datastore import store
    from app.datastore.sync import SEED_DIR
    from app.industry.universe import get_industry, list_industries

    ids = [args.industry] if args.industry else [s.id for s in list_industries()]
    db = get_session()
    try:
        for industry_id in ids:
            industry = get_industry(industry_id)
            if industry is None:
                sys.exit(f"No industry with id {industry_id!r}.")
            written = 0
            for ref in industry.companies:
                for filing in store.load_filings(db, store.company_id_for(ref.nse)):
                    if not filing.url:
                        continue
                    name = filing.url.rstrip("/").rsplit("/", 1)[-1].rsplit(".", 1)[0] + ".json"
                    data = {k: v for k, v in asdict(filing).items() if v is not None}
                    (SEED_DIR / name).write_text(json.dumps(data), encoding="utf-8")
                    written += 1
            print(f"{industry.name}: wrote {written} filings to {SEED_DIR}")
    finally:
        db.close()


def cmd_make_admin(args) -> None:
    db = get_session()
    try:
        user = db.scalar(select(UserORM).where(UserORM.email == args.email.strip().lower()))
        if user is None:
            sys.exit(f"No account with email {args.email}. Create it on the sign-up page first.")
        user.role = "admin"
        db.commit()
        print(f"{user.name} <{user.email}> is now an admin.")
    finally:
        db.close()


def cmd_import_sqlite(args) -> None:
    path = Path(args.path)
    if not path.exists():
        sys.exit(f"No SQLite file at {path}")
    source = create_engine(f"sqlite:///{path}")
    source_tables = set(inspect(source).get_table_names())
    db = get_session()
    try:
        for table in Base.metadata.sorted_tables:
            if table.name not in source_tables:
                continue
            pk = [c.name for c in table.primary_key.columns]
            existing = {tuple(r) for r in db.execute(select(*[table.c[k] for k in pk]))}
            with source.connect() as conn:
                source_cols = {c["name"] for c in inspect(source).get_columns(table.name)}
                rows = [dict(r._mapping) for r in conn.execute(select(*[table.c[c] for c in table.c.keys() if c in source_cols]))]
            new = [r for r in rows if tuple(r[k] for k in pk) not in existing]
            if table.name == "users":
                for r in new:
                    r.setdefault("role", "viewer")
            if new:
                db.execute(table.insert(), new)
            print(f"  {table.name:22} {len(new):>5} copied, {len(rows) - len(new):>5} already present")
        db.commit()
    finally:
        db.close()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="VeriFi management commands")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="show what the database holds").set_defaults(func=cmd_status)
    p = sub.add_parser("sync", help="fetch new filings from the source")
    p.add_argument("--all", action="store_true", help="re-check every company, not only stale ones")
    p.add_argument("--industry", help="only this industry id (see sample_data/industries.json)")
    p.set_defaults(func=cmd_sync)
    p = sub.add_parser("sync-listed", help="fetch filings for every NSE-listed company (resumable)")
    p.add_argument("--limit", type=int, default=0, help="only the first N companies (by symbol)")
    p.add_argument("--chunk", type=int, default=40, help="companies per progress line")
    p.add_argument("--max-age-days", type=float, default=3, help="skip companies checked more recently than this")
    p.set_defaults(func=cmd_sync_listed)
    sub.add_parser("classify", help="rebuild the NSE sector classification").set_defaults(func=cmd_classify)
    p = sub.add_parser("reparse", help="drop and re-fetch companies' filings with the current parser")
    p.add_argument("symbols", nargs="*", help="NSE symbols")
    p.add_argument("--empty", action="store_true", help="also every company whose filings yielded no revenue")
    p.set_defaults(func=cmd_reparse)
    p = sub.add_parser("export-seed", help="save stored filings as offline seed data")
    p.add_argument("industry", nargs="?", help="industry id (default: all)")
    p.set_defaults(func=cmd_export_seed)
    p = sub.add_parser("make-admin", help="give a user admin rights")
    p.add_argument("email")
    p.set_defaults(func=cmd_make_admin)
    p = sub.add_parser("import-sqlite", help="copy an old SQLite database into the current database")
    p.add_argument("path", nargs="?", default=str(BASE_DIR / "data" / "financial_research_agent.db"))
    p.set_defaults(func=cmd_import_sqlite)

    args = parser.parse_args(argv)
    init_db()
    args.func(args)


if __name__ == "__main__":
    main()
