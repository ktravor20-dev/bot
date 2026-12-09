# Tradebot

Separate Binance **Spot Demo** project. No live endpoint, no Futures, and no
automatic trading. Manual Demo order submission requires explicit opt-in. The older Telegram bot is not part of this
repository.

## Run on a Mac or Linux

Python 3.9+. Use the project's virtual environment so Python can load the
pinned certifi CA bundle. All Demo API calls use HTTPS with TLS 1.2 or later
and verify both the certificate chain and hostname. Do not disable certificate
verification to work around a failed probe.

```sh
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
python3 tradebot.py init
python3 tradebot.py status
python3 -m unittest -v
python3 -m unittest discover -s research
```

SQLite creates `data/tradebot.sqlite3` if it doesn't exist. The database keeps
events, signals, orders and fills. Older test or lab
trades are not imported. The database, credentials, and local research datasets
are not tracked by Git. Keep the database on persistent storage; use the
SQLite backup API for backups while the bot is running.

## Verify Binance Spot Demo

`python3 tradebot.py probe` checks public Demo connectivity without keys.
Copy `.env.example` to `.env` if needed, run `chmod 600 .env`, and
fill in both Demo values after the equals signs. Tradebot reads the project
file without executing it. A complete pair of shell environment variables
takes precedence; a partial pair is rejected. The file is ignored by Git.
Never put credentials in the example file or share the real file.

Run `python3 tradebot.py check-account` to verify the signed connection.
It does not print balances or log credentials. Do not use live keys.

## Protected Spot Demo entries

New Tradebot buys cannot use the unprotected market-order route. Each new
entry uses one linked OTOCO list on Binance Spot Demo: an immediate (fill-or-kill)
limit buy, a take-profit limit sell and a stop-loss market sell. If the entry
does not fill completely, the order is intended to expire rather than leave
a partially protected buy. Binance activates the two exits only after it
fully fills the entry. The working limit price is used to compute the demo
defaults: 1.5% below for the stop and 3% above for the target. These are test
parameters, not a validated strategy. A stop trigger does not guarantee the
execution price. Fee reserves and Binance quantity steps may leave dust.

Preview the bracket without submitting it:

```sh
.venv/bin/python protection.py preview --symbol ETHUSDT --usdt 15 --ref preview-1
```

The preview uses Binance's non-executing entry test and real symbol filters.
It does not prove Binance will accept or activate the whole linked list.
If you intentionally submit a virtual-fund entry, use a fresh reference:

```sh
TRADEBOT_DEMO_ORDERS=1 .venv/bin/python protection.py place --submit-demo --symbol ETHUSDT --usdt 15 --ref demo-1
.venv/bin/python protection.py sync --ref demo-1
```

If anything times out, **do not resend**, and check that same reference.
The local intent is written before exchange submission. The dashboard reports
TP/SL only on confirmed active protection, and the local dashboard refreshes all legs in the background. A delayed check
keeps the last confirmed prices labeled as such and retries automatically. For a protected manual close, Tradebot confirms both exits and uses Binance
Demo's stop-on-failure cancel-and-replace to request one market sell of the
covered quantity. The browser asks for explicit confirmation first. If Binance
cancels the exits but rejects the sell, the position may remain open without
protection; the dashboard flags that outcome. Never repeat an unconfirmed close. The initial
unprotected BTC smoke-test position is unchanged. Do not assume a bracket is
active just because its entry was filled: check for **ACTIVE** or investigate
the warning. Automatic strategy entries start off and require the separate Settings opt-in.

