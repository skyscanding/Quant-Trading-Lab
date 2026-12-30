import json
import sqlite3
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from .grid import Grid, Order, check_symbol

NY = ZoneInfo("America/New_York")


class Store:
    def __init__(self, path=":memory:"):
        self.db = sqlite3.connect(path, isolation_level=None)
        if not self.db.execute("PRAGMA user_version").fetchone()[0]:
            self.db.executescript("""
                BEGIN;
                CREATE TABLE watch(symbol TEXT PRIMARY KEY);
                INSERT INTO watch VALUES ('AAPL'),('SPY'),('QQQ'),('MSFT'),('TSLA'),('KO');
                CREATE TABLE grids(symbol TEXT, lower TEXT, upper TEXT, n INTEGER,
                    shares INTEGER, budget TEXT, floor TEXT, sell_floor INTEGER);
                CREATE TABLE orders(id TEXT PRIMARY KEY, symbol TEXT, side TEXT, qty INTEGER,
                    price TEXT, grid_id INTEGER, level INTEGER, status TEXT, filled INTEGER,
                    average TEXT, created TEXT, reason TEXT, day TEXT);
                CREATE TABLE cancellations(id TEXT PRIMARY KEY);
                CREATE TABLE log(time TEXT, message TEXT);
                PRAGMA user_version=1;
                COMMIT;
            """)

        self.db.execute("""CREATE TABLE IF NOT EXISTS fills(
            time TEXT, symbol TEXT, sold INTEGER, cost TEXT)""")

        self.db.execute("""CREATE TABLE IF NOT EXISTS decisions(
            time TEXT, symbol TEXT, action TEXT, facts TEXT, answer TEXT, outcome TEXT)""")

    def question(self, now: datetime, symbol: str, facts: dict) -> int:
        return self.db.execute(
            "INSERT INTO decisions VALUES (?,?, '',?, '', 'Waiting for DeepSeek.')",
            (now.isoformat(), symbol, json.dumps(facts, allow_nan=False, separators=(",", ":"))),
        ).lastrowid

    def answer(self, row: int, symbol: str, action: str, answer: str, outcome: str) -> None:
        self.db.execute(
            "UPDATE decisions SET symbol=?,action=?,answer=?,outcome=? WHERE rowid=?",
            (symbol, action, answer, outcome, row),
        )

    def decisions(self) -> list[tuple]:
        return self.db.execute(
            "SELECT time,action,symbol,outcome,answer FROM decisions ORDER BY rowid DESC LIMIT 300"
        ).fetchall()

    def record(self, order, now, message, delta=0):
        with self.db:
            self.db.execute("BEGIN")
            self.save(order)
            if delta:
                sold = delta if order.side == "SELL" else 0
                cost = 0 if sold else delta * order.price
                self.db.execute(
                    "DELETE FROM fills WHERE time<=?", ((now - timedelta(seconds=60)).isoformat(),)
                )
                self.db.execute(
                    "INSERT INTO fills VALUES (?,?,?,?)",
                    (now.isoformat(), order.symbol, sold, str(cost)),
                )
            self.log(now, message)

    def recent(self, now, symbol):
        since = (now - timedelta(seconds=60)).isoformat()
        sold, cost = 0, Decimal(0)
        for s, qty, amount in self.db.execute(
            "SELECT symbol,sold,cost FROM fills WHERE time>?", (since,)
        ):
            if s == symbol:
                sold += qty
            cost += Decimal(amount)
        return sold, cost

    def close(self):
        self.db.close()

    @property
    def watch(self):
        return [s for (s,) in self.db.execute("SELECT symbol FROM watch ORDER BY rowid")]

    def add(self, symbol):
        check_symbol(symbol)
        self.db.execute("INSERT OR IGNORE INTO watch VALUES (?)", (symbol,))

    def remove(self, symbol):
        self.db.execute("DELETE FROM watch WHERE symbol=?", (symbol,))

    def save_grid(self, g):
        return self.db.execute(
            "INSERT INTO grids VALUES (?,?,?,?,?,?,?,?)",
            (
                g.symbol,
                str(g.lower),
                str(g.upper),
                g.n,
                g.shares,
                str(g.budget),
                str(g.floor),
                g.sell_floor,
            ),
        ).lastrowid

    def grid(self):
        row = self.db.execute("SELECT rowid,* FROM grids ORDER BY rowid DESC LIMIT 1").fetchone()
        if not row:
            return None, None
        i, s, lo, hi, n, q, b, f, exit_on_floor = row
        return i, Grid(
            s, Decimal(lo), Decimal(hi), n, q, Decimal(b), Decimal(f), bool(exit_on_floor)
        )

    def save(self, o):
        self.db.execute(
            """
            INSERT INTO orders VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET status=excluded.status,filled=excluded.filled,
                average=excluded.average,reason=excluded.reason""",
            (
                o.id,
                o.symbol,
                o.side,
                o.qty,
                str(o.price) if o.price is not None else None,
                o.grid_id,
                o.level,
                o.status,
                o.filled,
                str(o.average) if o.average is not None else None,
                o.created.isoformat(),
                o.reason,
                o.created.astimezone(NY).date().isoformat(),
            ),
        )

    def grid_fills(self, since: datetime) -> list[Order]:
        return self._orders(
            "SELECT * FROM orders WHERE grid_id IS NOT NULL AND filled>0 AND created>=? ORDER BY rowid",
            (since.isoformat(),),
        )

    def orders(self, live=False, history=False):
        sql = "SELECT * FROM orders ORDER BY rowid"
        if history:
            sql = "SELECT * FROM orders ORDER BY rowid DESC LIMIT 300"
        if live:
            sql = "SELECT * FROM orders WHERE status NOT IN ('FILLED','CANCELED','FAILED') ORDER BY rowid"
        return self._orders(sql)

    def _orders(self, sql: str, params: tuple = ()) -> list[Order]:
        return [
            Order(
                i,
                s,
                side,
                q,
                Decimal(p) if p else None,
                g,
                k,
                status,
                filled,
                Decimal(avg) if avg else None,
                datetime.fromisoformat(t),
                reason,
            )
            for i, s, side, q, p, g, k, status, filled, avg, t, reason, _ in self.db.execute(sql, params)
        ]

    def held(self, gid, n):
        held = [0] * n
        for level, side, filled in self.db.execute(
            # Unfilled orders change nothing; skipping them keeps long replays fast.
            "SELECT level,side,filled FROM orders WHERE grid_id=? AND filled>0 ORDER BY rowid",
            (gid,),
        ):
            if level is not None:
                held[level] += filled if side == "BUY" else -filled
            else:
                # Allocate a single market exit to the lowest levels first.
                for k, qty in enumerate(held):
                    sold = min(filled, qty)
                    held[k] -= sold
                    filled -= sold
                if filled:
                    raise ValueError("Grid sales exceed recorded purchases.")
        return held

    def count(self, now):
        day = now.astimezone(NY).date().isoformat()
        return self.db.execute("SELECT count(*) FROM orders WHERE day=?", (day,)).fetchone()[0]

    def pending(self):
        return {
            key
            for (key,) in self.db.execute(
                "SELECT id FROM cancellations JOIN orders USING(id) WHERE status NOT IN ('FILLED','CANCELED','FAILED')"
            )
        }

    def request_cancel(self, keys, now):
        with self.db:
            self.db.execute("BEGIN")
            for key in keys:
                if self.db.execute(
                    "INSERT OR IGNORE INTO cancellations VALUES (?)", (key,)
                ).rowcount:
                    self.log(now, f"Cancel requested for {key}.")

    def log(self, now, message):
        self.db.execute("INSERT INTO log VALUES (?,?)", (now.isoformat(), message))

    def logs(self):
        return [
            (datetime.fromisoformat(t), msg)
            for t, msg in self.db.execute("SELECT * FROM log ORDER BY rowid DESC LIMIT 300")
        ]
