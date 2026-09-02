"""Command-line entry point.

    python -m news_agent.cli run                    # full ingestion + export
    python -m news_agent.cli run --sections Markets FX Macro
    python -m news_agent.cli run --articles         # also fetch article bodies
    python -m news_agent.cli sources                # list active feeds
    python -m news_agent.cli add-source --vendor "My Blog" --url https://x/feed
    python -m news_agent.cli show --limit 20        # top stored headlines
"""
from __future__ import annotations

import argparse
import logging

from .config import Config
from .llm import Ledger
from .pipeline import run_pipeline
from .sources import (SECTIONS, FeedSource, add_user_source, all_feeds,
                      feeds_for)
from .storage import RecordStore


def _setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)-20s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S")


def cmd_run(args: argparse.Namespace) -> None:
    cfg = Config.load()
    cfg.fetch_articles = bool(args.articles) or cfg.fetch_articles
    result = run_pipeline(cfg, vendors=args.vendors, sections=args.sections,
                          export=not args.no_export,
                          signals=bool(args.signals), preset=args.preset)
    r = result.report
    print(f"\nrun #{result.run_id}: {result.raw_count} raw -> "
          f"{result.kept_count} kept")
    print(f"ranking: provider={r.get('provider')} model={r.get('model')} "
          f"scored={r.get('scored')}/{r.get('total')} fallback={r.get('fallback')}")
    if result.export_path:
        print(f"export:  {result.export_path}")
    if result.signals is not None:
        er = result.signals.report
        print(f"signals: preset={args.preset} candidates={er.get('candidates')} "
              f"accepted={er.get('accepted')} vetoed={er.get('vetoed')}")
        for o in result.signals.opportunities:
            hint = (f"  [{o.option_hint['class']} {o.option_hint['expiry_bucket']}"
                    f" {o.option_hint['moneyness']}]" if o.option_hint else "")
            pct = " (pct)" if o.levels_source == "fallback_pct" else ""
            print(f"  {o.direction.upper():5} {o.symbol:8} entry {o.entry_ref:.4g} "
                  f"stop {o.stop:.4g} target {o.target:.4g} "
                  f"score {o.score:.2f} [{o.firewall}]{pct}{hint}")
        if result.signals_path:
            print(f"         -> {result.signals_path}")
    print(f"db:      {cfg.db_path}")


def cmd_sources(args: argparse.Namespace) -> None:
    cfg = Config.load()
    feeds = feeds_for(all_feeds(cfg.user_sources_path, include_disabled=True),
                      sections=args.sections)
    for f in sorted(feeds, key=lambda s: (s.kind, s.section, s.vendor)):
        flag = " " if f.enabled else "x"
        print(f"[{flag}] {f.kind:7} {f.section:9} {f.mode:6} {f.vendor:22} {f.url}")
    print(f"\n{len(feeds)} feeds ({sum(1 for f in feeds if f.kind == 'user')} user-added)")


def cmd_add_source(args: argparse.Namespace) -> None:
    cfg = Config.load()
    src = FeedSource(vendor=args.vendor, section=args.section, mode=args.mode,
                     url=args.url, tier="user", kind="user")
    add_user_source(cfg.user_sources_path, src)
    print(f"added user source: {args.vendor} [{args.section}/{args.mode}] {args.url}")
    print(f"persisted to {cfg.user_sources_path}")


def cmd_show(args: argparse.Namespace) -> None:
    cfg = Config.load()
    with RecordStore(cfg.db_path) as store:
        rows = store.recent_headlines(limit=args.limit)
        total = store.count_news()
    for row in rows:
        score = f"{row['score']:.0f}" if row["score"] is not None else "-"
        print(f"{score:>3}  {row['vendor'][:18]:18}  {row['title'][:80]}")
    print(f"\n{len(rows)} shown / {total} stored")


def cmd_llm_stats(args: argparse.Namespace) -> None:
    cfg = Config.load()
    with Ledger(cfg.db_path) as ledger:
        rows = ledger.stats()
        total = ledger.total_cost()
    if not rows:
        print("no LLM calls recorded yet")
        return
    print(f"{'role':10} {'model':22} {'calls':>6} {'tokens':>9} {'cost$':>9} {'ok':>5}")
    for r in rows:
        print(f"{r['role'] or '-':10} {(r['model'] or '-')[:22]:22} "
              f"{r['calls']:>6} {r['tokens'] or 0:>9} "
              f"{r['cost'] or 0:>9.4f} {r['ok'] or 0:>5}")
    print(f"\ntotal estimated cost: ${total:.4f}")


