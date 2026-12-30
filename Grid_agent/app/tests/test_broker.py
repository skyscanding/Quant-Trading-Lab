import logging
from datetime import UTC, date, datetime
from decimal import Decimal as D
from threading import Event
from unittest.mock import Mock, call

import pytest

from gridapp import broker
from gridapp.grid import Order
from gridapp.models import Refused, Unclear, Position, Report
from gridapp.engine import Engine
from gridapp.store import Store

HOST = "api.sandbox.webull.hk"
ACCOUNT = "ACCOUNT_ID"
BUY = Order("a", "AAPL", "BUY", 1, D("100.00"))
ROW = {
    "symbol": "AAPL",
    "status": "PARTIAL_FILLED",
    "side": "BUY",
    "filled_quantity": "1",
    "filled_price": "99.50",
}


def reply(data):
    r = Mock()
    r.json.return_value = data
    return r


@pytest.fixture
def sdk(monkeypatch, tmp_path):
    api, trade, data = Mock(), Mock(), Mock()
    monkeypatch.setattr(broker, "ApiClient", api)
    monkeypatch.setattr(broker, "TradeClient", Mock(return_value=trade))
    monkeypatch.setattr(broker, "DataClient", Mock(return_value=data))
    trade.account_v2.get_account_list.return_value = reply([{"account_id": ACCOUNT}])
    return api, trade, data.market_data


def connect(path, host=HOST):
    config = path / "test-keys"
    config.write_text(
        f"\ufeffWEBULL_APP_KEY = \"testkey\"\nWEBULL_APP_SECRET= 'testsecret'\nWEBULL_ENDPOINT = {host}\n",
        encoding="utf8",
    )
    return broker.Broker(config, path, Event())


@pytest.fixture
def b(sdk, tmp_path):
    return connect(tmp_path)


@pytest.mark.parametrize(
    "host", ["", HOST + ".x", "https://" + HOST, HOST.upper(), "example.invalid"]
)
def test_s1_only_exact_sandbox_before_sdk(sdk, tmp_path, host):
    with pytest.raises(Refused):
        connect(tmp_path, host)
    sdk[0].assert_not_called()


def test_s1_s13_sandbox_no_retries_or_sdk_log(b, sdk, tmp_path):
    api = sdk[0]
    assert api.call_args.args == ("testkey", "testsecret", "hk")
    assert not api.call_args.kwargs.get("auto_retry")
    api.return_value.add_endpoint.assert_called_once_with("hk", HOST)
    api.return_value.set_token_dir.assert_called_once_with(str(tmp_path))
    api.return_value.set_stream_logger.assert_called_once()
    assert api.return_value.set_stream_logger.call_args.kwargs["log_level"] >= logging.CRITICAL
    api.return_value.set_file_logger.assert_not_called()


def test_settled_usd_only_and_positions(b, sdk):
    a = sdk[1].account_v2
    a.get_account_balance.return_value = reply(
        {
            "account_currency_assets": [
                {"currency": "HKD", "settled_cash": "5"},
                {
                    "currency": "USD",
                    "settled_cash": "100.20",
                    "cash_balance": "90.01",
                    "buying_power": "450",
                },
            ]
        }
    )
    assert b.cash() == D("90.01")
    a.get_account_position.return_value = reply(
        [{"symbol": "AAPL", "quantity": "2.00", "cost_price": "88.12"}]
    )
    assert b.positions() == {"AAPL": Position(2, D("88.12"))}


@pytest.mark.parametrize(
    "row",
    [
        {},
        {"quantity": "2"},
        {"symbol": "AAPL", "quantity": "?"},
        {"symbol": "", "quantity": "1.5"},
    ],
)
def test_s6_unreadable_position_is_error(b, sdk, row):
    sdk[1].account_v2.get_account_position.return_value = reply([row])
    with pytest.raises(Unclear):
        b.positions()


