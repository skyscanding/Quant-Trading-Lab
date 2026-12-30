# Task 11 · How DTR breakouts performed in weak markets

The previous return estimate did not generalize to a larger universe. The combined basket earned 0.15% annualized with a 33.97% drawdown, against 19.02% and 20.97% for the original 30. The same five positions must now compete with many more candidates. A higher candidate count does not diversify a five-position book by itself.

[Local interactive snapshot](11-results/explore.html) · [Plan](11-expansion.md) · [Coverage](11-results/coverage.csv) · [Accounts](11-results/summary.csv) · [Regimes](11-results/regimes.csv) · [Monthly returns](11-results/monthly.csv) · [Stress windows](11-results/stress.csv)

## Common period from January 2016 to November 2026

Of 726 distinct historical index labels, 715 had at least one eligible signal date, 695 passed all entry filters at some point, and 324 were purchased in the historical account at 5 bps. Of the 715, 693 were outside the original list, giving 723 distinct eligible names across the combined sample. These counts span time. The number eligible on a single date is smaller.

Each account starts with $10,000 and keeps positions across months. Use [Task 09](09-result.md) ATR sizing, five slots, whole shares, DTR ≥ 1.5, positive 63-session excess return, 20/10 channels and next-close fills. The table includes simulated fees and 5 bps adverse slippage per side. Drawdown measures peak-to-trough loss at daily closes.

| Pool | Annualized | Max DD | Down month mean | Positive | Choppy month mean | Positive |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Original 30 | 19.02% | 20.97% | −2.49% | 3/17 | +1.15% | 15/28 |
| Original names with historical membership, new feed | 14.26% | 23.61% | −2.41% | 2/17 | +0.16% | 12/28 |
| Historical members | −0.72% | 38.01% | −5.06% | 1/17 | −0.32% | 16/28 |
| Historical members outside the original list | 0.35% | 32.33% | −4.88% | 1/17 | −0.62% | 12/28 |
| Union, preserving original feeds for overlapping names | 0.15% | 33.97% | −4.45% | 1/17 | −0.08% | 14/28 |
| Historical members with RVOL ≥ 1.5 | 6.32% | 25.95% | −4.61% | 1/17 | −0.49% | 12/28 |

The original member subset on the earlier feed earned 14.44% annualized in [Task 10](10-result.md). The same-list comparison above also changes warm-up and corporate-action handling. It is a diagnostic for switching data sources. Keeping the new feed and opening eligibility to all historical members reduced annualized growth by about 15 percentage points. This retrospective comparison cannot isolate a causal effect.

## Losses and recovery

- **Down months** have SPY returns ≤ −4%. The union beat the original basket in only 5 of 17 paired months. In the historical account, the best such month earned +0.014% and October 2018 lost 9.81%. Average daily-exposure-matched SPY performance over these months was −5.19% versus −5.06% for the historical portfolio. That small difference still left substantial downside.
- **Choppy months** have absolute SPY returns ≤ 2% and summed absolute daily returns ≥ 10%. Historical members earned a median +0.50%. The 16 gains averaged +1.94% and the 12 losses averaged −3.35%. In April 2025 SPY lost 0.87%, the matched benchmark lost 5.47% and the account lost 12.60%. Omitting that month after observing it would lift the mean to +0.13%. The table retains it. Both regime labels use completed months and never feed orders.
- **Costs and volume.** At 20 bps, annualized union performance fell to −2.27%. RVOL compares signal volume with the mean over the prior 20 sessions. It raised annualized historical performance to 6.32% at 5 bps and 3.35% at 20 bps. Its 2022 loss was 16.74% at 5 bps, versus 8.60% without RVOL. There is no consistent protection in weak markets.

| Window | Historical net | Window DD | Sessions to recover | Union net |
| --- | ---: | ---: | ---: | ---: |
| 2018 Q4 | −11.49% | 12.06% | 572 | −6.43% |
| Feb–Mar 2020 | −14.43% | 20.87% | 111 | −14.67% |
| 2022 | −8.60% | 14.05% | Open | −14.48% |
| Feb–Apr 2025 | −14.11% | 20.17% | Open | −14.43% |

Each local peak starts at the previous close. Recovery counts sessions from the deepest trough to regaining its peak, including later dates. Open means no recovery by 2026-11-30. Full-account peaks differ from local peaks.

A separate historical account started in January 2007. It lost 24.71% in 2008 with a 28.55% within-year drawdown. The entire run earned 0.24% annualized with 46.56% maximum drawdown. It averaged −5.27% across 31 down months and −0.05% across 64 choppy months. Capital paths and membership differ from the later start.

## Coverage and limitations

[Johnbrick123/sp500-data](https://github.com/Johnbrick123/sp500-data/tree/425c001236fed1ba41e3cb8a280a0b72ebf76793) supplied the two [release files](https://github.com/Johnbrick123/sp500-data/releases/tag/data). File hashes are pinned in [the loader](11-expand.py). Use inclusive membership starts and exclusive ends at signal time. Source labels already account for some ticker changes. Retain exits after removal. Require 200 consecutive valid high, low and close observations including the signal date. Use the source's [split conventions](https://github.com/Johnbrick123/sp500-data/blob/425c001236fed1ba41e3cb8a280a0b72ebf76793/compute_adjusted.py) for Tiingo, WIKI and CRSP. Screen on a consistent split basis and reconstruct traded prices. A close can mark inventory if an incomplete low channel prevents an exit decision. Missing ordinary closing marks for positions interrupt replay.

- The longer period contains 923 labels and 822 ever eligible. Of 2,517,378 member sessions including the initial signal date, 53,104 lacked valid OHLC inputs and 2,434,888 passed warm-up. All 89 predominantly CRSP labels lacked sufficient ranges, including Lehman. Coverage is weakest in older years. This study still has selection bias.
- When a held series ends, credit the last mark after the next session's trading budget, without a synthetic market fill. This retrospective proxy uses the end of the source series. Actual merger payments, delays, share consideration and defaults are unresolved. Crediting 80% cut 5 bps historical growth to −2.20% annualized and long-run growth to −2.77%. Changes in available cash can alter the subsequent trade sequence. Haircuts do not bound potential losses.
- For noninteger conversions, cash out at the event close times the source ratio as a value proxy. Cancel pending orders on settlement dates. See the actions column in the account summary. No dividends for stocks, cash yield, tax or forced terminal sales. Matched SPY compounds adjusted daily returns times prior account exposure without costs. Results are exploratory.

## Reproduce

Use the Task 09 daily files. Place the pinned prices.parquet and membership_intervals.parquet under state/task11. The upstream release changes over time. The script rejects differing snapshots. The optional expansion runner used Python with pandas 3.0.3, NumPy 2.5.1 and PyArrow 24.0.0. The application and summary verification require none of those additional packages. Run from the project root.

```powershell
python dev/claude/11-expand.py
python dev/claude/11-verify.py
```

The HTML is a static snapshot with local selectors. The verifier checks calendar labels, compound returns, the original account and 36 group summaries. A separate run checked execution dates, buy membership, volume and position limits across 18,104 fills from the new source. Repeated experiments share trades.
