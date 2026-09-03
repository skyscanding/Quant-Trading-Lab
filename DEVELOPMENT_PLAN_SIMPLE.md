# News Agent — Plan & Progress, in Plain English

*Version 2 — updated 2026-09-02. This is the simple companion to
[DEVELOPMENT_PLAN.md](DEVELOPMENT_PLAN.md). Use the checklist below to trace
progress; the "Status" column is updated as work lands.*

---

**Bottom line —** The one-month build is finished early and it works: you have a
desktop app that reads the news, turns it into buy/sell ideas with built-in
safety limits, watches the market around the clock, grades its own past ideas,
and adjusts how bold it is — without ever placing a real trade. Then we ran a
deep independent inspection of how the system handles *price data*, and it found
29 confirmed flaws. None of them lose money directly (the agent only sends
alerts), but several make it quieter, blinder, or more overconfident than it
should be. Version 2 of the plan is the repair program for those flaws.

**What phase 1 delivered.** Over four planned weeks (finished in five days of
intensive work), the system gained: a brain that reads headlines and proposes
long/short ideas; a strict "firewall" (a deterministic safety checker — plain
rules, no AI — that every idea must pass before you see it); a 24-hour monitor
that watches prices and big economic events; a self-grading loop that replays
old ideas against what prices actually did (a "backtest") and only lets the
agent get more aggressive when its track record earns it; and a desktop app
with 8 tabs and 9 buttons covering every function. 342 automatic checks
("tests" — small programs that verify each piece still works) all pass.

**What the inspection found.** The root problem is simple to say: whenever the
system fetches a price, it gets back a bare number — with no note of *where* it
came from, *when* it was measured, or *whether the lookup even worked*. A price
with no story attached causes quiet mistakes. The four that matter most:

**The dishonest test problem.** Two of our automatic checks secretly reached
over the internet to a real broker using your real keys. That means "all checks
pass" partly meant "the internet happened to answer" — so we can't fully trust
the green light until the checks are sealed off from the network. This gets
fixed first, before anything else.

**The flattering-backtest problem.** For currency trades, price history comes
stamped with London dates, but our grader reads them as New York dates. The
mismatch lets some ideas be graded against price movement that happened *before
the idea existed* — which makes past results look better than they were. That
matters because good-looking results are exactly what permits the agent to get
more aggressive. This is the most important single bug.

**The accidental-blacklist problem.** If a price lookup fails once — a network
hiccup, a busy server — the system can permanently mark that stock as "not
real" and silently ignore it forever after. A one-second glitch shouldn't
blind the agent to NVIDIA for the rest of the week.

**The sister program reading an empty folder.** A separate, older program of
yours (Trading_agent) reads this agent's daily news file — but it's pointed at
a folder that's been dead since the rename. Worse than getting nothing: with
"no news" it wrongly concludes quiet strength and generates trade ideas whose
reasoning is false. A one-line fix in that other program.