def test_s3_calendar_and_s4_snapshot_last_trade_not_quote_time(b, sdk):
    sdk[1].trade_calendar.get_trade_calendar.return_value = reply(
        [{"trade_day": "2026-12-24", "trade_date_type": "HALF_DAY"}]
    )
    assert b.calendar(date(2026, 12, 24)) == "HALF_DAY"
    assert b.calendar(date(2026, 12, 25)) is None
    sdk[2].get_snapshot.return_value = reply(
        [
            {
                "symbol": "AAPL",
                "price": "337.76",
                "change_ratio": "0.027469",
                "last_trade_time": 1797627600321,
                "bid": "338.00",
                "bid_size": "5",
                "ask": "339.13",
                "ask_size": "59",
                "quote_time": 1797642000176,
            }
        ]
    )
    q = b.quotes(["AAPL", "SPY"])["AAPL"]
    assert q.last == D("337.76") and q.change == D("0.027469")
    assert q.time == datetime(2026, 12, 18, 21, 0, 0, 321000, UTC)
    assert (q.bid, q.bid_size, q.ask, q.ask_size) == (338, 5, D("339.13"), 59)


def test_bars_reverse_datetime_decimal(b, sdk):
    rows = [
        dict(
            time=f"2026-12-18T20:{m}:00.000+0000",
            open="337.97",
            high="339",
            low="335",
            close="337.76",
            volume="52711413",
        )
        for m in (55, 50)
    ]
    sdk[2].get_history_bar.return_value = reply({"result": [{"symbol": "AAPL", "result": rows}]})
    bars = b.bars("AAPL", "M5")
    assert bars[0].time == datetime(2026, 12, 18, 20, 50, tzinfo=UTC)
    assert bars[0].close == D("337.76") and bars[0].volume == 52711413
    sdk[2].get_history_bar.assert_called_with("AAPL", "US_STOCK", "M5", count="200")


def test_order_life_3_second_page_and_empty_detail(b, sdk):
    api = sdk[1].order_v3
    api.list_order_open.side_effect = [
        reply({"data": [{"client_order_id": "a", "orders": [ROW]}], "pagination_key": "page2"}),
        reply({"data": [{"orders": [dict(ROW, client_order_id="b")]}]}),
    ]
    assert b.open_orders() == dict.fromkeys(["a", "b"], Report("PARTIAL_FILLED", 1, D("99.50")))
    assert api.list_order_open.call_args_list == [
        call(ACCOUNT, pagination_key=None),
        call(ACCOUNT, pagination_key="page2"),
    ]
    api.get_order_detail.side_effect = [reply({"orders": []}), reply({"orders": [ROW]}), reply({})]
    assert b.detail("a") is None
    assert b.detail("b").filled == 1
    with pytest.raises(Unclear):
        b.detail("c")


def test_r13_preview_and_day_core_payload_market_no_limit_cancel(b, sdk):
    api = sdk[1].order_v3
    api.preview_order.return_value = reply(
        {"estimated_cost": "100", "estimated_transaction_fee": "0.12", "estimated_fee": "9.99"}
    )
    assert "0.12" in b.preview(BUY)
    api.place_order.return_value = reply({"order_id": "12"})
    b.place(BUY)
    assert (
        api.place_order.call_args
        == api.preview_order.call_args
        == call(
            ACCOUNT,
            [
                {
                    "combo_type": "NORMAL",
                    "client_order_id": "a",
                    "symbol": "AAPL",
                    "instrument_type": "EQUITY",
                    "market": "US",
                    "side": "BUY",
                    "order_type": "LIMIT",
                    "limit_price": "100.00",
                    "quantity": "1",
                    "entrust_type": "QTY",
                    "time_in_force": "DAY",
                    "support_trading_session": "CORE",
                }
            ],
        )
    )
    b.place(Order("b", "AAPL", "SELL", 2, None))
    payload = api.place_order.call_args.args[1][0]
    assert "limit_price" not in payload and payload["order_type"] == "MARKET"
    api.cancel_order.return_value = reply({})
    b.cancel("b")
    api.cancel_order.assert_called_once_with(ACCOUNT, "b")


@pytest.mark.parametrize(
    "status,kind",
    [
        (400, Refused),
        (417, Refused),
        (408, Unclear),
        (429, Unclear),
        (500, Unclear),
        (503, Unclear),
    ],
)
def test_order_life_2_send_once_classify_http_s13_no_account_leak(b, sdk, status, kind, capsys):
    send = sdk[1].order_v3.place_order
    send.side_effect = broker.ServerException(
        "OPENAPI_NO_TRADING_DAY", "contains " + ACCOUNT, status
    )
    with pytest.raises(kind) as exc:
        b.place(BUY)
    assert ACCOUNT not in str(exc.value) + str(capsys.readouterr())
    if status == 417:
        assert "trading day" in str(exc.value)
    send.assert_called_once()


