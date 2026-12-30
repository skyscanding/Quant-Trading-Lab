"""Run one grid without the desktop window. No live endpoint or model calls."""

import argparse
import signal
import sys
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from threading import Event
from time import sleep

from .engine import Engine
from .fake import FakeBroker
from .grid import Grid, InputError
from .models import Refused, Unclear
from .runtime import CYCLE_SECONDS, ROOT, lock_database
from .store import NY, Store


def check(broker):
    broker.cash()
    broker.positions()
    orders = broker.open_orders()
    day = broker.calendar(datetime.now(NY).date())
    quote = broker.quotes(["AAPL"]).get("AAPL")
    if not quote or not quote.time or not quote.last or quote.last <= 0:
        raise Unclear("AAPL snapshot unavailable.")
    print(
        f"SANDBOX read OK | US {day or 'closed'} | AAPL last trade {quote.time.isoformat()}"
        f" | open orders {len(orders)}"
    )


def shutdown(engine):
    engine.stop_flag.set()
    engine.stop()
    for attempt in range(3):
        if not engine.db.orders(live=True):
            break
        if attempt:
            sleep(CYCLE_SECONDS)
        engine.cycle()
    if engine.db.orders(live=True):
        raise Unclear("Cancellation unconfirmed. Check Webull sandbox before restarting.")
    print(f"Stopped | open grid orders 0 | grid shares retained {sum(engine.held)}", flush=True)


def run(engine, grid, *, demo=False):
    if engine.db.orders(live=True) or engine.broker.open_orders():
        raise InputError("Unfinished orders. Reconcile in the desktop app and sandbox first.")
    if demo:
        engine.broker.advance([grid.symbol])
    engine.start(grid)
    try:
        position = engine.positions.get(grid.symbol)
        if (position.qty if position else 0) != sum(engine.held):
            raise InputError("Account and grid shares differ. Check the sandbox position.")
        if not engine.running:
            raise InputError(engine.error or "Grid halted at start.")
        while not engine.stop_flag.is_set():
            engine.last_good = None  # set again only if this cycle's account and quote reads succeed
            engine.cycle()
            quote = engine.quotes.get(grid.symbol)
            print(
                f"{engine.clock().isoformat()} {engine.state} {grid.symbol}"
                f" grid_hours={engine.grid_hours} failures={engine.failures}"
                f" last={quote.last if quote else '-'} held={sum(engine.held)}"
                f" open={len(engine.db.orders(live=True))} {engine.error}",
                flush=True,
            )
            if not engine.running or engine.failures >= 5:
                raise InputError(engine.error or "Grid halted. Check the order log.")
            # bad_quote: the snapshot reply arrived but its AAPL row could not be parsed.
            answered = engine.last_good or engine.bad_quote
            if answered and engine.market_open and not engine.stop_flag.is_set():
                # Open orders can still fill while the quote is unusable: stop instead of waiting.
                try:
                    engine._price(grid.symbol)
                except InputError:
                    raise InputError(
                        f"{grid.symbol} quote is missing, invalid or stale during regular hours."
                        " Grid stopped. Cancelling its orders and keeping shares."
                    ) from None
            if demo:
                if engine.broker.tick == 10:
                    break
                engine.broker.advance([grid.symbol])
            else:
                engine.stop_flag.wait(CYCLE_SECONDS)
    finally:
        shutdown(engine)


def amount(value):
    try:
        number = Decimal(value)
    except InvalidOperation:
        raise argparse.ArgumentTypeError("Invalid USD amount.") from None
    if not number.is_finite() or not 0 < number < 10**12 or number.as_tuple().exponent < -2:
        raise argparse.ArgumentTypeError("Enter a positive USD amount with up to two decimals.")
    return number


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("demo", help="Replay ten simulated prices offline.")
    modes.add_parser("check", help="Read the Webull HK sandbox without placing orders.")
    sandbox = modes.add_parser(
        "sandbox", help="Trade a simulated AAPL grid until Ctrl+C.", allow_abbrev=False
    )
    for name in ("lower", "upper", "budget", "floor"):
        sandbox.add_argument("--" + name, required=True, type=amount)
    for name in ("levels", "shares"):
        sandbox.add_argument("--" + name, required=True, type=int)
    args = parser.parse_args(argv)
    stop = Event()
    try:
        if args.mode == "demo":
            print("DEMO | offline")
            grid = Grid("AAPL", Decimal(96), Decimal(104), 6, 3, Decimal(2000), Decimal(93), False)

            def clock():
                return datetime(2026, 12, 21, 15, tzinfo=UTC) + timedelta(
                    seconds=broker.tick * CYCLE_SECONDS
                )

            broker = FakeBroker(clock)
            with closing(Store()) as db:
                run(Engine(broker, db, clock, stop, watchlist=False), grid, demo=True)
            return 0

        from .broker import Broker

        if args.mode == "sandbox":
            grid = Grid(
                "AAPL",
                args.lower,
                args.upper,
                args.levels,
                args.shares,
                args.budget,
                args.floor,
                False,
            )
            grid.validate(grid.budget)
        state = ROOT / "state"
        lock = lock_database(state)
        try:
            broker = Broker(ROOT / ".env", state, stop)
            if args.mode == "check":
                check(broker)
                return 0
            print("SANDBOX | Ctrl+C or floor: cancel grid orders and keep shares.", flush=True)
            with closing(Store(state / "grid.db")) as db:
                engine = Engine(broker, db, lambda: datetime.now(UTC), stop, watchlist=False)
                previous = signal.signal(signal.SIGINT, lambda *_: stop.set())
                try:
                    run(engine, grid)
                finally:
                    signal.signal(signal.SIGINT, previous)
        finally:
            lock.unlock()
    except (InputError, Refused, Unclear) as exc:
        cause = exc.__context__
        if isinstance(cause, (InputError, Refused, Unclear)) and str(cause):
            # Keep the reason for stopping when the cancellation check fails as well.
            print(str(cause), file=sys.stderr)
        print(str(exc) or "Sandbox request failed.", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - SDK errors may include private account data
        print(
            f"Service failed ({type(exc).__name__}). Check the lock and sandbox orders.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
