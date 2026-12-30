import logging
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta
from decimal import Decimal, ROUND_FLOOR
from functools import wraps
from time import monotonic, sleep

from webull.core.client import ApiClient
from webull.core.exception.exceptions import ClientException, ServerException
from webull.data.data_client import DataClient
from webull.trade.trade_client import TradeClient

from .settings import settings as read_settings
from .grid import check_symbol
from .models import Bar, InvalidSymbol, Position, Quote, Report, Refused, Unclear

SANDBOX = "api.sandbox.webull.hk"


def checked(method):
    @wraps(method)
    def read(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except ServerException as exc:
            status = exc.get_http_status()
            if isinstance(status, int) and 400 <= status < 500 and status not in (408, 429):
                reason = f"Sandbox refused the request (HTTP {status})."
                if exc.get_error_code() == "INVALID_SYMBOL":
                    raise InvalidSymbol("Unknown symbol.") from None
                if exc.get_error_code() == "OPENAPI_NO_TRADING_DAY":
                    reason = "Today is not a trading day."
                raise Refused(reason) from None
            raise Unclear("Sandbox did not confirm the request.") from None
        except (
            ClientException,
            OSError,
            RuntimeError,
            ValueError,
            LookupError,
            TypeError,
            AttributeError,
            ArithmeticError,
        ):
            raise Unclear("Could not read the sandbox response.") from None

    return read


def number(x):
    if x is None or x == "":
        return None
    value = Decimal(str(x))
    if not value.is_finite():
        raise ValueError
    return value


def whole(x):
    value = number(x)
    if value is None or value != int(value):
        raise ValueError
    return int(value)


def statistic(value):
    # A bad display field must never discard a price used for the floor.
    if isinstance(value, str):
        try:
            result = number(value)
            if result is not None and result.adjusted() < 24:
                return result
        except (ValueError, ArithmeticError):
            pass
    return None


def quote(row):
    timestamp = row.get("last_trade_time")
    when = (
        datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=whole(timestamp))
        if timestamp
        else None
    )
    price = number(row.get("price"))
    if price is None:
        raise ValueError
    return Quote(
        price,
        when,
        number(row.get("change_ratio")),
        number(row.get("bid")),
        whole(row["bid_size"]) if row.get("bid_size") else None,
        number(row.get("ask")),
        whole(row["ask_size"]) if row.get("ask_size") else None,
        {key: statistic(row.get(key)) for key in (
            "open", "high", "low", "pre_close", "volume", "turnover", "fifty_two_wk_high",
            "fifty_two_wk_low", "market_value", "pe_ratio", "yield",
        )},
    )


def report(row):
    status = row["status"]
    filled = row.get("filled_quantity")
    if not row["symbol"] or not row["side"] or not isinstance(status, str) or not status:
        raise ValueError
    if filled is not None:
        filled = whole(filled)
        if filled < 0:
            raise ValueError
    return Report(status, filled, number(row.get("filled_price")))


def payload(o):
    data = dict(
        combo_type="NORMAL",
        client_order_id=o.id,
        symbol=o.symbol,
        instrument_type="EQUITY",
        market="US",
        side=o.side,
        order_type="MARKET" if o.price is None else "LIMIT",
        quantity=str(o.qty),
        entrust_type="QTY",
        time_in_force="DAY",
        support_trading_session="CORE",
    )
    if o.price is not None:
        data["limit_price"] = f"{o.price:.2f}"
    return [data]


