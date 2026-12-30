# Task 09 · DTR breakout selection in one cash account

[Historical screen](09-results/explore.html) · [Source](../../app/gridapp/selection.py) · [Results](09-results/summary.csv) · [Thresholds](09-results/thresholds.csv) · [Latest snapshot](09-results/latest.csv)

The DTR filter improved historical growth relative to the same breakout ledger. Maximum drawdown increased when DTR was used alone. Adding relative strength improved the historical trade-off but remained sensitive to a few stocks. All results are exploratory.

## Rules fixed before replay

True range is the maximum of today's high minus low, absolute high minus yesterday's close, and absolute low minus yesterday's close. DTR divides this by the simple average of the **preceding** 14 true ranges. The current day is excluded. Zero denominators do not qualify. The expansion cutoff is 1.5.

Use the Task 08 universe and daily eligibility rules. A signal requires a closing price strictly above the prior 20 highs. The exit uses a close below the prior 10 lows. The strength filter requires the stock's 63-session price return to beat SPY's adjusted return. Rank by excess return in the strength variants and by percentage above the channel otherwise. Break ties by symbol. The ranking includes held names, but positions cannot be pyramided.

One $10,000 long-only ledger per rule, at most five positions, integer shares. Each order targets at most 19% of signal-day equity. The risk variant also caps quantity so one prior ATR times the order size is at most 0.5% of equity. This is an entry sizing rule. Gaps and later price changes can produce larger losses and allocations. No additional stop is imposed.

Execute at the following close as a proxy, with 5 basis points adverse slippage on each side plus the local simulated fee model. Convert outstanding shares and orders on splits. Decline unfundable orders without using same-close sales. Equity includes unsold inventory marked at the last close. No external deposits, leverage, dividends, interest, tax or final liquidation. The comparison with SPY uses its adjusted return scaled by the portfolio's prior exposure, without trading costs. No order or model calls are made.

## Historical results

Daily closes from January 2016 through November 2026. Each row uses its own account. Drawdown is measured at daily closes. Unlike Task 08, stocks compete for capital and a limited number of slots.

| Entry rule | Annualized | Max drawdown | Mean invested | 2022 net | Mean down month | Mean choppy month |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Breakout | 14.24% | 35.18% | 76.22% | −18.00% | −3.87% | +0.23% |
| DTR | 21.89% | 36.70% | 71.60% | +1.08% | −3.07% | +0.42% |
| Strength | 18.38% | 30.18% | 74.92% | −12.61% | −3.95% | +0.08% |
| Both | 25.76% | 30.62% | 69.38% | −0.01% | −2.68% | +1.44% |
| Both with ATR sizing | 19.02% | 20.97% | 63.74% | +0.73% | −2.49% | +1.15% |

There were 5,461 stock-day breakouts, 1,754 with expansion and 1,280 passing both filters. The combined account bought 349 times. On the last observed session, November 30, 2026, NET was the only combined signal. Its DTR was 1.625, the close was 1.61% above the channel and 63-session excess return was 12.94 percentage points. GOOGL had greater expansion but closed below the channel. The last day's orders cannot be filled within this sample.

## Failure checks

- With 20 basis points per side, both filters produced 23.30% annualized with a 31.03% drawdown. The risk variant produced 17.61% with a 21.63% drawdown.
- Removing AMD, NVDA and MU reduced the combined result to 15.59% annualized and increased drawdown to 36.00%. The risk variant fell to 12.18% annualized. The exclusions were selected using Task 08 results.
- After the primary replay, threshold diagnostics at 1.25 and 1.75 gave combined annualized growth of 21.91% and 27.57%. The higher threshold increased maximum drawdown to 40.99%. Retain the initial 1.5 rule for subsequent validation.
- Combined annualized growth was 17.74% through 2023 and 50.75% from 2024. Choppy months averaged +3.07% early and −1.07% later. The later dates have already been examined. The chosen stock list favors surviving, well-known names, coverage changes over time and dividends are omitted for stocks. Strong performance here does not establish a deployable edge.

## Checks

Run from the app directory with the same daily inputs as Task 08. The HTML is a static snapshot with local filters.

```powershell
..\.venv\Scripts\python.exe -B -m gridapp.selection
..\.venv\Scripts\python.exe -B ../dev/claude/09-verify.py
..\.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider --basetemp="$env:TEMP\grid-$(New-Guid)"
```

The independent check recomputes signal eligibility on buys, exits, execution dates, split conversions, prices, fees, cash, daily marks, cumulative returns and maximum drawdowns from the five base ledgers. It checked 3,892 fills and 13,715 daily marks. Stress summaries are separate reruns.
