# Task 10 · Validate DTR entries

Freeze Task 09 at DTR ≥ 1.5, positive 63-session excess return, 20/10 channels and both sizing policies. Keep the original close-to-next-close ledger, fees and five-slot account. No broker calls, models, news or threshold search.

Compare unchanged entries, SPY adjusted close strictly above its trailing 200-session mean including the signal day, historical S&P 500 membership on the signal day, and their intersection. Filter new buys only. Keep exits and valuations for all holdings. Use prior SPY observations for warm-up. Map BRK-B to BRK.B and apply inclusive starts and exclusive ends from the [interval snapshot](https://github.com/fja05680/sp500/tree/6dbde3d1160add8a45ce407d226929854229f8c9). This checks a selected subset of the index.

Replay the full basket and exclude AMD, NVDA and MU, each at 5 and 20 bps per side. Report annualized growth, maximum drawdown, exposure, matched SPY, down and choppy month results, and the 2022 and later periods. Reuse Task 06 stress windows. Restart with cash in each three-calendar-year window from 2016–2018 through 2023–2025. Compare each gate with the same sizing baseline. The overlapping windows describe start-date sensitivity. All dates have already been studied.

Check the baseline against Task 09, verify signal timing, membership boundaries, split handling and exits when new purchases are disabled. Keep external snapshots and raw trades local. Report counterexamples alongside improvements.
