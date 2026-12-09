# Spot AI Lab

New project, separate from the Telegram bot. This is a read-only research
build: it sends no orders, requires no secrets, and does not deploy a service.

Run on Python 3.9 or newer:

    python3 -m unittest -v
    python3 research.py --days 180 --end 2026-12-09

Uses public hourly BTC, ETH and SOL USDT Binance Spot candles. It compares
cash, buying every four-hour window, a rising 50-hour trend rule, 24-hour
momentum, and a logistic model. The first 70% of time trains the model after
purging any overlap with the test period. No threshold is tuned on the test.
Results in the JSON report are on the last 30%. The model weights are included
for reproducibility, not for deployment.

Simulation: fixed four-hour holding period, next-open entries, 2% of
simulated equity allocated per pair, 1,000 USDT starting balance,
10 bps fees and 5 bps slippage per side. Drawdown is based on closed equity
only and can miss worse intratrade drawdown. Prices are public historical
prices, not evidence of achievable Binance DEMO fills. No funding, leverage,
production stops, market depth, or best-strategy claim. Using the same holdout
to select and retest a strategy would contaminate it; validate on fresh
windows across different conditions before wiring any candidate to DEMO.

Source: https://developers.binance.com/en/docs/products/spot/rest-api

The included JSONL files contain the four fields used by this study:
UTC candle open timestamp (ms), open price, close price, and base volume.
To replay the bundled snapshot without the network:

    python3 research.py --days 180 --end 2026-12-09 --candles-dir .

The included report is a historical simulation. The model lost 3.70 USDT
on 94 held-out trades despite a 52.13% win rate. Cash was better. Do not
use these weights to submit orders.

For future daily monitoring, expose a private read-only summary with a
timestamped heartbeat, closed-trade P&L and fees, open exposure, failed
orders, drawdown, and protection status. Keep it separate from the
exchange order credentials and from the existing Telegram bot.

## Second study: six walk-forward windows

Run `python3 walk_forward.py` with the bundled separate snapshot in
`older/`. Each 20-day holdout gets a model trained only on earlier data.
Threshold, features, baselines, and allocation are fixed. The cost stress
keeps decisions identical so it isolates the impact of worse fills.
The included report uses only closed-equity drawdown, not intratrade risk.

The model took only 3 of 2,157 eligible pair/windows and lost 0.09 USDT.
It was not promoted to order execution. Treat this as a rejection of the
current implementation on this test, not proof that no trading strategy
can work. Keep this data separate from any subsequent unexamined test.

## Third study: predict net return on a broader market sample

Run `python3 -m unittest -v` and `python3 net_return.py`. Use the included
`broader/` snapshots. These contain 51,480 chronological public Binance
4-hour candles from six USDT Spot pairs, 2022 through November 2025.
Each pair is weighted at 2% of simulated equity per daily position.
This is a fixed-universe test and does not represent delisted assets or
all markets. It does not model fill depth or intraday drawdown.

Select the ridge penalty on 2023–2024, retrain on pre-2025 outcomes only,
and report January–November 2025 once. Threshold is fixed at predicted
10 bps net return. No retuning on the final test. The model failed both
the validation consistency criterion and the positive holdout criterion,
even when the same trades were revalued before costs. Do not trade it.
The final period is now examined and must not be reused as a fresh test.

## Forward test (local simulation only)

Requires Python 3.9+ and access to public Binance market data. No keys,
authenticated endpoints, or existing bot files.

    python3 -m unittest -v
    python3 forward.py probe --db shadow.sqlite --pairs BTCUSDT ETHUSDT SOLUSDT
    python3 forward.py run --db shadow.sqlite --training broader
    python3 forward.py report --db shadow.sqlite

Run the loop as a foreground process for initial verification. Stop with
Ctrl-C. Keep the same database on restart. This archive does not install
a timer or create a GitHub repository. The report does not need network
or write access. Don't expose the SQLite file or credentials publicly.

The frozen model failed historical validation. This is a shadow
experiment only, with fixed 20 USDT simulated budgets. One evaluation
per symbol at the start of each UTC day (up to five minutes late), using
up to 20 book levels plus a fee/slippage buffer. The 24-hour expiry
is anchored to the daily window. If the process misses an exit, it uses
the next usable snapshot, not a backdated fill. No protective stops are
simulated. Insufficient exit depth leaves the position open and logs
an error. REST snapshots do not certify exchange event time or fills.

