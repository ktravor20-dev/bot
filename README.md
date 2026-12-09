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

## Manually submit to Spot Demo

Use an HMAC API key created in **Binance Demo**, not the live API page.
Supply it privately on the computer running the bot; never paste it into
chat, source control, or command arguments. The two variables from the
connection check are also used for orders; the key needs Demo Spot trading
permission. After `check-account` works, validate without placing anything:

```sh
python3 demo_orders.py validate-order --symbol BTCUSDT --side BUY --usdt 15 --ref validation-1
```

To intentionally submit one virtual-fund order, use the following only after
checking the pair, side, and amount. The amount is in USDT for both sides;
a SELL uses coins in the Demo account. Binance decides precision, minimum
amount, available balance, and fills. The integration caps the requested
amount at 25 USDT per order and only supports the specified Spot pairs.

```sh
TRADEBOT_DEMO_ORDERS=1 python3 demo_orders.py place-order --submit-demo --symbol BTCUSDT --side BUY --usdt 15 --ref demo-1
python3 demo_orders.py order-status --symbol BTCUSDT --ref demo-1
```

Each intentional order needs a new reference. If a submission times out or
its result is unclear, use **the same reference** with `order-status`.
Do not delete the database, change references, or resend to recover an
uncertain order. An unresolved order blocks further submissions for that
pair. This build has no scheduler, position management, stop-losses, or
automatic strategy wiring. Keep it on Demo; a Demo fill is not evidence
of live performance.

- [Official Binance Demo API documentation](https://github.com/binance/binance-spot-api-docs/blob/master/demo-mode/general-info.md)
- `research/` holds historical experiments and tests, separate from deployment.
  No historical strategy has been promoted to Demo order execution.

## Local dashboard (Mac review)

Run `.venv/bin/python dashboard_server.py` and open
`http://127.0.0.1:8765` on the same Mac. The server listens only on loopback,
requires the local Origin and a per-run token for writes, and never returns
credentials to the browser. Do not expose this local review server to the
internet or deploy it unchanged to the VPS.

The sidebar separates the candlestick market, positions, open orders and order
history, closed trades, account, settings, and events. Market data is polled
from Binance Spot Demo. Positions/P&L reflect only SQLite fills, with FIFO
cost basis; outside trades and transfers are not included. Unrealized figures
use the latest displayed Demo price, not a guaranteed exit fill. Non-USDT/non-base
fees and unavailable basis are marked unknown rather than silently discarded.
There are no exchange-side protective stops on existing manual positions;
take profit and stop loss correctly show **Not set**.

For a local **manual Demo close** review, restart with
`TRADEBOT_DEMO_ORDERS=1 .venv/bin/python dashboard_server.py --allow-demo-close`.
The confirm button sells only the quantity derived from the Tradebot journal,
rounded down to exchange limits. An external order for that pair, insufficient
available coins, a pending submission, or a failed Binance test-order check
will block the close. Dust can remain. Once written to the journal, uncertain
submissions must be reconciled with `demo_orders.py order-status`, not resent.

Automatic trading remains explicitly locked until a strategy and protection
logic pass validation. Live selection is separate and disconnected by default. To opt in to a
read-only Live balance and open-order view, a user may privately create
`.env.live` with mode 600 containing `BINANCE_LIVE_API_KEY` and
`BINANCE_LIVE_API_SECRET` from a read-only Live Spot API key. Never give
that key trading or withdrawal permissions. Live positions, P&L, and
order execution are not wired. Mac review only; no VPS setup.
