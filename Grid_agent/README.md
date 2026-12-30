# Grid Agent

A Python desktop application and headless service for Webull sandbox testing, with separate offline experiments. This directory is independent of the News Agent environment.

## Offline quick start

From this directory on Windows with Python 3.13, use a new environment. The demo uses a simulated feed. No credentials are required for demo or tests.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Set-Location app
..\.venv\Scripts\python.exe -B -m gridapp --demo
```

For an offline headless example and checks, run these in `Grid_agent/app`.

```powershell
..\.venv\Scripts\python.exe -B -m gridapp.service demo
..\.venv\Scripts\python.exe -B -m pytest --confcutdir=. -p no:cacheprovider -rs
..\.venv\Scripts\python.exe -B -m ruff check gridapp tests
..\.venv\Scripts\python.exe -B ../dev/claude/08-verify.py
```

The sandbox integration requires a separate local `.env` in `Grid_agent`. Only use sandbox credentials. DeepSeek is optional, transmits data externally and may incur charges when enabled. Inspect [service](app/gridapp/service.py), [broker](app/gridapp/broker.py) and [engine](app/gridapp/engine.py) before using any network mode.

## Research

- [Grid comparison across 30 stocks](dev/claude/06-results/summary.csv)
- [Intraday band and execution study](dev/claude/07-result.md)
- [Trend following](dev/claude/08-result.md) and [interactive report](dev/claude/08-results/explore.html). Open the HTML locally after cloning.

The published results are simulations on a selected universe. Performance depends on transaction costs, price coverage and fill assumptions. There is no guarantee of profitability. The public checkout includes derived results, offline tests and a simulated assessment fixture. Local credentials, broker state, research caches and third-party price feeds are omitted. Tests that require those external snapshots skip when absent.

For the research scripts, supply your own data in `research/history` and `research/universe`. See [history](app/gridapp/history.py), [symbol coverage](app/gridapp/universe.py) and [hourly bar validation](app/gridapp/replay.py) for expected fields, calendar and split conventions.