The separate SQLite journal keeps decisions, simulated fills and errors.
Raw books are kept for 30 days. The report distinguishes heartbeat from
successful data receipt, and shows closed-equity, not intratrade, drawdown.
The public_book_smoke.json file has static snapshots from the Binance
market-data connector, used as inputs to test ingestion, not as fill data.

Before deployment, verify the public probe on the target machine and
provide a private way to read the report for daily monitoring.

## Market-cycle and strategy comparison

    python3 -m unittest -v
    python3 cycle_research.py

This study uses 13,550 public Binance daily OHLCV candles (July 2018
through November 2025) for BTC, ETH, ADA, XRP and BNB against USDT.
It compares staying in cash, buying every day, a BTC trend regime,
20-day breakouts, pullbacks, ridge regression for net return, and a
small boosted-tree model. A one-time buy-and-hold basket puts 2% in
each of the same five assets with the rest in cash. The daily methods
can trade less often and at lower average exposure; drawdown metrics
are not identical and should not be directly ranked.

Model/rule selection uses 2020 with stressed costs, after training on
earlier data. The selected policy is frozen after training through 2020,
tested on 2021, and then checked unchanged across 2022–November 2025.
Those later dates overlap calendar coverage of earlier research, so
they are cross-era checks, not a claim of entirely fresh project data.
Results assume next UTC-open entries, 24-hour hold, 10 bps fees and
5 bps slippage per side (15 bps slippage in the stress case), and 2%
per active pair. These are simulations with no order-book depth,
stop orders, exchange connectivity, taxes, or actual fills.
No strategy was promoted to DEMO order execution.

## Quarterly retraining and unseen coins

    python3 retraining.py

This compares a model frozen before 2021 with quarterly refits using all
earlier training data or just the previous 365 days. Models are trained
only on BTC, ETH, ADA, XRP and BNB. BCH, LINK and LTC (5,385 additional
daily candles) are held out of training at every date. The comparison
runs from January 2022 through November 2025 in 16 calendar segments,
the last of which is a partial quarter. It keeps the penalty and hurdle
fixed, uses the existing 2% per-pair allocation and next-open 24-hour
simulation, and retains the breakout and cash baselines. Markets can
move together, so these coin tests are not independent market cycles.
The original-pair dates overlap previous studies. The unseen coins were
not used to select a threshold. The model is not approved for execution.

## Side-by-side forward comparison

    python3 compare_forward.py probe
    python3 compare_forward.py run
    python3 compare_forward.py report

Run these from this extracted directory. Probe checks five public books
without simulating entries or exits. Run starts a foreground simulation
only, and report reads its SQLite journal without writing. Each daily
comparison uses the same pair, clock window and reference book for
both arms. The model is fitted to the original five pairs through
November 2025 and frozen during this run. Both arms use the same
20 USDT size, 24-hour expiry, cost assumptions and depth/spread checks.
They are counterfactual simulations, not competing real orders. Use the
same comparison_shadow.sqlite on restart. Changing the strategy code
or training data requires a new comparison journal. No historical fills
are inserted. A missed expiry is processed at the next usable book.

The report separates each arm's P&L after costs, simulated fees, closed
drawdown and trade count, with a shared health check. The coarse review
floor is at least 30 elapsed days and 30 closes per arm. Passing that
floor is not proof of profitability or approval to connect any API.
Independent evaluation should also cover different market conditions
and account for spreads, fill delays and missed days.

The attached book sample came from public Binance venue data and was used
only to verify that the journal accepts realistic structures. Direct
endpoint access must still be verified from the eventual runtime, and no
continuous process or daily reporting schedule is included.

## Read-only readiness screen

    python3 readiness.py

This reads an existing comparison journal without writing to it. It
reports HOLD until there are at least 60 complete UTC test days, 30
closed fills for that arm, at least 95% paired decision coverage, fresh
book receipts and heartbeat, and no overdue or materially late exits.
It revalues the same trades at 10 extra bps slippage per side, then
requires positive stressed net P&L in both halves and a positive lower
diagnostic from seven-day block resampling. The window includes days
with zero fills, not just winning or trading days.

This is a screening tool, not a statistically conclusive profit
forecast. Block resampling does not eliminate serial dependence or
regime shifts. Even REVIEW_FOR_DEMO_ONLY never enables orders; its
output always says orders_allowed: false.
