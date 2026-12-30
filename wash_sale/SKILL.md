---
name: wash-sale
description: >-
  Checks proposed stock and ETF trades for U.S. wash-sale risks (61-day window,
  spouse accounts, retirement/IRA warnings, monthly GOOG acquisitions, and
  substantially-identical security groups) and logs confirmed trades to
  wash_sale/trades.csv. Manual invocation only — do not auto-trigger unless the
  user explicitly asks for the wash sale skill.
disable-model-invocation: true
---

# Wash Sale Checker & Trade Log Skill

Use this skill **only** when the user explicitly invokes the wash sale skill or asks to check/log a trade for wash sales.

All files live flat inside `wash_sale/`:
- `wash_sale/SKILL.md` — Single source of truth for rules, equivalence groups, recurring acquisitions, and workflow.
- `wash_sale/trades.csv` — Git-tracked trade log (trade date, buy/sell, ticker, loss/gain, owner, account type, short non-sensitive note; **never** share quantities, dollar amounts, prices, or account numbers).
- `wash_sale/wash_sale.py` — Deterministic checker and logger that parses the rules block below directly from this file.

## Workflow

### 1. When the User Plans a Trade (Check Only — Do Not Log)
1. Gather (or ask if missing):
   - **Action:** `BUY` or `SELL`
   - **Ticker** (e.g., `VOO`, `MU`, `GOOG`)
   - **Result** (required for `SELL`: `loss`, `gain`, or `even`)
   - **Owner:** `me` or `spouse` (default `me`)
   - **Account type:** `taxable`, `ira`, `roth_ira`, or `401k` (default `taxable`)
   - **Trade date:** `YYYY-MM-DD` (default today — always use **trade date**, not settlement date)
2. Run the checker (read-only):
   ```bash
   python3 wash_sale/wash_sale.py check \
     --action BUY|SELL \
     --ticker <TICKER> \
     [--result loss|gain|even] \
     [--owner me|spouse] \
     [--account taxable|ira|roth_ira|401k] \
     [--date YYYY-MM-DD]
   ```
3. Present a **concise Pre-Trade Summary** to the user following these exact formatting rules:
   - **Verdict:** `CLEAR`, `WARNING`, `WASH SALE RISK`, or `CRITICAL — PERMANENT LOSS`.
   - **Window scan (1 concise bullet):** e.g. *"Scanned -30d to +30d (`<start>`–`<end>`) across all accounts: no `BUY` of `<TICKER>` found."* (or `no SELL at a loss`, or list conflicts if found).
   - **Group / ETF check (1 concise bullet):** For standalone stocks, simply say *"Standalone equity; does not conflict with broad ETFs."* For grouped tickers, list the group and peers checked.
   - **Account assumption (1 concise bullet):** Always assume `taxable` if unspecified:
     - For `SELL` at a loss: *"Assuming this transaction is in a taxable account (tell me if this is in a retirement account, because losing sales in retirement accounts do not trigger wash sales)."*
     - For `BUY`: *"Assuming this transaction is in a taxable account (tell me if this is in a retirement account, because buying in an IRA/Roth IRA within 30 days of a taxable loss permanently forfeits the loss)."*
     - Only show the full retirement loss-sale `WARNING` when the trade is actually in a retirement account (`ira`, `roth_ira`, `401k`) or conflicts with a logged retirement trade.
   - **Omit non-problems:** Do **not** mention recurring acquisitions (`GOOG` monthly) or standing assumptions (`DRIP disabled`, no partial sales) unless they actually trigger a conflict/problem.
   - **Trust the log:** Do **not** ask the user to confirm whether there are unlogged trades — the user logs all trades in `wash_sale/trades.csv`.
   - **Forward 30-day lockout warning:** Always include the exact tickers/group locked out and the first safe date (`trade_date + 31 days`).
4. **Do NOT append to `wash_sale/trades.csv`** until the user explicitly confirms they executed the trade (or asks to log it).

