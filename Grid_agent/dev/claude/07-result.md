# Task 07 · What survives an execution check?

**Keep the trading defaults unchanged.** The hourly downside filter reduced average loss in falling markets but held less stock. The effect almost vanished in the later sample. The OIH long-only result depended on two days. The depth check covers one historical Nasdaq book.

[Matched results](07-results/comparison.csv) · [New accounts](07-results/band.csv) · [Minute totals](07-results/minute_summary.csv) · [Day records](07-results/minute.csv) · [Depth](07-results/depth.csv)

## Source review

Reviewed source and documentation statically. No external strategy was installed or executed. Blob identifiers below refer to the files inspected.

- **Dynamic-Grid-Trading.** The [driver](https://github.com/colachenkc/Dynamic-Grid-Trading/blob/main/src/dgt_backtest.py#L76-L106) (`7fd83b93`) passes 13 positional arguments to a [12-parameter function](https://github.com/colachenkc/Dynamic-Grid-Trading/blob/main/src/grid_logic.py#L57-L97) (`96d3f676`). The extra argument is `max_price`. Settlement also supplies an unsupported keyword of that name. These calls would raise TypeError. The [same driver](https://github.com/colachenkc/Dynamic-Grid-Trading/blob/main/src/dgt_backtest.py#L37-L58) fixes low before high, replaces later opens with previous closes and loops over multiple levels. The [reset logic](https://github.com/colachenkc/Dynamic-Grid-Trading/blob/main/src/grid_logic.py#L4-L35) uses arithmetic steps and additional deposits when cash runs short. The [paper](https://arxiv.org/abs/2506.11921) describes geometric spacing. We cannot treat the published repository as a verified fixed-capital replication.
- **SPY momentum.** The [public replication](https://github.com/PazSheimy/spy-intraday-momentum-oos/blob/main/src/zarattini_intraday_momentum.py#L96-L190) (`70eb0e66`) lags the same-clock average and shifts exposure. The close-to-close P&L still assumes signal-close execution. It permits 4x leverage even when volatility is unavailable or zero. A zero signal exits at a checkpoint. The [reported out-of-sample Sharpe of 0.39](https://github.com/PazSheimy/spy-intraday-momentum-oos) belongs to that study. Its licensed SPY data are absent. OIH below is a separate test.
- **Binance.** The [downloader](https://github.com/binance/binance-public-data/blob/master/python/download-kline.py) (`1be67917`) offers daily and monthly archives and optional checksum downloads. [Spot timestamps change to microseconds in 2025](https://github.com/binance/binance-public-data). Crypto data were excluded from US equity tests.
- **HftBacktest.** The [published implementation](https://hftbacktest.readthedocs.io/en/latest/tutorials/Market%20Making%20with%20Alpha%20-%20Order%20Book%20Imbalance.html) models queue position, latency and a 0.005% maker rebate. A signal diagnostic is feasible on actual depth. Reproducing maker P&L requires queue assumptions, venue fees, inventory and fill modelling. Hong Kong Webull documents [three pushes per second per connection](https://developer.webull.hk/apis/docs/market-data-api/data-streaming-api/), [15 requests per second per US order operation](https://developer.webull.hk/apis/docs/trade-api/overview/) and [180 days per minute-bar query](https://developer.webull.hk/apis/docs/reference/historical-bars/). Entitlements and actual broker costs were not checked.
- The [opening-range example](https://www.quantconnect.com/research/18444/opening-range-breakout-for-stocks-in-play/) selects from a liquid stock universe by relative opening volume. One ETF cannot reconstruct the selection. Neither the opening-range study nor the SPY first-to-last half-hour paper was replicated.

## Thirty stocks on Task 06 inputs

The [hourly study](../../app/gridapp/band.py) adds E to the fixed-grid baseline. Use the same grid, initial capital of $10,000 per stock-window, one share per level, floor, engine and costs as [Task 06](06-results/summary.csv). E pauses buys below the gap-adjusted lower band. At the end of each full hour compare the raw close with the smaller of the open and prior close times one minus the mean absolute move from open at that hour over the previous 14 sessions. Existing orders match before the signal can cancel them. Missing endpoints, short sessions without that full hour and zero volume block buys. Sells stay enabled. No claim is made about prices between checkpoints.

| Rule | Choppy mean | Down mean | Down mean maximum drawdown | Down mean capital used |
| --- | ---: | ---: | ---: | ---: |
| A fixed | +0.00065% | −0.19479% | 0.53649% | 2.89145% |
| B prior 50-day filter | −0.02512% | −0.13669% | 0.34648% | 1.79404% |
| D upward reset | −0.00437% | −0.19674% | 0.54508% | 2.92364% |
| E downside band | −0.00627% | −0.16181% | 0.42999% | 2.23535% |

All 602 choppy and 335 down stock-months are matched. The 95 continuous windows overlap the monthly cohorts and are reported separately. Down months paired against A had 128 improvements, 127 deteriorations and 80 ties. From 2024 onward, the advantage fell to 0.00264 percentage points over 83 observations. These are previously examined dates and correlated stocks. E has no independent holdout.

8,067 scheduled checkpoints lacked required observations, including warm-up history and shortened days. Counts include checkpoints after a floor stop. Removing windows with missing gate inputs leaves 273 down observations, with A at −0.23088% and E at −0.19303%. Also removing the Task 06 quality flags leaves 168 down observations and 320 choppy observations. The choppy means are then −0.01762% for A and −0.02521% for E. Exposure remains unequal.

## Minute execution experiment

[Kibot](https://www.kibot.com/free-historical-intraday-data.html) supplied [OIH](https://api.kibot.com/?get=NaatWNJD) for October 1 through December 29, 2026. Of 23,820 scheduled minutes, 19,201 had valid observations across all 62 sessions. The [format](https://www.kibot.com/file-format/data-format-reference.html) allows omitted intervals. A gap cannot fill an order. Half-hour signals use the last observed trade in that bucket, up to six minutes before the final minute. No bucket was empty.

The [minute simulator](../../app/gridapp/minute.py) shares order selection, self-cross checks and fee rules with the app. It is a daily experiment independent of the hourly engine. Each day starts flat. Each ten-level geometric grid is fixed around that day's open with total relative width equal to the mean relative daily range over the preceding 14 full sessions. The upward rule may reset once while flat. The downside rule applies the lower band. Trend buys ten shares only above both the upper band and running typical-price VWAP, otherwise exits. Grid levels use one share each. Equal maximum shares do not equalize exposure. All strategies flatten before the close.

Orders refresh every 30 minutes, with one minute reserved for submission. Closing orders are requested five minutes before close. At most one order fills per observed minute. Strict limits require a one-cent trade-through, open first, then low before high. No new orders respond to same-minute fills. Market fills use the next eligible observed open with one cent adverse slippage per share. Simulated charges include one cent per filled order plus the local sell fee model. Stress doubles the fixed fee and raises market slippage to three cents. Missing quotes, queue priority and cancel races remain unmodelled.

| Rule | 48-day net | Stress net | Maximum drawdown | Turnover / $10k | Filled / sent |
| --- | ---: | ---: | ---: | ---: | ---: |
| Fixed | −$268.19 | −$273.96 | 3.12% | 16.17 | 383 / 2,903 |
| Upward | −$268.80 | −$275.76 | 3.24% | 19.38 | 460 / 2,952 |
| Downside gate | −$272.24 | −$277.93 | 3.16% | 15.89 | 375 / 2,880 |
| Trend | +$109.33 | +$104.29 | 0.88% | 8.64 | 24 / 24 |

High-first and low-first totals agreed under these restrictions. Allowing touches helped fixed by $0.84. The upward grid reset 14 times. Trend traded on nine days. Removing October 23 and December 18 changes its net to −$25.44. This concentration check is retrospective. Market and limit fill rates measure different order types.

## Quote and depth checks

[IVE](https://api.kibot.com/?get=qeoWgfEE) has 43,892 trade rows across 21 days from November 30 through December 29, 2026, with 23,984 distinct seconds. The median quoted spread was $0.02, with 493 locked and nine crossed quotes. Trade size cannot supply resting queue size. These spreads were never assigned to OIH.

The [LOBSTER AAPL five-level sample](https://php.lobsterdata.com/info/DataSamples.php) for June 21, 2012 passed ZIP integrity checks. The diagnostic pairs the [event and book rows](https://php.lobsterdata.com/info/DataStructure.php) and takes the last available book at each second, producing 23,399 snapshots. Using the sign of five-level bid size minus ask size, the mean signed one-second mid-price move was −0.00835 cents per share. Crossing both spreads gave −15.18 cents before fees. With a one-second delay those figures were −0.04747 and −15.22 cents. These hypothetical directional observations overlap and come from one venue on one day. No passive fills are inferred.
