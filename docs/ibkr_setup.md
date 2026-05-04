# IBKR Gateway / TWS setup runbook

This page covers everything needed to get the optionsr platform talking to an
Interactive Brokers paper account through the
`optionsr_data.adapters.IBKRAdapter`.

The adapter is a thin wrapper around `ib_async` (the maintained fork of the
unmaintained `ib_insync`). It owns the data-side surface only: connection
lifecycle, account / position snapshots, and contract qualification. Live
order routing belongs to `execution.ibkr_broker`.

## Step 1 — install IB Gateway or TWS

Pick one. Gateway is recommended for headless automation; TWS is recommended
when you also want the trader UI.

* IB Gateway: https://www.interactivebrokers.com/en/trading/ibgateway-stable.php
* Trader Workstation: https://www.interactivebrokers.com/en/trading/tws.php

Both ship with paper-account variants. Use the paper variant unless you have
explicitly decided to go live.

## Step 2 — create a paper account

If you already have a live IBKR account, log into Account Management ->
Settings -> Account Settings -> Paper Trading Account and provision the paper
account. You will get separate paper credentials.

If you do not have an IBKR account at all, sign up at interactivebrokers.com,
finish KYC, then provision a paper account from Account Management.

## Step 3 — enable the API

Once Gateway / TWS is running and logged into the **paper** account:

1. Open Configuration -> API -> Settings.
2. Turn on `Enable ActiveX and Socket Clients`.
3. Turn off `Read-Only API` (we do not need order placement here, but the
   adapter's contract-qualify and account snapshots need read access).
4. Set `Master API client ID` to a free integer (e.g. 0). The adapter uses
   `IBKR_CLIENT_ID` (defaults to 1) for its own client connection.
5. Under `Trusted IP Addresses`, add `127.0.0.1` if you are running the agent
   on the same host. Add the agent's IP if you are running it elsewhere.
6. Under `Socket Port`, confirm:
   * Gateway paper: `4002`
   * Gateway live: `4001`
   * TWS paper: `7497`
   * TWS live: `7496`

Click `Apply` and `OK`.

## Step 4 — environment variables

| Variable | Default | Notes |
| --- | --- | --- |
| `IBKR_HOST` | `127.0.0.1` | IP or hostname of Gateway / TWS |
| `IBKR_PORT` | `4002` | Paper Gateway by default |
| `IBKR_CLIENT_ID` | `1` | Pick any free integer |
| `IBKR_ACCOUNT` | _(unset)_ | Paper account ID, e.g. `DU1234567` |
| `IBKR_PAPER` | `true` | Set to `false` only if you really mean live |

`IBKR_PAPER` defaults to `true` so an unset env file cannot accidentally
point the adapter at a live account.

## Step 5 — connect from Python

```python
import asyncio
from optionsr_data.adapters import IBKRAdapter
from optionsr_data.adapters.ibkr_adapter import IBKRConnectionConfig

async def main() -> None:
    adapter = IBKRAdapter(IBKRConnectionConfig.from_env())
    await adapter.connect()
    try:
        summary = await adapter.get_account_summary()
        print(summary)
        positions = await adapter.get_positions()
        print(positions)
    finally:
        await adapter.disconnect()

asyncio.run(main())
