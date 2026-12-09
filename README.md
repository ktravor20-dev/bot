# Tradebot

Separate Binance **Spot Demo** project. No live endpoint, no Futures, and no
order submission in this build. The older Telegram bot is not part of this
repository.

## Run on a Mac or Linux

Python 3.9+; no third-party packages are needed.

```sh
python3 tradebot.py init
python3 tradebot.py status
python3 -m unittest -v
python3 -m unittest discover -s research
```

SQLite creates `data/tradebot.sqlite3` if it doesn't exist. The database keeps
events and has tables ready for signals, orders and fills. Older test or lab
trades are not imported. The database, credentials, and local research datasets
are not tracked by Git. Keep the database on persistent storage; use the
SQLite backup API for backups while the bot is running.

## Verify Binance Spot Demo

`python3 tradebot.py probe` checks public Demo connectivity without keys.
On the intended deployment host, set `BINANCE_DEMO_API_KEY` and
`BINANCE_DEMO_API_SECRET` in a private environment and run
`python3 tradebot.py check-account`. This only verifies a signed account
request; it never prints balances or logs credentials. Do not use a live key.

- [Official Binance Demo API documentation](https://github.com/binance/binance-spot-api-docs/blob/master/demo-mode/general-info.md)
- `research/` holds historical experiments and tests, separate from deployment.
  No historical strategy has been promoted to Demo order execution.