def cmd_monitor(args: argparse.Namespace) -> None:
    import asyncio

    from .monitor.service import MonitorService

    cfg = Config.load()
    store = RecordStore(cfg.db_path)
    svc = MonitorService.create(cfg, store, preset=args.preset,
                                sections=args.sections,
                                signals=not args.no_signals)
    print(f"monitor starting (preset={args.preset}, "
          f"ticks={'∞' if args.max_ticks is None else args.max_ticks}); "
          "Ctrl+C to stop")
    try:
        summary = asyncio.run(svc.run(max_ticks=args.max_ticks))
        print(f"monitor done: {summary}")
    except KeyboardInterrupt:
        print("\nmonitor interrupted")
    finally:
        store.close()


def cmd_backtest(args: argparse.Namespace) -> None:
    from .backtest.replay import run_backtest

    cfg = Config.load()
    with RecordStore(cfg.db_path) as store:
        report = run_backtest(store, days=args.days)
        if args.save:
            store.save_backtest_report(report)
    print(f"\nbacktest {report.period}: {report.n_ideas} closed idea(s), "
          f"{report.n_open} still open, {report.n_no_data} without data")
    if report.n_ideas == 0:
        print("no graded ideas — stats not meaningful")
    else:
        print(f"hit rate {report.hit_rate:.0%}  avg RR {report.avg_rr:.2f}  "
              f"maxDD {report.max_dd:.1%}")
    for preset, stats in report.per_preset.items():
        print(f"  {preset:12} n={stats['n']:<3} hit {stats['hit_rate']:.0%} "
              f"avg RR {stats['avg_rr']:.2f}")
    if args.save:
        print("saved to backtest_reports")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="news_agent", description="Fused news agent (M0)")
    sub = p.add_subparsers(dest="command", required=True)

    r = sub.add_parser("run", help="fetch, rank, store, export")
    r.add_argument("--vendors", nargs="*", help="subset of vendors")
    r.add_argument("--sections", nargs="*", choices=list(SECTIONS))
    r.add_argument("--articles", action="store_true", help="fetch full article bodies")
    r.add_argument("--no-export", action="store_true", help="skip JSON export")
    r.add_argument("--signals", action="store_true",
                   help="M1: analyze + signal engine -> opportunities JSON")
    r.add_argument("--preset", default="normal",
                   choices=["conservative", "normal", "aggressive"],
                   help="aggressiveness preset for SL/TP + option hints")
    r.set_defaults(func=cmd_run)

    s = sub.add_parser("sources", help="list feeds")
    s.add_argument("--sections", nargs="*", choices=list(SECTIONS))
    s.set_defaults(func=cmd_sources)

    a = sub.add_parser("add-source", help="add a user RSS/scrape source")
    a.add_argument("--vendor", required=True)
    a.add_argument("--url", required=True)
    a.add_argument("--section", default="Business", choices=list(SECTIONS))
    a.add_argument("--mode", default="native", choices=["native", "gnews", "scrape"])
    a.set_defaults(func=cmd_add_source)

    sh = sub.add_parser("show", help="show stored headlines")
    sh.add_argument("--limit", type=int, default=25)
    sh.set_defaults(func=cmd_show)

    ls = sub.add_parser("llm-stats", help="LLM call cost/token ledger")
    ls.set_defaults(func=cmd_llm_stats)

    m = sub.add_parser("monitor",
                       help="M2: continuous session-aware monitor loop")
    m.add_argument("--preset", default="normal",
                   choices=["conservative", "normal", "aggressive"])
    m.add_argument("--sections", nargs="*", choices=list(SECTIONS))
    m.add_argument("--max-ticks", type=int, default=None,
                   help="stop after N ticks (default: run until Ctrl+C)")
    m.add_argument("--no-signals", action="store_true",
                   help="skip the LLM analyze/signals chain on news refresh")
    m.set_defaults(func=cmd_monitor)

    u = sub.add_parser("ui", help="M4: desktop app (PySide6)")
    u.add_argument("--no-autostart", action="store_true")
    u.set_defaults(func=lambda args: __import__(
        "news_agent.ui.app", fromlist=["run_app"]).run_app(
            ["--no-autostart"] if args.no_autostart else []))

    b = sub.add_parser("backtest",
                       help="M3: forward-grade stored opportunities")
    b.add_argument("--days", type=int, default=30)
    b.add_argument("--save", action="store_true",
                   help="persist the report (feeds the autonomy controller)")
    b.set_defaults(func=cmd_backtest)
    return p


def main(argv: list[str] | None = None) -> None:
    _setup_logging()
    args = build_parser().parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
