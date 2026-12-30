# Quant Trading Lab

A Python desktop application and headless service for Webull sandbox testing, with separate offline experiments. This branch contains the quantitative trading project. The separate [news branch](https://github.com/skyscanding/Quant-Trading-Lab/tree/news) preserves the original news application.

## Offline quick start

From this directory on Windows with Python 3.13, use a new environment. The demo uses a simulated feed. No credentials are required for demo or tests.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Set-Location app
..\.venv\Scripts\python.exe -B -m gridapp --demo
```

For an offline headless example and checks, run these in `app`.

```powershell
..\.venv\Scripts\python.exe -B -m gridapp.service demo
..\.venv\Scripts\python.exe -B -m pytest --confcutdir=. -p no:cacheprovider -rs
..\.venv\Scripts\python.exe -B -m ruff check gridapp tests
..\.venv\Scripts\python.exe -B ../dev/claude/08-verify.py
..\.venv\Scripts\python.exe -B -m pytest tests/test_selection.py
```

The sandbox integration requires a separate local `.env` in the repository root. Only use sandbox credentials. DeepSeek is optional, transmits data externally and may incur charges when enabled. Inspect [service](app/gridapp/service.py), [broker](app/gridapp/broker.py) and [engine](app/gridapp/engine.py) before using any network mode.

## Stock selection

The [expanded stock study](dev/claude/11-result.md) tests DTR on historical S&P 500 membership, including former constituents. The original 30-stock performance deteriorated sharply when the universe expanded. See the [weak-market comparison](dev/claude/11-results/regimes.csv) or open the [interactive snapshot](dev/claude/11-results/explore.html) locally. Run `python dev/claude/11-verify.py` from the repository root to check the published tables offline.

The [entry filter study](dev/claude/10-result.md) tests SPY trend and historical index membership against the ATR-sized portfolio. It includes stress periods, cash restarts, 2022 attribution and links to the public repositories reviewed.

The underlying strategy combines 20-day breakouts, DTR expansion, 63-session excess returns and ATR sizing under one cash limit. See the [DTR study](dev/claude/09-result.md), [screen](dev/claude/09-results/explore.html), [selection code](app/gridapp/selection.py) and [tests](app/tests/test_selection.py). Open the HTML locally to inspect historical signals. The public view omits raw price columns.

To replay the selection study with your own data, supply `research/history/daily.csv` and `research/universe/<SYMBOL>_daily.csv`. From `app`, run `python -m gridapp.selection` with the project environment active. This rebuilds local ledgers for the independent verification script. The original daily data and order-level ledgers are excluded from this public snapshot.

## Research

- [Grid comparison across 30 stocks](dev/claude/06-results/summary.csv)
- [Intraday band and execution study](dev/claude/07-result.md)
- [Trend following](dev/claude/08-result.md) and [interactive report](dev/claude/08-results/explore.html). Open the HTML locally after cloning.

The published results are simulations on a selected universe. Performance depends on transaction costs, price coverage and fill assumptions. There is no guarantee of profitability. The public checkout includes derived results, offline tests and a simulated assessment fixture. Local credentials, broker state, research caches and third-party price feeds are omitted. Tests that require those external snapshots skip when absent.

For the research scripts, supply your own data in `research/history` and `research/universe`. See [history](app/gridapp/history.py), [symbol coverage](app/gridapp/universe.py) and [hourly bar validation](app/gridapp/replay.py) for expected fields, calendar and split conventions.

## License

The original software on this branch is available under the [MIT License](LICENSE). Third-party packages and external datasets retain their own terms.