@pytest.mark.parametrize(
    "failure", [TimeoutError(), broker.ClientException("network"), ValueError()]
)
def test_order_life_2_lost_connection_unreadable(b, sdk, failure):
    sdk[1].order_v3.place_order.return_value.json.side_effect = failure
    with pytest.raises(Unclear):
        b.place(BUY)


def test_s13_error_with_account_id_never_reaches_store(b, sdk):
    now = datetime(2026, 12, 18, 20, 0, tzinfo=UTC)
    db = Store()
    e = Engine(b, db, lambda: now, Event())
    a = sdk[1].account_v2
    a.get_account_balance.return_value = reply(
        {
            "account_currency_assets": [
                {"currency": "USD", "settled_cash": "1000", "cash_balance": "1100"}
            ]
        }
    )
    a.get_account_position.return_value = reply([])
    sdk[2].get_snapshot.return_value = reply(
        [{"symbol": "AAPL", "price": "110", "last_trade_time": int(now.timestamp()) * 1000}]
    )
    sdk[1].trade_calendar.get_trade_calendar.return_value = reply(
        [{"trade_day": "2026-12-18", "trade_date_type": "FULL_DAY"}]
    )
    sdk[1].order_v3.preview_order.return_value = reply({"estimated_cost": "100"})
    sdk[1].order_v3.place_order.side_effect = broker.ServerException(
        "bad", "key testsecret " + ACCOUNT, 417
    )
    args = ("AAPL", "BUY", 1, D(100))
    e.preview(*args)
    e.manual(*args)
    assert db.orders()[0].status == "FAILED"
    for secret in (ACCOUNT, "testsecret"):
        assert secret not in str(db.logs()) + str(db.orders()) + e.error
    db.close()


def test_unidentified_order_is_not_an_empty_account(b, sdk):
    sdk[1].order_v3.list_order_open.return_value = reply({"data": [{"orders": [ROW]}]})
    with pytest.raises(Unclear):
        b.open_orders()


def test_preview_rate(b, sdk, monkeypatch):
    monkeypatch.setattr(broker, "monotonic", lambda: 0)
    wait = Mock()
    monkeypatch.setattr(broker, "sleep", wait)
    sdk[1].order_v3.preview_order.return_value = reply({"estimated_cost": "100"})
    for _ in range(41):
        b.preview(BUY)
    wait.assert_called_once_with(10)


def test_rates_and_s7_stop_while_waiting(b, sdk, monkeypatch):
    now = [0]
    monkeypatch.setattr(broker, "monotonic", lambda: now[0])

    def sleep(delay):
        now[0] += delay
        b.stop_flag.set()

    monkeypatch.setattr(broker, "sleep", sleep)
    api = sdk[1].order_v3
    api.cancel_order.return_value = reply({})
    for _ in range(15):
        b.cancel("a")
    with pytest.raises(Refused):
        b.place(BUY)
    assert now[0] >= 1
    api.place_order.assert_not_called()
    api.get_order_detail.return_value = reply({"orders": []})
    for _ in range(21):
        b.detail("a")
    assert now[0] >= 2


@pytest.mark.parametrize(
    "data", [{}, {"order_id": "o", "client_order_id": "wrong"}, {"order_id": None}]
)
def test_order_life_2_mismatched_or_missing_acknowledgement_is_unclear(b, sdk, data):
    sdk[1].order_v3.place_order.return_value = reply(data)
    with pytest.raises(Unclear):
        b.place(BUY)


@pytest.mark.parametrize(
    "row",
    [
        dict(ROW, filled_quantity="-1"),
        dict(ROW, status=""),
        dict(ROW, side=""),
        dict(ROW, symbol=""),
        dict(ROW, client_order_id="wrong"),
    ],
)
def test_order_life_3_incomplete_or_wrong_detail_not_taken_as_fact(b, sdk, row):
    sdk[1].order_v3.get_order_detail.return_value = reply({"orders": [row]})
    with pytest.raises(Unclear):
        b.detail("a")


def test_order_life_3_circular_pagination_fails_closed(b, sdk):
    api = sdk[1].order_v3
    api.list_order_open.return_value = reply({"data": [], "pagination_key": "same"})
    with pytest.raises(Unclear):
        b.open_orders()
    assert api.list_order_open.call_count == 2


