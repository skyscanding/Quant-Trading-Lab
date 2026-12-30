# Task 10 · Does restricting DTR entries improve downside protection?

Keep the ATR-sized DTR and relative-strength portfolio as a research baseline. Neither entry restriction consistently reduced losses. The SPY filter lowered full-period drawdown with ATR sizing, yet the 2022 result deteriorated by 15.92 percentage points. No change to the broker or execution service follows from this study.

[Experiment plan](10-validation.md) · [Code](../../app/gridapp/validation.py) · [Summary](10-results/summary.csv) · [Stress periods](10-results/stress.csv) · [Restarts](10-results/restarts.csv) · [2022 contributions](10-results/attribution_2022.csv)

## Public repositories reviewed

- [saraliu-stack/spy-sma200-backtest](https://github.com/saraliu-stack/spy-sma200-backtest/blob/85e83aa2dd0d79803636d1b989e43cf08d39623f/spy_sma200_backtest.py) shifts the SPY signal by one day and charges 10 bps on each signal change. We allow new purchases when the signal close is strictly above its own trailing 200-session mean. The original channel exit remains active. No forced liquidation or Treasury yield.
- [danielkim009-cmd/stock-screeners](https://github.com/danielkim009-cmd/stock-screeners/blob/d1e59fc86f29b8bab552a9bcbfd849f0796d7f5c/backend/sliding_window_test.py) compares overlapping ten-year windows. We restart with cash over three calendar years because our sample covers fewer than eleven years.
- [fja05680/sp500](https://github.com/fja05680/sp500/tree/6dbde3d1160add8a45ce407d226929854229f8c9) supplies effective membership intervals and dated snapshots. Only new purchases require membership on the signal date. AMD re-enters on 2017-03-20 and SMCI enters on 2024-03-18. BRK-B maps to BRK.B. Other symbols use exact ticker matches. We tested only the intersection with our existing list. It omits many historical constituents and delisted returns.

We implemented the checks locally. No external strategy code or third-party data is bundled here.

## Results

January 2016 through November 2026, 30 selected stocks, $10,000 per account, up to five positions. All entries require DTR ≥ 1.5, positive 63-session excess return and a close above the previous 20 highs. The exit is below the prior 10 lows. Signal at close and fill at the next close with 5 bps adverse slippage per side and simulated fees. See [Task 09](09-result.md) for details. The `risk` rows cap one prior ATR of entry risk at 0.5% of equity. The `both` rows retain the 19% allocation limit alone.

| Entry filter with ATR sizing | Annualized | Max DD | Mean invested | 2022 net | Mean down month | Mean choppy month |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Base | 19.02% | 20.97% | 63.74% | +0.73% | −2.49% | +1.15% |
| SPY above SMA200 | 14.60% | 18.55% | 57.10% | −15.19% | −2.82% | +1.22% |
| Index members | 14.44% | 24.64% | 60.66% | −2.66% | −2.52% | +0.19% |
| Both restrictions | 11.92% | 23.58% | 54.33% | −12.62% | −2.39% | +0.25% |

The 17 down months have SPY returns of −4% or worse. The 28 choppy months have absolute SPY returns up to 2% and summed absolute daily movement of at least 10%. These labels are applied after trading. From 2024 onward all four ATR-sized variants lost money on average in choppy months. The base averaged −1.21% and the SPY filter averaged −0.79%.

### What happened in 2022

Of 24 base purchases, 17 came from signals at or below the SPY average. The filtered account made 15 purchases. Releasing slots and cash changes subsequent orders. The two SMCI purchases were absent in the filtered account, removing a +3.07 percentage point contribution. NEM contributed +1.45 points in the base account and −1.98 in the filtered account with different entry dates. Avoiding AMD also removed a −1.09 point loss. Contributions include opening inventory, closing inventory, fees and fills, divided by each account's own opening equity. Differences include changes in position size and earlier account history.

### Stability

- In eight overlapping cash restarts, the SPY filter beat the ATR-sized baseline on annualized growth in two windows and lowered drawdown in two. Membership alone scored three and four respectively, and both restrictions together scored one and three. These are descriptive counts. The windows share dates.
- Without ATR sizing, adding the SPY filter cut growth from 25.76% to 19.97% and increased drawdown from 30.62% to 32.97%.
- With ATR sizing and 20 bps per side, base annualized growth was 17.61%. Excluding AMD, NVDA and MU reduced this to 10.69%. With both restrictions under the same stress, growth fell to 2.21% versus 4.82% for SPY scaled by prior portfolio exposure. The SPY comparison includes dividend adjustments and omits trading costs. Individual stocks omit dividends.
- The dates and stocks were previously examined. Inflation of results from stock selection remains possible. Test unseen securities with full price histories and delisting treatment before considering deployment.

## Reproduce

Supply the Task 09 local inputs and its summary. From the project root with the environment active, save the two pinned CSVs locally. The main run checks the interval file SHA-256. The verifier compares both representations from the same provider, checks every SPY signal, compares 24 prior summary rows and reconciles 2022 attribution against account equity.

```powershell
New-Item -ItemType Directory -Force state | Out-Null
$source = 'https://raw.githubusercontent.com/fja05680/sp500/6dbde3d1160add8a45ce407d226929854229f8c9'
Invoke-WebRequest "$source/S%26P%20500%20Ticker%20Intervals.csv" -OutFile state/task10-intervals.csv
Invoke-WebRequest "$source/S%26P%20500%20Historical%20Components.csv" -OutFile state/task10-components.csv
Set-Location app
python -m gridapp.validation
python ../dev/claude/10-verify.py
python -m pytest tests/test_selection.py tests/test_validation.py
```

The verifier matched 82,320 ticker-date pairs across 2,744 dates including the first signal day. The portfolio has 2,743 daily returns. Both files share a source and can share errors.
