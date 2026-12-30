# AGENTS.md

Guidance for coding agents working in the `jgravity73/stocks` repository.

## Directory Scoping

- **Ignore `wash_sale/` by default:** Do **not** read, modify, or invoke anything in `wash_sale/` (`SKILL.md`, `trades.csv`, `wash_sale.py`) during unrelated tasks. Only open `wash_sale/SKILL.md` and run `wash_sale/wash_sale.py` when the user **explicitly** asks to use the wash sale skill or check/log a trade for wash sales.

## Data-Pulling Strategy

Use a **hybrid two-source architecture** (normalizing both sources into a single schema such as `symbol`, `timestamp_utc`, `open`, `high`, `low`, `close`, `volume`, `source`, `feed`):

1. **Primary price & historical data — Alpaca Market Data API (`https://data.alpaca.markets/v2`)**
   - Official, versioned REST API with fast latency (~33ms median observed) and multi-symbol batch endpoints.
   - **Historical depth (free Basic plan):** 10+ years of `1Min`–`1Day` bars verified back to `2016-01-04` using `feed=sip`.
   - **Feed rules on the free Basic plan:**
     - Use `feed=sip` (full consolidated tape across all US exchanges) for any historical data older than 15 minutes (daily indicators, intraday history, backtesting).
     - Use `feed=iex` for live / newest 15-minute data (covers ~2.5–5% of US market volume; thinner tickers may have missing bars or narrower highs/lows).
   - **Rate limit:** Continuous token bucket of **200 tokens**, refilling at **200 req/min (~3.33 req/sec)**. Always check `X-Ratelimit-Limit`, `X-Ratelimit-Remaining`, and `X-Ratelimit-Reset` headers, back off on HTTP `429`, and prefer multi-symbol batch endpoints.
   - **Backtesting:** Alpaca does **not** have a hosted backtest API endpoint. Pull historical bars from `data.alpaca.markets` and run backtests locally in Python (e.g., `pandas`), optionally forward-testing live in Paper Trading (`paper-api.alpaca.markets`).

2. **Secondary metadata & fallback — `yfinance` (Yahoo Finance)**
   - Free, no API key required. Use for data Alpaca's free tier does not provide: **dividends, stock splits, earnings dates, and fundamentals/ratios**.
   - Unofficial endpoint with undisclosed dynamic throttling (`YFRateLimitError` / HTTP `429`). Keep requests deduplicated, cached, and retry failed tickers individually—multithreaded `yf.download()` batches can occasionally drop valid tickers with a misleading `possibly delisted` message (observed on `T`).
   - Intraday retention is limited (`1m`: 30 days, `2m–90m`: 60 days, `1h`: 730 days), so use Alpaca whenever deep intraday history is needed.

## Merging & Reliability Rules

- **Deduplicate tickers at the fetch layer** (e.g., `AFL`, `VZ`, `MU` may appear multiple times to represent separate tax lots). Keep individual lots intact in portfolio data, never in API requests.
- **Normalize time zones:** Alpaca returns **UTC**; `yfinance` returns **US/Eastern**. Convert timestamps to a consistent timezone (`UTC` for storage, `America/Los_Angeles` / `America/New_York` for display and session filtering).
- **Align price adjustments:** Ensure both sources use matching split/dividend adjustments (`adjustment=split` or `all` on Alpaca; `auto_adjust=True` default on `yfinance`) so there are no jumps at merge boundaries.
- **Do not mix volumes across feeds:** Never combine real-time IEX volume with consolidated SIP / Yahoo volume in the same volume-based indicator.
- **Tag rows & set precedence:** Track `source` (and `feed`) on every row; prefer the primary source when timestamps overlap.
- **Local caching:** Cache historical bars locally (CSV/Parquet/SQLite) so you only fetch incremental updates instead of re-downloading full history.
- **Freshness checks:** Flag tickers whose most recent bar is stale (both Alpaca and `yfinance` reported `ROKU` as empty/stale after `2026-11-06`).
- **Keep portfolio data & secrets out of git:** Never commit API keys, share quantities, dollar amounts/prices, or personal holdings/tax-lot files. *(Exception: `wash_sale/trades.csv` is intentionally tracked in git because it contains only trade dates, buy/sell actions, tickers, gain/loss flags, owners, and account types — never share counts or dollar values.)*

## Alpaca Environment Variables

Use **these raw environment variables** for authenticating with Alpaca:

- `ALPACA_KEY_ID` — Paper Trading API Key ID (starts with `PK...`)
- `ALPACA_SECRET_KEY` — Paper Trading API Secret Key

Send them as HTTP headers:
- `APCA-API-KEY-ID: $ALPACA_KEY_ID`
- `APCA-API-SECRET-KEY: $ALPACA_SECRET_KEY`

Endpoints sharing this Paper Trading key pair:
- **Market Data API:** `https://data.alpaca.markets/v2`
- **Paper Trading API:** `https://paper-api.alpaca.markets/v2`

### Ignored / Broken Environment Variables

**Do NOT use:**
- `APCA_API_KEY_ID`
- `APCA_API_SECRET_KEY`

These two entries exist in the environment as `Bearer`-style network secrets (`Global`), which do not inject into Alpaca's custom `APCA-API-KEY-ID` / `APCA-API-SECRET-KEY` headers and consistently fail with **`401 Authorization Required`**. Always read `ALPACA_KEY_ID` and `ALPACA_SECRET_KEY` instead.