**The fix (phase 2).** Every price will now travel with its passport: who
reported it, what kind of number it is (a live trade vs. yesterday's close),
and how fresh it is. That one idea — borrowed from inspecting how a large
commercial trading app (Webull) does it — cures most of the list. The rest are
targeted repairs: seal the tests, stop the permanent blacklisting, fix the
time-zone grading, make the app show a warning when a data panel is broken
instead of just looking empty, and add sanity limits so a garbage price (a
$200 stock reported as 1 cent) is discarded instead of alerted.

**Who does the work.** Two AI models share it, now under a fixed rule instead
of case-by-case judgement. **Fable 5** (the stronger, more careful model) takes
everything where a subtle mistake silently corrupts signals: safety logic,
backtest correctness, time-zone math, the price-cache repair. **Opus 4.8**
handles the routine parts — paperwork-like schema edits, test cleanup, small
config fixes — and also independently reviews every Fable deliverable looking
for mistakes before each stage is declared done.

---

## Progress checklist

Phase 1 (all done):

| # | What | Status |
|---|---|---|
| 1 | News reading, ranking, storage (M0) | ✅ Done |
| 2 | Ideas engine + safety firewall + stop/target levels (W1) | ✅ Done |
| 3 | 24-hour monitor + economic calendar + alerts (W2) | ✅ Done |
| 4 | Self-grading backtests + bounded autonomy (W3) | ✅ Done |
| 5 | Desktop app, all functions verified reachable (W4) | ✅ Done |

Phase 2 (the repair program — runs in this order, each step re-verified):

| # | Step | In plain terms | Who | Status |
|---|---|---|---|---|
| 1 | P2-0 | Seal the tests off from the internet so "all green" is trustworthy | Opus | ✅ Done (2026-09-02) |
| 2 | P2-1 | Define the price "passport" (the new Quote record) | Opus | ✅ Done (2026-09-02) |
| 3 | P2-2 | Make every price fetch fill in the passport | Fable | ✅ Done (2026-09-02) |
| 4 | P2-3 | Stop permanent blacklisting; make a dead price feed raise an alarm instead of silence; cap how long one check can stall the loop | Fable | ✅ Done (2026-09-02) |
| 5 | P2-4 | Save the passport with each idea (old saved ideas must still open); show *when* each idea was created in the app | Fable | ✅ Done (2026-09-02) |
| 6 | P2-4b | Keep the news analysis that justified each idea, so "why?" is answerable after a restart | Opus | ✅ Done (2026-09-02) |
| 7 | P2-4c | Stop a relevance score from doubling as evidence strength (it could mint a wrong short) | Fable | ✅ Done (2026-09-02) |
| 8 | P2-4d | When a data panel breaks, show a badge — never a silently empty screen | Opus | ☐ Not started |
| 9 | P2-5 | Fix the London/New York date mix-up that flatters currency backtests | Fable | ☐ Not started |
| 10 | P2-5b/5c/5d/5e | Smaller repairs: overnight session bookkeeping, news-age freshness, garbage-price limits, remembering news across restarts | Mixed | ☐ Not started |
| 11 | P2-6/7 | Config-file robustness and a date-comparison fix | Opus | ☐ Not started |
| 12 | P2-R1 | Independent adversarial review of all the risky changes | Opus | ☐ Not started |
| 13 | P2-8/9 | Housekeeping, done separately so they can't tangle the main work | Opus | ☐ Not started |
| 14 | P2-X | One-line fix so Trading_agent reads the right news folder again | Opus | ☐ Not started |

Target: main steps done by **Sep 9**, buffer to **Sep 12**.

---

## Your call

- **Fix the sister program now?** Trading_agent is generating trade ideas with
  false reasoning *today* because it reads an empty folder. My suggestion: yes —
  it's one line plus a visible "news file found: yes/no" flag on its report,
  done as its own small change so it can't complicate the main repair.
- **Should a stale price block an alert, or just be labelled?** For now we only
  *label* freshness; nothing is suppressed. Blocking could silence real alerts,
  so my suggestion: label first, decide about blocking later once we can see
  real freshness data in the logs.
- **Everything else** (8 open questions in the technical plan) has a
  recommended default already adopted; nothing further needed from you unless
  you want to override one.

## Words to know

- **backtest** = replaying past ideas against what prices actually did, to
  grade how good the system's judgement was.
- **firewall** (here) = a plain-rules safety checker every idea must pass;
  the AI can propose, but only these fixed rules decide.
- **test / "suite green"** = hundreds of small automatic checks; "green" means
  all pass. Phase 2 starts by making them trustworthy (no internet access).
- **contract / schema** = the frozen, written-down shape of a record (what
  fields it has), so every part of the system agrees on it.
- **provenance** = a piece of data's origin story: who reported it, when, and
  what kind of number it is. The heart of phase 2.