class Broker:
    @checked
    def __init__(self, config, state, stop_flag):
        try:
            settings = read_settings(config, "WEBULL_")
        except (OSError, UnicodeError):
            raise Refused("Could not read the sandbox settings file.") from None
        if settings.get("WEBULL_ENDPOINT") != SANDBOX:
            raise Refused("Set WEBULL_ENDPOINT to api.sandbox.webull.hk.")
        key, secret = settings.get("WEBULL_APP_KEY"), settings.get("WEBULL_APP_SECRET")
        if not key or not secret:
            raise Refused("Sandbox credentials are missing.")
        self.stop_flag = stop_flag
        self.calls = defaultdict(deque)
        api = ApiClient(key, secret, "hk", connect_timeout=3, timeout=5, auto_retry=False)
        api.add_endpoint("hk", SANDBOX)
        api.set_token_dir(str(state))
        # Setting a stream suppresses the SDK's automatic response and file logging.
        api.set_stream_logger(log_level=logging.CRITICAL + 1)
        logging.getLogger("webull.core").propagate = False
        trade = TradeClient(api)
        data = DataClient(api)
        self.data = data.market_data
        self.fundamentals = data.fundamentals
        self.account = trade.account_v2
        self.orders = trade.order_v3
        self.days = trade.trade_calendar
        accounts = self.account.get_account_list().json()
        if len(accounts) != 1 or not accounts[0]["account_id"]:
            raise Refused("A single sandbox account is required.")
        self.account_id = accounts[0]["account_id"]

    def _limit(self, group, maximum, period=1):
        times = self.calls[group]
        if len(times) >= maximum:
            delay = times.popleft() + period - monotonic()
            if delay > 0:
                sleep(delay)
        times.append(monotonic())

    @checked
    def cash(self):
        self._limit("balance", 60, 60)
        response = self.account.get_account_balance(self.account_id).json()
        for asset in response["account_currency_assets"]:
            if asset["currency"] == "USD":
                settled = number(asset["settled_cash"])
                balance = number(asset["cash_balance"])
                if settled is not None and balance is not None:
                    return min(settled, balance)
        raise Unclear("Settled USD cash unavailable.")

    @checked
    def positions(self):
        self._limit("positions", 60, 60)
        rows = self.account.get_account_position(self.account_id).json()
        if not isinstance(rows, list):
            raise ValueError
        result = {}
        for row in rows:
            symbol = row["symbol"]
            if not isinstance(symbol, str) or not symbol.strip():
                raise ValueError
            try:
                check_symbol(symbol)
            except ValueError:
                continue
            if symbol in result:
                raise ValueError
            result[symbol] = Position(
                int(number(row["quantity"]).to_integral_value(rounding=ROUND_FLOOR)),
                number(row.get("cost_price")),
                number(row.get("last_price")),
                number(row.get("unrealized_profit_loss")),
            )
        return result

    @checked
    def calendar(self, day):
        date = day.isoformat()
        rows = self.days.get_trade_calendar("US", date, date).json()
        if not isinstance(rows, list):
            raise ValueError
        for row in rows:
            if row["trade_day"] == date:
                kind = row["trade_date_type"]
                if kind not in ("FULL_DAY", "HALF_DAY"):
                    raise ValueError
                return kind
        return None

    @checked
    def quotes(self, symbols):
        rows = self.data.get_snapshot(",".join(symbols), "US_STOCK").json()
        if not isinstance(rows, list):
            raise ValueError
        result = {}
        for row in rows:
            symbol = row.get("symbol") if isinstance(row, dict) else None
            if symbol not in symbols:
                result[None] = None
                continue
            try:
                result[symbol] = quote(row)
            except (ValueError, TypeError, ArithmeticError):
                result[symbol] = None
        return result

    @checked
    def bars(self, symbol, interval):
        rows = self.data.get_history_bar(symbol, "US_STOCK", interval, count="200").json()["result"]
        bars = []
        for group in rows:
            if group["symbol"] != symbol:
                continue
            for row in reversed(group["result"]):
                when = datetime.fromisoformat(row["time"])
                prices = [number(row[k]) for k in ("open", "high", "low", "close")]
                if not when.tzinfo or None in prices:
                    raise ValueError
                bars.append(Bar(when.astimezone(UTC), *prices, whole(row["volume"])))
        return bars

    @checked
    def capital_flow(self, symbol: str) -> list[dict]:
        return self.fundamentals.get_capital_flow(symbol).json()

    @checked
    def earnings(self, symbol: str) -> list[dict]:
        return self.fundamentals.get_earnings_calendar(symbol).json()

    _no_depth = False

    @checked
    def depth(self, symbol: str) -> dict | None:
        if self._no_depth:
            return None
        try:
            row = self.data.get_quotes(symbol, "US_STOCK", depth="10").json()
        except ServerException as exc:
            if (exc.get_http_status() == 417 and exc.get_error_code() == "ILLEGAL_PARAMETER"
                    and "depth not more than 1" in exc.get_error_msg()):
                self._no_depth = True
                return None
            raise
        if row["symbol"] != symbol:
            raise ValueError
        return {
            side: [{"price": float(number(x["price"])), "size": whole(x["size"])}
                   for x in row[side][:10]]
            for side in ("asks", "bids")
        }

    @checked
    def open_orders(self):
        result = {}
        seen = set()
        page = None
        while True:
            self._limit("read", 20)
            response = self.orders.list_order_open(self.account_id, pagination_key=page).json()
            for group in response["data"]:
                for row in group["orders"]:
                    key = row.get("client_order_id") or group.get("client_order_id")
                    if not key:
                        raise Unclear("Cannot identify an open order.")
                    result[key] = report(row)
            page = response.get("pagination_key")
            if not page:
                return result
            if page in seen:
                raise ValueError
            seen.add(page)

    @checked
    def detail(self, key):
        self._limit("read", 20)
        group = self.orders.get_order_detail(self.account_id, key).json()
        rows = group["orders"]
        if rows == []:
            return None
        if (
            len(rows) != 1
            or (rows[0].get("client_order_id") or group.get("client_order_id") or key) != key
        ):
            raise ValueError
        return report(rows[0])

    @checked
    def preview(self, o):
        self._limit("preview", 40, 10)
        result = self.orders.preview_order(self.account_id, payload(o)).json()
        if not isinstance(result, dict) or not result:
            raise ValueError
        cost = number(result.get("estimated_cost"))
        fee = number(result.get("estimated_transaction_fee"))
        fees = f"Fee ${fee:,.2f}" if fee is not None else "Fee unavailable"
        return f"Value ${cost if cost is not None else o.qty * o.price:,.2f}   {fees}"

    @checked
    def place(self, o):
        self._limit("write", 15)
        if self.stop_flag.is_set():
            raise Refused("Stopped before sending.")
        result = self.orders.place_order(self.account_id, payload(o)).json()
        if (
            not isinstance(result, dict)
            or result.get("client_order_id", o.id) != o.id
            or not (result.get("order_id") or result.get("client_order_id"))
        ):
            raise Unclear("Order was not confirmed.")

    @checked
    def cancel(self, key):
        self._limit("write", 15)
        self.orders.cancel_order(self.account_id, key).json()
