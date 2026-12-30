# Task 11 · Expand the DTR universe and measure weak markets

Keep Task 09's DTR threshold of 1.5, relative strength, 20/10 channels, 200-session warm-up, ATR sizing, five positions, $10,000 and next-close fills. Do not select names by realized returns. Test 5 and 20 bps per side with the same fees. Compare the original basket with historical S&P 500 members, a version excluding the original symbols, and the union. Retain the original feeds for overlapping names in the union. Use effective membership on the signal date for additional names. Exits remain active after removal. No look-ahead liquidation, forward-filled prices, news, broker calls or parameter optimization.

Use the original January 2016 to November 2026 window. Separately start the historical index basket in January 2007 to cover the financial crisis. Check the source, split basis, validity of high/low/close, missing sessions, entry eligibility and any orders or holdings affected by unavailable prices. Preserve input hashes locally. Label the limitations of delisting coverage.

Report all SPY down months (return ≤ −4%) and choppy months (absolute return ≤ 2% and summed absolute daily moves ≥ 10%) after the fact. Include worst month, positive months, matched exposure SPY returns, drawdown and recovery. Keep continuous capital through stress episodes. Report 2008, 2018 Q4, February–March 2020, 2022 and February–April 2025 separately. Restrict comparisons to identical dates and account starts.

As a separate diagnostic when volume coverage permits, require signal-day volume ≥ 1.5 times the mean over the preceding 20 sessions. Compare with the same historical universe and costs. Do not tune this filter or change the production strategy.