@pytest.mark.parametrize("rows", [{}, [{"symbol": "AAPL", "quantity": "1"}] * 2])
def test_s6_unusable_positions_are_not_empty(b, sdk, rows):
    sdk[1].account_v2.get_account_position.return_value = reply(rows)
    with pytest.raises(Unclear):
        b.positions()


@pytest.mark.parametrize(
    "assets",
    [
        [{"currency": "USD", "buying_power": "1000000"}],
        [{"currency": "USD", "settled_cash": "NaN"}],
        [],
    ],
)
def test_s6_unavailable_cash_never_falls_back_to_credit(b, sdk, assets):
    sdk[1].account_v2.get_account_balance.return_value = reply({"account_currency_assets": assets})
    with pytest.raises(Unclear):
        b.cash()


def test_s3_malformed_calendar_and_preview_fail_closed(b, sdk):
    sdk[1].trade_calendar.get_trade_calendar.return_value = reply({})
    sdk[1].order_v3.preview_order.return_value = reply({})
    with pytest.raises(Unclear):
        b.calendar(date(2026, 12, 24))
    with pytest.raises(Unclear):
        b.preview(BUY)


def test_s1_no_credentials_no_connection_or_ambiguous_account(sdk, tmp_path):
    path = tmp_path / "settings"
    path.write_text(f"WEBULL_ENDPOINT={HOST}", encoding="utf8")
    with pytest.raises(Refused):
        broker.Broker(path, tmp_path, Event())
    sdk[0].assert_not_called()
    sdk[1].account_v2.get_account_list.return_value = reply(
        [{"account_id": "one"}, {"account_id": "two"}]
    )
    with pytest.raises(Refused):
        connect(tmp_path)


def test_s13_runtime_error_from_sdk_never_passes_through(b, sdk):
    sdk[1].order_v3.place_order.side_effect = RuntimeError(ACCOUNT)
    with pytest.raises(Unclear) as exc:
        b.place(BUY)
    assert ACCOUNT not in str(exc.value)


def test_s4_snapshot_without_trade_time_never_uses_quote_time(b, sdk):
    sdk[2].get_snapshot.return_value = reply(
        [{"symbol": "AAPL", "price": "101", "quote_time": 1797642000176}]
    )
    assert b.quotes(["AAPL"])["AAPL"].time is None


def test_bars_wrong_symbol_and_missing_timezone(b, sdk):
    row = dict(time="2026-12-21T15:00:00", open="10", high="11", low="9", close="10", volume="100")
    sdk[2].get_history_bar.return_value = reply({"result": [{"symbol": "AAPL", "result": [row]}]})
    assert b.bars("KO", "D") == []
    with pytest.raises(Unclear):
        b.bars("AAPL", "D")


def test_r11_s15_hk_and_fractional_positions(b, sdk):
    api = sdk[1].account_v2
    api.get_account_position.return_value = reply(
        [{"symbol": "0700.HK", "quantity": "3"}, {"symbol": "AAPL", "quantity": "3.99"}]
    )
    assert b.positions() == {"AAPL": Position(3)}


@pytest.mark.parametrize("amount,expected", [("12", D(12)), ("40", D(20))])
def test_r11_s6_lower_cash(b, sdk, amount, expected):
    sdk[1].account_v2.get_account_balance.return_value = reply(
        {
            "account_currency_assets": [
                {"currency": "USD", "settled_cash": "20", "cash_balance": amount}
            ]
        }
    )
    assert b.cash() == expected


def test_r14_s3_unknown_type_is_unreadable(b, sdk):
    sdk[1].trade_calendar.get_trade_calendar.return_value = reply(
        [{"trade_day": "2026-12-24", "trade_date_type": "NEW"}]
    )
    with pytest.raises(Unclear):
        b.calendar(date(2026, 12, 24))


def test_s6_fractional_order_fill_is_not_a_whole_share(b, sdk):
    sdk[1].order_v3.get_order_detail.return_value = reply(
        {"orders": [dict(ROW, filled_quantity="0.2")]}
    )
    with pytest.raises(Unclear):
        b.detail("a")

@pytest.fixture
def quote_engine(b):
    from gridapp.fake import FakeBroker
    from gridapp.grid import Grid
    now=datetime(2026,12,21,15,tzinfo=UTC)
    def clock():
        return now
    fake=FakeBroker(clock)
    fake.set_price("KO",D(12))
    db=Store()
    engine=Engine(fake,db,clock,Event())
    engine.start(Grid("KO",D(10),D("12.10"),2,3,D(63),D(9),True))
    engine.cycle()
    fake.quotes=b.quotes
    yield engine
    db.close()


