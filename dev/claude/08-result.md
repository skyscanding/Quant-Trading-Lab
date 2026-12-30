# Task 08 · Long-only trend following

[Interactive comparison](08-results/explore.html) · [Code](../../app/gridapp/trend.py) · [Summary](08-results/summary.csv) · [Monthly paths](08-results/months.csv) · [Regimes](08-results/regimes.csv) · [Stock accounts](08-results/stocks.csv) · [Coverage](08-results/coverage.csv) · [Sensitivity](08-results/sensitivity.csv)

**The 20/10 breakout reduced drawdown but did not beat a frictionless basket with matching exposure. The intraday edge disappeared with modest simulated trading costs.** Keep all three rules offline.

## What was measured

Use the [frozen universe](../../app/gridapp/universe.py) through November 2026. Each stock has a separate $10,000 long-only account, with integer shares and a 95% target at entry. Prices and shares follow splits. T and PFE begin 200 sessions after the last non-integer factor disappears to avoid treating a distribution as a split. Other symbols require at least 200 prior sessions. All daily dates from the first available record through the end were checked against the reference calendar. Dividends, cash yield, taxes and terminal liquidation are omitted.

- Breakout enters on a daily close strictly above the previous 20 highs and exits below the previous 10 lows. The signal bar is excluded from both channels.
- Average targets long when the last 50 closing prices average more than the last 200. Hold targets long throughout. All daily rules size at the prior close and fill at the following close as an execution proxy. Orders that cannot be funded are declined. The next signal may try again. Positions and P&L carry across month boundaries.
- Momentum uses full sessions with all hourly bars and 14 preceding complete full sessions. Half days are skipped. The gap-adjusted upper band equals the larger of the previous close and the open multiplied by one plus the mean absolute return from open at that checkpoint over those 14 sessions. Long requires a close above both this band and running volume-weighted typical price. A failed signal exits. Signals at 10:30 through 13:30 New York time are acted on one hour later, with a scheduled 15:30 exit. Day hold targets long in the same 11:30–15:30 window. Fills use observed interval opens and a bar-volume feasibility check. This hourly adaptation cannot reproduce the previous OIH minute strategy.
- The base scenario uses adverse execution of 5 basis points on each side plus the existing simulated order and sale fees. Stress uses 20 basis points. The zero-cost diagnostic waives fees and slippage. These are assumptions. Actual broker fills are unknown.

The headline series compounds the daily equal-weight average of available account returns. Annualization uses 252 observed sessions. Drawdown uses daily closing equity. Independently sized accounts drift between entries. Combining their percentage returns into an index assumes costless daily reweighting, so these numbers do not describe an executable pooled $10,000 account. The matched benchmark multiplies the basket's average invested fraction before each return interval by the equal-weight underlying price change. Intraday interval contributions use start-of-day capital. This frictionless diagnostic preserves aggregate timing and tests stock selection after costs. It does not price a competing execution plan.

## Results

| Rule | Annualized | Maximum drawdown | Mean exposure | Matched annualized | 2022 net | 2024 onward annualized |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Breakout | 9.07% | 11.64% | 42.51% | 11.38% | −2.30% | 12.54% |
| Average | 15.06% | 27.12% | 62.38% | 15.74% | −9.78% | 21.49% |
| Hold | 25.24% | 28.67% | 96.47% | 25.22% | −15.76% | 33.86% |
| Momentum | −4.46% | 38.83% | 13.99% | 0.76% | −4.61% | −4.01% |

At matched exposure the breakout benchmark had 9.73% drawdown, less than the strategy's 11.64%. The lower raw drawdown versus hold reflects substantial time in cash. Both daily systems finished positive in 23 of 30 individual accounts. For the breakout, excluding AMD, NVDA and SMCI cuts annualized growth to 6.03%. For the moving average, excluding NVDA, AMD and MU cuts it to 9.82%. Contributors are ranked by summed daily return divided by the number of eligible stocks that day. These exclusions were chosen after seeing performance.

| Mean monthly return | SPY down (17) | Choppy (28) | SPY up (28) |
| --- | ---: | ---: | ---: |
| Breakout | −1.76% | +0.28% | +2.76% |
| Average | −3.91% | +1.00% | +3.89% |
| Hold | −6.50% | +1.25% | +7.39% |
| Momentum | −0.68% | −0.32% | −0.09% |

Task 05 down and choppy labels are unchanged. Up requires at least +4% for SPY. Another 58 months fall outside those categories. Labels were applied after trading. Two of the 17 down months were profitable for the breakout. The strategy remained vulnerable during declines.

Momentum finished positive on six stocks and generated 29,466 fills with annual traded notional of roughly 126 times equity, counting buys and sells. Its annualized growth fell from +1.93% at zero cost to −4.46% at base and −20.48% at stress. At 20 basis points breakout and average earned 7.79% and 14.78% annualized. Replaying with different costs can change rejected orders, share counts and future exposure.

## Limits and checks

Of 66,228 daily stock observations, 55,402 qualified for intraday testing. Exclusions comprised 535 short sessions, 7,837 missing or zero-volume days, 2,448 insufficient-history days and six action dates. Requiring a full session is a retrospective data-quality screen. It can favor liquid, uninterrupted days. Positive-volume aggregate bars can still have missing minutes. Individual annualized figures use available days only and may span less than a year. This handpicked universe contains survivors and established winners. The later sample covers previously inspected dates. Neither period is a pristine holdout.

Run from the app directory. Regenerating the CSVs requires external price data. The verification command uses only the published summary tables and market labels. The interactive HTML is a frozen local view of the 5 and 20 basis point cases.

```powershell
..\.venv\Scripts\python.exe -B -m gridapp.trend
..\.venv\Scripts\python.exe -B ../dev/claude/08-verify.py
..\.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider --basetemp="$env:TEMP\grid-$(New-Guid)"
..\.venv\Scripts\python.exe -B -m ruff check --no-cache gridapp tests
```

Before considering automation, use an independently chosen universe and a single cash ledger with explicit rebalancing costs, dividends and position caps. No broker, news or model integration was changed.
