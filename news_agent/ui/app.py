"""Qt application bootstrap (W4-J1, [FABLE]): qasync engine<->UI bridge.

One event loop (qasync) hosts BOTH the Qt UI and the asyncio MonitorService,
so there is no cross-thread traffic at all: the UI timer polls an immutable
``ApiState`` snapshot (built from the store on the shared loop thread), and
every button press either mutates the service directly (same loop) or runs
its blocking work via ``asyncio.to_thread``.

Controls wired here:
    Pause/Resume  -> stop the service task / start a fresh one
    Kill switch   -> stop + clear the task board + persist "killed" flag
    Add symbol    -> manual WATCH entry
    Test role     -> one tiny completion through the registry (thread)
    Save key      -> update .env (values never logged or displayed)
    Force conservative -> audited manual Directive + live preset change
    Run backtest  -> replay in a thread, report saved

``--self-test DIR`` runs offscreen: seeds a demo store, renders every tab to
PNGs, enumerates every button, then exits — the interface-verification mode.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from ..config import PROJECT_ROOT, Config
from ..models import utcnow
from ..storage import RecordStore
from .state import build_api_state, cost_ledger_rows, model_registry_rows

log = logging.getLogger("news_agent.ui.app")


class AppController:
    """Owns the service lifecycle + button behavior. Qt-free logic where
    possible so the pieces stay testable."""

    def __init__(self, cfg: Config, store: RecordStore, window,
                 service_factory) -> None:
        self.cfg = cfg
        self.store = store
        self.window = window
        self._service_factory = service_factory
        self.service = None
        self._task: asyncio.Task | None = None
        self.killed = False

    # --- service lifecycle ---------------------------------------------------
    def start(self) -> None:
        if self.running or self.killed:
            return
        self.service = self._service_factory(self._ui_alert)
        self._task = asyncio.get_event_loop().create_task(self.service.run())
        log.info("monitor task started")

    def stop(self) -> None:
        if self.service is not None:
            self.service.request_stop()

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def toggle_run(self) -> None:
        if self.running:
            self.stop()
        elif self.killed:
            self.window.show_message(
                "Kill switch", "Kill switch engaged — restart the app to "
                "resume monitoring.")
        else:
            self.start()

    def kill_switch(self) -> None:
        self.killed = True
        self.stop()
        if self.service is not None:
            self.service.task_board.restore_state({})   # nothing pending
        self.store.state_set("kill_switch", {"engaged_at": utcnow().isoformat()})
        self.window.append_alert("KILL SWITCH: monitor stopped, scheduled "
                                 "tasks cleared")

    def _ui_alert(self, alert) -> None:
        self.window.append_alert(
            f"[{alert.at[:19]}] {alert.kind}: {alert.title} — {alert.detail}")
        try:
            from ..monitor.notify import toast_sink
            toast_sink(alert)
        except Exception:  # noqa: BLE001  (toast optional; UI log is primary)
            pass

    # --- buttons -------------------------------------------------------------
    def add_source(self, vendor: str, url: str, section: str,
                   mode: str) -> None:
        vendor, url = vendor.strip(), url.strip()
        if not vendor or not url.startswith(("http://", "https://")):
            self.window.show_message("Sources",
                                     "Vendor name and a valid URL required.")
            return
        from ..sources import FeedSource, add_user_source
        add_user_source(self.cfg.user_sources_path, FeedSource(
            vendor=vendor, section=section, mode=mode, url=url,
            tier="user", kind="user"))
        self.window.append_alert(f"source added: {vendor} [{section}/{mode}]")
        self.refresh_sources()

    def refresh_sources(self) -> None:
        try:
            from ..sources import all_feeds
            self.window.apply_sources(
                all_feeds(self.cfg.user_sources_path, include_disabled=True))
        except Exception:  # noqa: BLE001
            log.exception("sources panel refresh failed")

    def add_symbol(self, text: str) -> None:
        symbol = (text or "").strip().upper()
        if not symbol:
            return
        self.store.watchlist_set(symbol, "WATCH", "added manually via UI")
        self.window.append_alert(f"watchlist: {symbol} added (WATCH)")

    def watch_history(self, symbol: str) -> list[dict]:
        return self.store.watchlist_history(symbol)

    def force_conservative(self) -> None:
        from ..contracts.schemas import Directive
        directive = Directive(
            id=f"manual-conservative-{utcnow().strftime('%Y%m%d%H%M%S')}",
            reason="manual override from UI",
            evidence_refs=("ui:manual",),
            aggressiveness_preset="conservative")
        self.store.save_directives([directive])
        if self.service is not None:
            self.service.preset = "conservative"
        self.window.append_alert("autonomy: preset forced to conservative "
                                 "(audited)")

    def test_role(self, role: str) -> None:
        async def run() -> None:
            def call() -> str:
                from ..llm import Ledger, Registry
                ledger = Ledger(self.cfg.db_path)
                try:
                    registry = Registry.load(self.cfg, ledger=ledger)
                    if not registry.available(role):
                        return "no key / SDK for this role"
                    registry.complete(role, "Reply with exactly: ok",
                                      "connectivity test")
                    return "ok"
                finally:
                    ledger.close()
            try:
                result = await asyncio.to_thread(call)
            except Exception as exc:  # noqa: BLE001
                result = f"failed: {str(exc)[:120]}"
            self.window.append_alert(f"model test [{role}]: {result}")
            self.window.show_message("Model test", f"{role}: {result}")
        asyncio.get_event_loop().create_task(run())

    def save_key(self, env_var: str, value: str) -> None:
        """Upsert one key in .env. The value is never logged or echoed."""
        path = PROJECT_ROOT / ".env"
        lines = (path.read_text(encoding="utf-8").splitlines()
                 if path.is_file() else [])
        lines = [l for l in lines if not l.startswith(f"{env_var}=")]
        lines.append(f"{env_var}={value}")
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        import os
        os.environ[env_var] = value
        if env_var.startswith(("FINNHUB_", "ALPACA_")):
            # a mid-session key paste fixes get_quote immediately, but symbols
            # blacklisted while the key was missing stay poisoned (D1)
            from ..data.quotes import clear_symbol_cache
            clear_symbol_cache()
        self.window.append_alert(f"saved {env_var} to .env")
        self.refresh_models()

    def get_bars(self, symbol: str, lookback_days: int = 150) -> None:
        """Fetch daily bars off-thread (yfinance is blocking network I/O) and
        hand them to the window once ready. Fire-and-forget like test_role:
        the window renders a "loading" state immediately and apply_chart()
        delivers the result asynchronously."""
        async def run() -> None:
            def call():
                from ..data.daily import get_daily_bars
                return get_daily_bars(symbol, lookback_days)
            try:
                bars = await asyncio.to_thread(call)
            except Exception:  # noqa: BLE001  (chart panel degrades, not crash)
                log.exception("chart fetch failed for %s", symbol)
                bars = None
            self.window.apply_chart(symbol, bars)
        asyncio.get_event_loop().create_task(run())

    def run_backtest(self) -> None:
        async def run() -> None:
            self.window.backtest_status.setText("running…")

            def call():
                from ..backtest.replay import run_backtest
                with RecordStore(self.cfg.db_path) as own:
                    report = run_backtest(own)
                    own.save_backtest_report(report)
                    return report
            try:
                report = await asyncio.to_thread(call)
                self.window.backtest_status.setText(
                    f"done: {report.n_ideas} closed, hit {report.hit_rate:.0%}")
            except Exception as exc:  # noqa: BLE001
                self.window.backtest_status.setText(f"failed: {str(exc)[:80]}")
            self.refresh_slow()
        asyncio.get_event_loop().create_task(run())

    # --- refresh -------------------------------------------------------------
    def refresh_snapshot(self) -> None:
        extras = {"running": self.running, "kill_switch": self.killed}
        live_preset = getattr(self.service, "preset", None)
        if live_preset:                 # never clobber the stored preset
            extras["preset"] = live_preset
        snap = build_api_state(self.store, extra_status=extras)
        self.window.apply_snapshot(snap, extras=extras)

    def refresh_models(self) -> None:
        try:
            rows = model_registry_rows(self.cfg)
            cost_rows, total = cost_ledger_rows(self.cfg.db_path)
            self.window.apply_models(rows, cost_rows, total)
        except Exception:  # noqa: BLE001
            log.exception("model panel refresh failed")

    def refresh_slow(self) -> None:
        """Lower-frequency panels: directives + backtest reports + models."""
        try:
            self.window.apply_directives(self.store.recent_directives(limit=30))
            self.window.apply_backtests(
                self.store.recent_backtest_reports(limit=15))
        except Exception:  # noqa: BLE001
            log.exception("slow panel refresh failed")
        self.refresh_models()
        self.refresh_sources()


def _make_service_factory(cfg: Config, store: RecordStore):
    def factory(alert_sink):
        from ..monitor.cotrigger import CoTrigger
        from ..monitor.notify import Notifier
        from ..monitor.service import MonitorService
        return MonitorService.create(
            cfg, store,
            notifier=Notifier(sink=alert_sink),
            cotrigger=CoTrigger())
    return factory


def run_app(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="news_agent.ui")
    parser.add_argument("--self-test", metavar="DIR",
                        help="offscreen render: screenshots + control audit")
    parser.add_argument("--no-autostart", action="store_true",
                        help="do not start the monitor on launch")
    args = parser.parse_args(argv)

    import qasync
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    from .main_window import MainWindow

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(name)-24s %(levelname)-7s %(message)s",
                        datefmt="%H:%M:%S")
    app = QApplication(sys.argv[:1])
    from PySide6.QtGui import QFont
    app.setFont(QFont("Segoe UI", 9))
    loop = qasync.QEventLoop(app)
    asyncio.set_event_loop(loop)

    cfg = Config.load()
    if args.self_test:
        cfg = _seed_demo_config(Path(args.self_test))
    store = RecordStore(cfg.db_path)

    controller: AppController = None  # type: ignore[assignment]
    callbacks = {
        "toggle_run": lambda: controller.toggle_run(),
        "kill_switch": lambda: controller.kill_switch(),
        "add_symbol": lambda text: controller.add_symbol(text),
        "add_source": lambda v, u, s, m: controller.add_source(v, u, s, m),
        "watch_history": lambda sym: controller.watch_history(sym),
        "force_conservative": lambda: controller.force_conservative(),
        "test_role": lambda role: controller.test_role(role),
        "save_key": lambda env, val: controller.save_key(env, val),
        "run_backtest": lambda: controller.run_backtest(),
        "get_bars": lambda sym, lookback=150: controller.get_bars(sym, lookback),
    }
    window = MainWindow(callbacks)
    controller = AppController(cfg, store, window,
                               _make_service_factory(cfg, store))

    fast = QTimer(interval=2000, timeout=controller.refresh_snapshot)
    slow = QTimer(interval=15000, timeout=controller.refresh_slow)
    controller.refresh_snapshot()
    controller.refresh_slow()
    fast.start()
    slow.start()
    window.show()

    if args.self_test:
        rc = _self_test(app, window, Path(args.self_test))
        store.close()
        return rc

    if not args.no_autostart:
        loop.call_soon(controller.start)
    try:
        with loop:
            loop.run_forever()
    finally:
        controller.stop()
        store.close()
    return 0


# --- self-test (interface verification) --------------------------------------
def _seed_demo_config(out_dir: Path) -> Config:
    """A throwaway config + store seeded so every panel renders content."""
    from ..backtest.replay import TradeOutcome, build_report
    from ..contracts.schemas import Directive, MacroEvent
    from ..risk.firewall import Candidate, Firewall

    out_dir.mkdir(parents=True, exist_ok=True)
    cfg = Config()
    cfg.output_dir = out_dir
    cfg.db_path = out_dir / "demo.db"
    cfg.user_sources_path = out_dir / "sources.json"

    now = utcnow().isoformat()
    with RecordStore(cfg.db_path) as store:
        fw = Firewall()
        long_opp = fw.vet(Candidate(
            symbol="NVDA", asset="equity", direction="long", entry_ref=217.55,
            stop=206.59, target=235.80, atr=7.30, score=0.63,
            thesis="AI demand accelerating", news_ids=("https://x/nvda",),
            preset="normal",
            option_hint={"class": "call", "expiry_bucket": "2-6w",
                         "moneyness": "ATM"})).opportunity
        short_opp = fw.vet(Candidate(
            symbol="INTC", asset="equity", direction="short", entry_ref=89.49,
            stop=98.12, target=75.11, atr=5.75, score=0.49,
            thesis="foundry losses deepen", news_ids=("https://x/intc",),
            preset="normal")).opportunity
        store.save_opportunities([o for o in (long_opp, short_opp) if o])
        store.watchlist_set("NVDA", "MONITORING", "opportunity accepted",
                            at=now)
        store.watchlist_set("EURUSD", "WATCH", "news discovery", at=now)
        store.watchlist_set("AMD", "FLAGGED", "vetoed candidate", at=now)
        store.upsert_macro_events([MacroEvent(
            when=now, country="US", event="Nonfarm payrolls",
            importance="high", consensus=180.0, previous=175.0, actual=None,
            kind="scheduled")])
        store.save_directives([Directive(
            id="demo-hold", reason="2/3 passing backtests — holding normal",
            evidence_refs=("backtest:demo",),
            aggressiveness_preset="normal")])
        store.save_backtest_report(build_report([
            TradeOutcome("a", "NVDA", "long", "normal", 100, 108, "target",
                         2.0, 8.0, "2026-08-20", "2026-08-24"),
            TradeOutcome("b", "AMD", "long", "normal", 100, 96, "stop",
                         -1.0, -4.0, "2026-08-21", "2026-08-22"),
        ], period="demo"))
        store.state_set("monitor", {"session": "regular", "preset": "normal",
                                    "last_news_at": now,
                                    "failures": {"news": 0}})
    return cfg


def _self_test(app, window, out_dir: Path) -> int:
    from PySide6.QtWidgets import QPushButton

    out_dir.mkdir(parents=True, exist_ok=True)
    names = []
    for i in range(window.nav_list.count()):
        window.nav_list.setCurrentRow(i)
        app.processEvents()
        label = window.nav_list.item(i).text().lower()
        window.grab().save(str(out_dir / f"tab_{i}_{label}.png"))
        names.append(label)
    buttons = [(b.text() or b.objectName(), b.isEnabled())
               for b in window.findChildren(QPushButton)]
    report = out_dir / "controls.txt"
    report.write_text(
        "tabs: " + ", ".join(names) + "\n" +
        "\n".join(f"button: {t!r} enabled={e}" for t, e in buttons) + "\n",
        encoding="utf-8")
    print(f"self-test: {window.nav_list.count()} tabs rendered, "
          f"{len(buttons)} buttons found -> {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_app())