### 2. When the User Confirms an Executed Trade (Log)
Run:
```bash
python3 wash_sale/wash_sale.py log \
  --action BUY|SELL \
  --ticker <TICKER> \
  [--result loss|gain|even] \
  [--owner me|spouse] \
  [--account taxable|ira|roth_ira|401k] \
  [--date YYYY-MM-DD] \
  [--notes "<optional short non-sensitive note>"]
```
- **Privacy rule:** Never pass share counts, prices, proceeds, dollar amounts (`$`), or account numbers in `--notes` or `trades.csv`.

### 3. When the User Asks What Is Currently Locked Out
Run:
```bash
python3 wash_sale/wash_sale.py status [--date YYYY-MM-DD]
```

## Standing Rules & Policy Notes

- **Goal:** Avoid wash sales completely (conservative ticker/group-level blocking; partial-sale math is intentionally ignored).
- **Household scope:** Every check scans **both `me` and `spouse`** across **all account types** (`taxable`, `ira`, `roth_ira`, `401k`), because cross-spouse and taxable-to-IRA trades trigger IRC § 1091 wash sales (Rev. Rul. 2008-5).
- **DRIP:** Always disabled for both `me` and `spouse`.
- **Monthly `GOOG` acquisition:** `me` acquires `GOOG` shares every month. Any loss sale of `GOOG`, `GOOGL`, `GOOGM`, `GOOGN`, or active single-stock long/income Alphabet ETFs is continuously at wash-sale risk unless a verified ≥31-day gap exists on **both** sides of the sale date. Diversified index ETFs (`VOO`, `SPY`, `QQQ`, `VGT`) are **not** substantially identical to `GOOG` (`VGT` holds 0% Alphabet).
- **Retirement loss sales:** Although selling at a loss inside a standard (non-UBTI, non-disqualified) Traditional IRA or Roth IRA does not normally trigger IRC § 1091, **always emit a WARNING** when the user plans to sell at a loss in a retirement account (and surface a caution if buying within 30 days of a logged retirement loss sale).
- **Permanent-loss IRA trap (Rev. Rul. 2008-5):** Selling at a loss in a `taxable` account and buying a substantially-identical security in an `ira` or `roth_ira` within ±30 days **permanently forfeits** the tax loss with no basis adjustment.
- **Inverse ETF nuance (`GGLS`):** `GGLS` (-1x inverse Alphabet ETF) gives short exposure, not long replacement exposure; it is excluded from long wash-sale triggers (relevant only to short sales under § 1091(e) or straddles under § 1092).
- **Meta Class C watch:** Meta's proposed publicly listed Class C stock is paused pending April 2027 Delaware Chancery litigation; re-audit the `meta` group if it launches.

## Machine-Readable Rules & Equivalence Groups

`wash_sale.py` parses the JSON block between the markers below directly as its single source of truth. Edit this block to update equivalence groups, aliases, or recurring acquisitions.