def snapshot(symbol,price):
    return dict(symbol=symbol,price=price,last_trade_time=int(datetime(2026,12,21,15,tzinfo=UTC).timestamp())*1000)


def test_bad_statistics_never_hide_a_floor_price(quote_engine, sdk):
    row = dict(snapshot("KO", "8"), open="", high="oops", low=None, volume="NaN",
               turnover="Infinity", market_value={}, pe_ratio="1e999999999",
               pre_close="10.50", **{"yield": "0.003198"})
    sdk[2].get_snapshot.return_value = reply([row])
    e = quote_engine
    e.cycle()
    q = e.quotes["KO"]
    assert q.last == 8 and not e.running and "floor" in e.error and not e.failures
    assert q.stats["pre_close"] == D("10.50") and q.stats["yield"] == D("0.003198")
    for key in ("open", "high", "low", "volume", "turnover", "market_value", "pe_ratio",
                "fifty_two_wk_low"):
        assert q.stats.get(key) is None


def test_n7_fallback_stops_at_floor_before_later_quote_fails(quote_engine,sdk):
    e=quote_engine
    e.broker.set_price("KO",D(10))
    feed=sdk[2].get_snapshot
    feed.return_value=reply([snapshot("KO","10")])
    e.cycle()
    assert len(e.broker.open_orders())==2
    e.db.add("BAD")
    e.db.add("LATE")
    seen=[]
    def fetch(symbols,market):
        if "BAD" in symbols:
            raise broker.ServerException("INVALID_SYMBOL","private",417)
        seen.append((symbols,e.running))
        if symbols=="LATE":
            raise TimeoutError
        return reply([snapshot(symbols,"8")])
    feed.side_effect=fetch
    e.cycle()
    assert not e.running and not e.broker.open_orders()
    assert seen[0][0]=="KO" and not seen[1][1]
    assert e.quotes["KO"].last==8 and "floor" in e.error
    feed.side_effect=None
    feed.return_value=reply([snapshot("KO","11")])
    e.cycle()
    assert not e.running


def test_n8_service_refusal_is_a_failed_update(quote_engine,sdk):
    e=quote_engine
    feed=sdk[2].get_snapshot
    feed.side_effect=broker.ServerException("ACCESS_DENIED","PRIVATE",403)
    for _ in range(6):
        e.cycle()
    assert e.failures==6 and not e.running and not e.broker.open_orders()
    assert feed.call_count==6 and "5 updates" in e.error
    assert "PRIVATE" not in str(e.db.logs())


@pytest.mark.parametrize("bad",["KO","SPY"])
def test_n8_malformed_row_isolated_unless_grid_symbol(quote_engine,sdk,bad):
    e=quote_engine
    feed=sdk[2].get_snapshot
    rows=[snapshot("KO","11"),snapshot("SPY","100"),snapshot("MSFT","99")]
    next(row for row in rows if row["symbol"]==bad)["bid_size"]="bad"
    feed.return_value=reply(rows)
    e.cycle()
    assert e.failures==int(bad=="KO")
    assert bad not in e.quotes and e.quotes["MSFT"].last==99
    assert bad in e.error
    if bad!="KO":
        assert e.quotes["KO"].last==11


def test_n8_only_invalid_symbol_allows_fallback(quote_engine,sdk):
    e=quote_engine
    e.db.add("BAD")
    def fetch(symbols,market):
        if "BAD" in symbols:
            raise broker.ServerException("INVALID_SYMBOL","PRIVATE",417)
        return reply([snapshot(symbols,"11")])
    sdk[2].get_snapshot.side_effect=fetch
    e.cycle()
    assert e.failures==0 and "BAD" in e.error and e.quotes["KO"].last==11
    assert "PRIVATE" not in str(e.db.logs())


def test_n8_missing_price_is_a_malformed_row(quote_engine,sdk):
    e=quote_engine
    sdk[2].get_snapshot.return_value=reply([{"symbol":"KO"},snapshot("MSFT","99")])
    e.cycle()
    assert e.failures==1 and "KO" not in e.quotes and "KO" in e.error
    assert e.quotes["MSFT"].last==99