- [Official Binance Demo API documentation](https://github.com/binance/binance-spot-api-docs/blob/master/demo-mode/general-info.md)
- `research/` holds historical experiments and tests, separate from deployment.
  No historical strategy has been promoted to Demo order execution.

## Local dashboard (Mac review)

Run `.venv/bin/python dashboard_server.py` and open
`http://127.0.0.1:8765` on the same Mac. The server listens only on loopback,
requires the local Origin and a per-run token for writes, and never returns
credentials to the browser. Do not expose this local review server to the
internet or deploy it unchanged to the VPS.

Each sidebar item has its own URL/page: Market, Positions, Orders, Closed Trades,
Account, Settings, and Events. The navigation works with reloads and Back. Market data is polled
from Binance Spot Demo. Positions/P&L reflect only SQLite fills, with FIFO
cost basis; outside trades and transfers are not included. Unrealized figures
use the latest displayed Demo price, not a guaranteed exit fill. Non-USDT/non-base
fees and unavailable basis are marked unknown rather than silently discarded.
The older manual smoke-test position has no attached exits; its take profit
and stop loss still show **Not set**. New protected entries use the flow above.

For a local **manual Demo close** review, restart with
`TRADEBOT_DEMO_ORDERS=1 .venv/bin/python dashboard_server.py --allow-demo-close`.
The confirm button sells only the quantity derived from the Tradebot journal,
rounded down to exchange limits. An external order for that pair, insufficient
available coins, a pending submission, or a failed Binance test-order check
will block the close. Dust can remain. Once written to the journal, uncertain
submissions must be reconciled with `demo_orders.py order-status`, not resent.

For local execution controls, start the dashboard with:

```sh
TRADEBOT_DEMO_ORDERS=1 .venv/bin/python dashboard_server.py --allow-demo-close --allow-demo-auto
```

Automatic execution starts **Off** by default on restart; an explicit
`--remember-demo-auto` service boot restores the latest user toggle. It cannot
turn on until a real virtual-fund Demo order has been reconciled with both exits
active. The Settings switch then requires an explicit confirmation. The only
strategy offered is an experimental 20-bar breakout above a rising
50-bar average, on completed hourly candles across BTCUSDT, ETHUSDT,
SOLUSDT, ADAUSDT, XRPUSDT, and BNBUSDT. It can attempt one entry per pair
per fresh hourly close, with no stacking and at most three Tradebot
positions or pending pairs. This hourly trial is not a validated strategy.
Every protected buy, manual or automatic, is also limited to 2% of the
available (not locked) Demo USDT balance and never exceeds its requested
budget or 25 USDT. The automatic trial has a separate 15 USDT ceiling.
Preview may size down; placement rechecks the balance before any entry and
rejects a budget below Binance's order or protective-leg minimums. The worker
pauses on unexpected errors; unresolved protection blocks new entries. Turning
it off leaves existing exchange-side exits intact. It does not run after the
local dashboard process stops. Live selection is separate and disconnected by default. To opt in to a
read-only Live balance and open-order view, a user may privately create
`.env.live` with mode 600 containing `BINANCE_LIVE_API_KEY` and
`BINANCE_LIVE_API_SECRET` from a read-only Live Spot API key. Never give
that key trading or withdrawal permissions. Live positions, P&L, and
order execution are not wired. Mac review only; no VPS setup.


The Events page shows trade activity only: exchange-confirmed fills, manual
closes, order acceptance/rejection/expiry, protection changes, and automatic
execution changes. It takes trade timestamps from the exchange fills and
labels older order timestamps as journal times when an exchange update time
was not saved. Quotes stay on Market and Positions. The dashboard confirms
whether an action succeeded, failed, is waiting, or remains unconfirmed.

While the local dashboard runs, it checks outstanding orders read-only even
when automatic entries are off. Binance-side exits do not depend on this view.

A BTC leftover below Binance's quantity minimum can be combined with BTC
already free in the Spot Demo account. Positions previews the smallest
combined sell against the Binance rules and shows how much additional BTC
would be included. It never buys, deposits or transfers funds; the combined
sell requires explicit confirmation of its maximum quantity. Any P&L shown
for a combined exit is only for the Tradebot-tracked part.


## ETH entry comparison and planned loss

The new-buy path estimates loss at its stop using the full planned quantity
and a 40-basis-point round-trip cost buffer. If that estimate exceeds
1 virtual USDT, sizing is reduced before order validation; the submission
path also rejects any over-budget plan. The 2% free-USDT cap, 25 USDT hard
cap, and 15 USDT automatic-trial ceiling still apply. A gap through the
stop, missed fill, or higher costs can exceed the estimate.

Reproduce the historical comparison with:
`python3 evaluate_breakout.py data/eth_daily_tradebot_comparison.json`.
It accepts complete UTC ETHUSDT daily candles in Binance kline-array format.
Both variants use next-open entries, identical 1.5% stops, 3% targets and
allocation constraints. It applies fees/slippage, resolves same-bar
stop/target ambiguity in favor of the stop, and models gaps at the open.
It does not replay fills from the order book. The saved public data and
JSON result are excluded from Git.

On the 2026 sample through Dec 8, the plain breakout lost 2.51 USDT and the
rising-50-day-average filter lost 1.09 after base costs, on separate simulated
1,000 USDT books. The filter closed 17 trades vs. 25 for the baseline and
lost 2.52 under cost stress. Sitting out beat both in that window. Results
are historical and some dates overlap earlier research. The candidate filter
was not enabled, the existing experimental strategy was not promoted, and the
comparison does not alter any open trade.


## Six-pair scanner and Linux service

The public Binance Spot Demo WebSocket streams bid and ask updates for six
pairs continuously, whether execution is enabled or not. The scanner checks
only completed hourly candles for entries. Quotes must be fresh and spreads
within the trial limit at placement; no price tick alone places a trade.
Sells are exchange-side take-profit/stop-loss orders or confirmed user
closes. Spot does not open shorts or sell unrelated holdings.

`deploy/tradebot-demo.service` is a Linux systemd template. Install with a
dedicated `tradebot` user and checkout at `/srv/tradebot`, install
`requirements.txt` in that checkout's virtual environment, create its
writable `data/` directory and a private Demo-only `.env` (mode 600).
The local HTTP control plane listens only on 127.0.0.1, so access it through
an authenticated SSH tunnel. Do not expose it directly to the internet.
Transfer the SQLite journal safely, not a database file from a running
process; run only one executor per Demo account and disable the Mac copy
before switching hosts. No VPS deployment is performed by these files.

## Optional private Tailscale HTTPS dashboard

Keep the app bound to loopback. In the systemd unit configuration set both
`TRADEBOT_TAILSCALE_ORIGIN=https://<server>.<tailnet>.ts.net` (including
a custom HTTPS port if used) and `TRADEBOT_TAILSCALE_LOGIN=<owner login>`.
Do not commit actual user identifiers or credentials. Tailscale Serve is
the trusted local reverse proxy. It strips incoming identity headers and
asserts the signed-in user. Tradebot accepts only this user, the configured
HTTPS origin, and the existing same-origin and CSRF requirements. Public
Funnel requests are refused. Local SSH forwarding still works.

Inspect `tailscale serve status` before switching a route. To replace only
an existing root HTTPS proxy without deleting the old service or data, point
that Serve route at Tradebot's loopback port after verifying the running
checkout. Do not use `tailscale serve reset` or `tailscale funnel`.