<!-- wash-sale-rules:start -->
```json
{
  "window_days": 30,
  "drip_enabled": {
    "me": false,
    "spouse": false
  },
  "warn_on_retirement_loss_sale": true,
  "ticker_aliases": {
    "HEI-A": "HEI.A",
    "HEI/A": "HEI.A",
    "SPLG": "SPYM"
  },
  "delisted_notes": {
    "ROKU": "Delisted 2026-11-06 after acquisition by Fox Corp. (converted to $95.30 cash + 0.9799 FOXA per share). Track post-merger shares under FOXA (Fox group: FOXA, FOX)."
  },
  "recurring_acquisitions": [
    {
      "ticker": "GOOG",
      "frequency": "monthly",
      "owner": "me",
      "account_type": "taxable",
      "note": "Monthly GOOG acquisition — selling GOOG or any substantially-identical Alphabet security at a loss is continuously within ±30 days of an acquisition unless a verified ≥31-day gap exists on both sides."
    }
  ],
  "equivalence_groups": [
    {
      "id": "sp500",
      "name": "S&P 500 Index",
      "tickers": [
        "VOO",
        "SPY",
        "IVV",
        "SPYM",
        "VFIAX",
        "VFINX",
        "VFFSX",
        "VINIX",
        "VIIIX",
        "FXAIX",
        "SWPPX",
        "WFSPX",
        "BSPAX",
        "PREIX"
      ],
      "caution_tickers": [
        "XDIV"
      ],
      "reason": "Track the exact same S&P 500 Index (VOO/VFIAX/VFINX/VFFSX are share classes of the same Vanguard fund; SPYM replaced SPLG on 2025-10-31; XDIV is a cautionary fund-of-S&P-500-ETFs)."
    },
    {
      "id": "nasdaq100",
      "name": "Nasdaq-100 Index",
      "tickers": [
        "QQQ",
        "QQQM",
        "QNDX",
        "IQQ",
        "USNQX",
        "NASDX",
        "RYOCX"
      ],
      "caution_tickers": [],
      "reason": "Track the exact same Nasdaq-100 Index (QNDX and IQQ launched in June/July 2026)."
    },
    {
      "id": "msci_us_imi_it_25_50",
      "name": "MSCI US IMI Information Technology 25/50 Index",
      "tickers": [
        "VGT",
        "FTEC",
        "VITAX"
      ],
      "caution_tickers": [],
      "reason": "Track the exact same MSCI US IMI Information Technology 25/50 Index (VGT and VITAX are share classes of the same Vanguard fund)."
    },
    {
      "id": "alphabet",
      "name": "Alphabet Inc. (Common Classes, Mandatory Convertibles, Single-Stock Long/Income ETFs)",
      "tickers": [
        "GOOG",
        "GOOGL",
        "GOOGM",
        "GOOGN",
        "GGLL",
        "GOOX",
        "GOU",
        "GOOL",
        "GOGL",
        "GOOY",
        "GOOW",
        "GOOP",
        "GOIB",
        "XVGL"
      ],
      "caution_tickers": [],
      "reason": "Dual-class Alphabet equity (GOOG/GOOGL), June 2026 mandatory convertible preferreds (GOOGM/GOOGN), and active US single-stock long/option-income Alphabet ETFs. Diversified ETFs (VOO, SPY, QQQ, VGT) are excluded."
    },
    {
      "id": "heico",
      "name": "HEICO Corp. (Dual Share Classes)",
      "tickers": [
        "HEI",
        "HEI.A"
      ],
      "caution_tickers": [],
      "reason": "Two publicly traded common stock share classes of HEICO Corp."
    },
    {
      "id": "fox",
      "name": "Fox Corp. (Dual Share Classes; Post-ROKU Merger)",
      "tickers": [
        "FOXA",
        "FOX"
      ],
      "caution_tickers": [],
      "reason": "Two publicly traded common stock share classes of Fox Corp. (ROKU merged into Fox on 2026-11-06)."
    },
    {
      "id": "meta",
      "name": "Meta Platforms (Common + Mandatory Convertible Preferred)",
      "tickers": [
        "META",
        "METAM"
      ],
      "caution_tickers": [],
      "reason": "META Class A common stock and METAM Series A mandatory convertible preferred depositary shares (Oct 2026)."
    },
    {
      "id": "smci",
      "name": "Super Micro Computer (Common + Mandatory Convertible Preferred)",
      "tickers": [
        "SMCI",
        "SMCIP"
      ],
      "caution_tickers": [],
      "reason": "SMCI common stock and SMCIP Series A mandatory convertible preferred depositary shares (June 2026)."
    },
    {
      "id": "soun",
      "name": "SoundHound AI (Common + Public Warrants)",
      "tickers": [
        "SOUN",
        "SOUNW"
      ],
      "caution_tickers": [],
      "reason": "SOUN Class A common stock and SOUNW publicly traded warrants exercisable 1:1 for SOUN (explicit IRC § 1091(a) trigger)."
    }
  ]
}
```
<!-- wash-sale-rules:end -->
