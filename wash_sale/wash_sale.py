#!/usr/bin/env python3
"""Wash-sale pre-trade checker and trade logger.

Reads standing rules, recurring acquisitions, and substantially-identical
security groups directly from wash_sale/SKILL.md (single source of truth)
and reads/writes git-tracked trade records in wash_sale/trades.csv.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import re
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SKILL_FILE = HERE / "SKILL.md"
TRADES_FILE = HERE / "trades.csv"

CSV_COLUMNS = ["date", "action", "ticker", "result", "owner", "account_type", "notes"]
VALID_ACTIONS = ("BUY", "SELL")
VALID_RESULTS = ("loss", "gain", "even")
VALID_OWNERS = ("me", "spouse")
VALID_ACCOUNTS = ("taxable", "ira", "roth_ira", "401k")
IRA_ACCOUNTS = {"ira", "roth_ira"}
RETIREMENT_ACCOUNTS = {"ira", "roth_ira", "401k"}

RULES_START = "<!-- wash-sale-rules:start -->"
RULES_END = "<!-- wash-sale-rules:end -->"


def load_rules(skill_path: Path = SKILL_FILE) -> dict[str, Any]:
    """Extract and parse the JSON rules block from SKILL.md."""
    text = skill_path.read_text(encoding="utf-8")
    start_idx = text.find(RULES_START)
    end_idx = text.find(RULES_END)
    if start_idx == -1 or end_idx == -1 or end_idx <= start_idx:
        raise ValueError(f"Could not find rules markers in {skill_path}")
    block = text[start_idx + len(RULES_START) : end_idx]
    match = re.search(r"```json\s*(\{.*?\})\s*```", block, re.DOTALL)
    if not match:
        raise ValueError(f"Could not find fenced ```json block between rules markers in {skill_path}")
    return json.loads(match.group(1))


def normalize_ticker(raw: str, rules: dict[str, Any]) -> tuple[str, str | None]:
    """Normalize ticker casing/whitespace and apply configured aliases."""
    cleaned = raw.strip().upper()
    if not cleaned:
        raise ValueError("Ticker cannot be empty.")
    aliases = {k.upper(): v.upper() for k, v in rules.get("ticker_aliases", {}).items()}
    if cleaned in aliases:
        mapped = aliases[cleaned]
        return mapped, f"Mapped alias {cleaned} -> {mapped}"
    return cleaned, None


def parse_date(raw: str | None) -> dt.date:
    """Parse YYYY-MM-DD or default to today's local date."""
    if not raw:
        return dt.date.today()
    try:
        return dt.date.fromisoformat(raw.strip())
    except ValueError as exc:
        raise ValueError(f"Invalid date '{raw}'. Use YYYY-MM-DD.") from exc


def find_group(ticker: str, rules: dict[str, Any]) -> tuple[dict[str, Any] | None, bool]:
    """Return (group_dict, is_caution_ticker) for a normalized ticker."""
    for group in rules.get("equivalence_groups", []):
        core = [t.upper() for t in group.get("tickers", [])]
        caution = [t.upper() for t in group.get("caution_tickers", [])]
        if ticker in core:
            return group, False
        if ticker in caution:
            return group, True
    return None, False


def group_member_sets(ticker: str, group: dict[str, Any] | None) -> tuple[set[str], set[str]]:
    """Return (core_tickers, caution_tickers) to match against."""
    if group is None:
        return {ticker}, set()
    core = {t.upper() for t in group.get("tickers", [])}
    caution = {t.upper() for t in group.get("caution_tickers", [])}
    return core, caution


def load_trades(trades_path: Path, rules: dict[str, Any]) -> list[dict[str, Any]]:
    """Load and normalize trades from trades.csv."""
    if not trades_path.exists():
        return []
    rows: list[dict[str, Any]] = []
    with trades_path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        for idx, row in enumerate(reader, start=2):
            if not any((v or "").strip() for v in row.values()):
                continue
            trade_date = parse_date(row["date"])
            action = row["action"].strip().upper()
            if action not in VALID_ACTIONS:
                raise ValueError(f"{trades_path}:{idx}: invalid action '{action}'")
            ticker, _ = normalize_ticker(row["ticker"], rules)
            result = (row.get("result") or "").strip().lower()
            if action == "SELL" and result not in VALID_RESULTS:
                raise ValueError(f"{trades_path}:{idx}: SELL row must have result in {VALID_RESULTS}, got '{result}'")
            if action == "BUY" and result:
                raise ValueError(f"{trades_path}:{idx}: BUY row should have blank result, got '{result}'")
            owner = (row.get("owner") or "me").strip().lower()
            if owner not in VALID_OWNERS:
                raise ValueError(f"{trades_path}:{idx}: invalid owner '{owner}'")
            account_type = (row.get("account_type") or "taxable").strip().lower()
            if account_type not in VALID_ACCOUNTS:
                raise ValueError(f"{trades_path}:{idx}: invalid account_type '{account_type}'")
            rows.append(
                {
                    "line": idx,
                    "date": trade_date,
                    "action": action,
                    "ticker": ticker,
                    "raw_ticker": row["ticker"].strip().upper(),
                    "result": result,
                    "owner": owner,
                    "account_type": account_type,
                    "notes": (row.get("notes") or "").strip(),
                }
            )
    return rows


def format_peers(ticker: str, group: dict[str, Any] | None) -> str:
    """Format peer tickers for display."""
    if group is None:
        return "None (standalone security)"
    core = [t for t in group.get("tickers", []) if t.upper() != ticker]
    caution = [t for t in group.get("caution_tickers", []) if t.upper() != ticker]
    parts = []
    if core:
        parts.append(", ".join(core))
    if caution:
        parts.append(f"caution: {', '.join(caution)}")
    return "; ".join(parts) if parts else "None"


def matching_recurring(
    ticker: str,
    group: dict[str, Any] | None,
    rules: dict[str, Any],
) -> list[dict[str, Any]]:
    """Return recurring acquisitions that match ticker or its equivalence group."""
    core, caution = group_member_sets(ticker, group)
    all_members = core | caution
    matches = []
    for rec in rules.get("recurring_acquisitions", []):
        rec_ticker, _ = normalize_ticker(rec["ticker"], rules)
        if rec_ticker in all_members:
            matches.append(rec)
    return matches


def evaluate_trade(
    action: str,
    raw_ticker: str,
    result: str | None,
    owner: str,
    account_type: str,
    trade_date: dt.date,
    rules: dict[str, Any],
    trades: list[dict[str, Any]],
) -> dict[str, Any]:
    """Evaluate a proposed trade for wash-sale risks and warnings."""
    action = action.strip().upper()
    if action not in VALID_ACTIONS:
        raise ValueError(f"Invalid action '{action}'. Must be one of {VALID_ACTIONS}.")
    owner = owner.strip().lower()
    if owner not in VALID_OWNERS:
        raise ValueError(f"Invalid owner '{owner}'. Must be one of {VALID_OWNERS}.")
    account_type = account_type.strip().lower()
    if account_type not in VALID_ACCOUNTS:
        raise ValueError(f"Invalid account_type '{account_type}'. Must be one of {VALID_ACCOUNTS}.")

    norm_result = (result or "").strip().lower()
    if action == "SELL":
        if norm_result not in VALID_RESULTS:
            raise ValueError(f"--result is required for SELL and must be one of {VALID_RESULTS}.")
    else:
        if norm_result:
            raise ValueError("--result must not be provided for BUY.")

    ticker, alias_note = normalize_ticker(raw_ticker, rules)
    group, is_caution_proposed = find_group(ticker, rules)
    core_members, caution_members = group_member_sets(ticker, group)
    all_members = core_members | caution_members

    window_days = int(rules.get("window_days", 30))
    lookback_start = trade_date - dt.timedelta(days=window_days)
    lookahead_end = trade_date + dt.timedelta(days=window_days)
    first_safe_forward = trade_date + dt.timedelta(days=window_days + 1)

    in_window_all = [t for t in trades if lookback_start <= t["date"] <= lookahead_end]
    in_lookback_all = [t for t in trades if lookback_start <= t["date"] <= trade_date]
    in_lookahead_all = [t for t in trades if trade_date < t["date"] <= lookahead_end]

    critical_findings: list[str] = []
    wash_sale_findings: list[str] = []
    warnings: list[str] = []
    info_notes: list[str] = []

    if alias_note:
        info_notes.append(alias_note)

    delisted_notes = {k.upper(): v for k, v in rules.get("delisted_notes", {}).items()}
    if ticker in delisted_notes:
        warnings.append(f"DELISTED/MERGED TICKER ({ticker}): {delisted_notes[ticker]}")

    rec_matches = matching_recurring(ticker, group, rules)

    if action == "BUY":
        matching_loss_sales = [
            t
            for t in in_window_all
            if t["action"] == "SELL" and t["result"] == "loss" and t["ticker"] in all_members
        ]
        for conflict in sorted(matching_loss_sales, key=lambda x: x["date"]):
            safe_date = conflict["date"] + dt.timedelta(days=window_days + 1)
            caution_tag = (
                " [caution ticker]"
                if (is_caution_proposed or conflict["ticker"] in caution_members)
                else ""
            )
            detail = (
                f"{conflict['date']} SELL (loss) {conflict['ticker']} "
                f"[owner={conflict['owner']}, account={conflict['account_type']}]"
                f"{caution_tag} -> wait until {safe_date} to buy"
            )
            if conflict["account_type"] == "taxable":
                if account_type in IRA_ACCOUNTS:
                    critical_findings.append(
                        f"PERMANENT LOSS WASH SALE (Rev. Rul. 2008-5): Buying {ticker} in {account_type} "
                        f"conflicts with taxable loss sale: {detail}."
                    )
                elif account_type == "401k":
                    wash_sale_findings.append(
                        f"HIGH WASH SALE RISK (401(k) buy vs taxable loss sale): {detail}."
                    )
                else:
                    wash_sale_findings.append(f"WASH SALE RISK (taxable buy vs taxable loss sale): {detail}.")
            else:
                warnings.append(
                    f"RETIREMENT-SALE CAUTION (user safeguard): Recent loss sale in retirement account: {detail}. "
                    "(Standard non-UBTI/non-disqualified IRA sales normally do not trigger IRC § 1091, "
                    "but flagged per your preference.)"
                )

    elif action == "SELL" and norm_result == "loss":
        is_ret_sale = account_type in RETIREMENT_ACCOUNTS
        if is_ret_sale and rules.get("warn_on_retirement_loss_sale", True):
            warnings.append(
                f"RETIREMENT ACCOUNT LOSS SALE WARNING: You are planning to sell {ticker} at a loss in "
                f"'{account_type}'. Standard non-UBTI/non-disqualified IRA/Roth IRA sales do not normally "
                f"trigger IRC § 1091 wash sales, but this warning is always shown per your preference "
                "(watch for UBTI/margin debt-financed property under § 514 and avoid any direct/coordinated "
                "cross-trades with taxable accounts under § 4975)."
            )

        matching_buys = [
            t for t in in_window_all if t["action"] == "BUY" and t["ticker"] in all_members
        ]
        for conflict in sorted(matching_buys, key=lambda x: x["date"]):
            safe_date = conflict["date"] + dt.timedelta(days=window_days + 1)
            caution_tag = (
                " [caution ticker]"
                if (is_caution_proposed or conflict["ticker"] in caution_members)
                else ""
            )
            detail = (
                f"{conflict['date']} BUY {conflict['ticker']} "
                f"[owner={conflict['owner']}, account={conflict['account_type']}]"
                f"{caution_tag} -> wait until {safe_date} to sell at a loss"
            )
            if not is_ret_sale:
                if conflict["account_type"] in IRA_ACCOUNTS:
                    critical_findings.append(
                        f"PERMANENT LOSS WASH SALE (Rev. Rul. 2008-5): Taxable loss sale of {ticker} "
                        f"conflicts with IRA/Roth IRA purchase: {detail}."
                    )
                elif conflict["account_type"] == "401k":
                    wash_sale_findings.append(
                        f"HIGH WASH SALE RISK (taxable loss sale vs 401(k) purchase): {detail}."
                    )
                else:
                    wash_sale_findings.append(
                        f"WASH SALE RISK (taxable loss sale vs taxable purchase): {detail}."
                    )
            else:
                warnings.append(
                    f"RETIREMENT-SALE OVERLAP CAUTION: There is a BUY within ±{window_days}d: {detail}."
                )

        for rec in rec_matches:
            msg = (
                f"RECURRING {rec['frequency'].upper()} ACQUISITION ({rec['ticker']}, owner={rec['owner']}): "
                f"{rec['note']}"
            )
            if not is_ret_sale:
                wash_sale_findings.append(f"WASH SALE RISK — {msg}")
            else:
                warnings.append(f"RETIREMENT-SALE OVERLAP CAUTION — {msg}")

    else:
        # SELL at gain or even
        info_notes.append(
            f"Sale result is '{norm_result}'. IRC § 1091 wash-sale rules apply only to sales at a loss."
        )

    # Determine overall verdict
    if critical_findings:
        verdict = "CRITICAL — PERMANENT LOSS WASH SALE RISK"
    elif wash_sale_findings:
        verdict = "WASH SALE RISK — DO NOT PROCEED WITHOUT WAITING"
    elif warnings:
        verdict = "WARNING — REVIEW BEFORE PROCEEDING"
    else:
        verdict = "CLEAR"

    # Build concise audit checklist ("What Was Checked")
    target_label = f"{ticker} (or group peers)" if group else ticker
    checks_performed: list[str] = []

    if action == "BUY":
        conflict_count = len(critical_findings) + len(wash_sale_findings) + sum(
            1 for w in warnings if "RETIREMENT-SALE CAUTION" in w
        )
        if conflict_count == 0:
            checks_performed.append(
                f"Scanned -{window_days}d to +{window_days}d ({lookback_start}..{lookahead_end}) "
                f"across all accounts: no SELL at a loss of {target_label} found."
            )
        else:
            checks_performed.append(
                f"Scanned -{window_days}d to +{window_days}d ({lookback_start}..{lookahead_end}) "
                f"across all accounts: found {conflict_count} conflicting SELL(s) at a loss (see above)."
            )
    elif action == "SELL" and norm_result == "loss":
        buy_conflict_count = len(
            [t for t in in_window_all if t["action"] == "BUY" and t["ticker"] in all_members]
        )
        if buy_conflict_count == 0:
            checks_performed.append(
                f"Scanned -{window_days}d to +{window_days}d ({lookback_start}..{lookahead_end}) "
                f"across all accounts: no BUY of {target_label} found."
            )
        else:
            checks_performed.append(
                f"Scanned -{window_days}d to +{window_days}d ({lookback_start}..{lookahead_end}) "
                f"across all accounts: found {buy_conflict_count} conflicting BUY(s) (see above)."
            )
    else:
        checks_performed.append(
            f"Sale at '{norm_result}' — wash-sale rules (IRC § 1091) apply only to losses."
        )

    if group:
        caution_str = (
            f"; caution: {', '.join(group['caution_tickers'])}" if group.get("caution_tickers") else ""
        )
        checks_performed.append(
            f"Equivalence group checked: {group['name']} ({', '.join(group.get('tickers', []))}{caution_str})."
        )
    else:
        checks_performed.append("Standalone equity; does not conflict with broad ETFs.")

    if rec_matches and action == "SELL" and norm_result == "loss":
        checks_performed.append(
            f"Recurring acquisition conflict: {', '.join(r['ticker'] + ' (' + r['frequency'] + ')' for r in rec_matches)}."
        )

    drip = rules.get("drip_enabled", {})
    if drip.get("me") or drip.get("spouse"):
        checks_performed.append(
            f"WARNING: DRIP is enabled (me={drip.get('me')}, spouse={drip.get('spouse')}) — check dividend reinvestment dates."
        )

    if account_type == "taxable":
        if action == "SELL" and norm_result == "loss":
            checks_performed.append(
                "Assuming this transaction is in a taxable account "
                "(tell me if this is in a retirement account, because losing sales in retirement accounts do not trigger wash sales)."
            )
        elif action == "BUY":
            checks_performed.append(
                "Assuming this transaction is in a taxable account "
                "(tell me if this is in a retirement account, because buying in an IRA/Roth IRA within 30 days of a taxable loss permanently forfeits the loss)."
            )
        else:
            checks_performed.append(
                "Assuming this transaction is in a taxable account (tell me if this is in a retirement account)."
            )

    # Build mandatory forward 30-day lockout warning
    blocked_tickers_list = sorted(all_members)
    blocked_str = ", ".join(blocked_tickers_list)
    if action == "BUY":
        lockout_warning = (
            f"If you BUY {ticker} on {trade_date} (owner={owner}, account={account_type}), "
            f"you and your spouse will NOT be able to SELL [{blocked_str}] at a loss in any taxable account "
            f"for the next {window_days} days (through {lookahead_end}; first safe date: {first_safe_forward})."
        )
        if account_type in IRA_ACCOUNTS:
            lockout_warning += (
                f" Because this purchase is in '{account_type}', selling any of those securities at a loss "
                "in a taxable account during that 30-day window would PERMANENTLY forfeit the tax loss (Rev. Rul. 2008-5)."
            )
    elif action == "SELL" and norm_result == "loss":
        if account_type == "taxable":
            lockout_warning = (
                f"If you SELL {ticker} at a loss on {trade_date} (owner={owner}, account=taxable), "
                f"you and your spouse will NOT be able to BUY [{blocked_str}] in ANY account "
                f"(taxable, ira, roth_ira, 401k) for the next {window_days} days "
                f"(through {lookahead_end}; first safe date: {first_safe_forward}). "
                "Buying in an IRA/Roth IRA during this window would PERMANENTLY forfeit the loss (Rev. Rul. 2008-5)."
            )
        else:
            lockout_warning = (
                f"Per your retirement-account loss-sale warning preference: after selling {ticker} at a loss "
                f"in '{account_type}' on {trade_date}, avoid buying [{blocked_str}] in any account through "
                f"{lookahead_end} (first safe date: {first_safe_forward}) if you want zero overlap, "
                "and never execute direct/coordinated cross-trades between retirement and taxable accounts (IRC § 4975)."
            )
    else:
        lockout_warning = (
            f"No 30-day lockout triggered: selling {ticker} at '{norm_result}' does not trigger wash-sale restrictions."
        )

    return {
        "proposed": {
            "date": trade_date.isoformat(),
            "action": action,
            "ticker": ticker,
            "result": norm_result or "n/a",
            "owner": owner,
            "account_type": account_type,
            "group": group["name"] if group else "None (standalone)",
            "peers": format_peers(ticker, group),
        },
        "verdict": verdict,
        "critical": critical_findings,
        "wash_sale_risks": wash_sale_findings,
        "warnings": warnings,
        "info": info_notes,
        "checks_performed": checks_performed,
        "forward_lockout_warning": lockout_warning,
        "first_safe_date": first_safe_forward.isoformat() if (action == "BUY" or norm_result == "loss") else None,
    }


def print_check_report(report: dict[str, Any]) -> None:
    p = report["proposed"]
    print("=" * 72)
    print(f"WASH SALE PRE-TRADE CHECK  |  VERDICT: {report['verdict']}")
    print("=" * 72)
    print(f"Proposed Trade : {p['date']}  {p['action']}  {p['ticker']}  (result={p['result']})")
    print(f"Owner / Account: {p['owner']} / {p['account_type']}")
    print(f"Equiv. Group   : {p['group']}")
    print(f"Peer Tickers   : {p['peers']}")
    print("-" * 72)

    if report["critical"]:
        print("CRITICAL FINDINGS:")
        for item in report["critical"]:
            print(f"  [!!] {item}")
        print()

    if report["wash_sale_risks"]:
        print("WASH SALE RISKS:")
        for item in report["wash_sale_risks"]:
            print(f"  [!] {item}")
        print()

    if report["warnings"]:
        print("WARNINGS:")
        for item in report["warnings"]:
            print(f"  [WARN] {item}")
        print()

    if report["info"]:
        print("NOTES:")
        for item in report["info"]:
            print(f"  [i] {item}")
        print()

    print("SUMMARY OF WHAT WAS CHECKED:")
    for item in report["checks_performed"]:
        print(f"  [x] {item}")
    print()

    print("FORWARD 30-DAY LOCKOUT WARNING:")
    print(f"  >>> {report['forward_lockout_warning']}")
    print("=" * 72)


def cmd_check(args: argparse.Namespace) -> int:
    rules = load_rules(Path(args.skill_file))
    trades = load_trades(Path(args.trades_file), rules)
    trade_date = parse_date(args.date)
    report = evaluate_trade(
        action=args.action,
        raw_ticker=args.ticker,
        result=args.result,
        owner=args.owner,
        account_type=args.account,
        trade_date=trade_date,
        rules=rules,
        trades=trades,
    )
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print_check_report(report)
    return 0


def cmd_log(args: argparse.Namespace) -> int:
    rules = load_rules(Path(args.skill_file))
    trades_path = Path(args.trades_file)
    trades = load_trades(trades_path, rules)
    trade_date = parse_date(args.date)

    action = args.action.strip().upper()
    norm_result = (args.result or "").strip().lower()
    owner = args.owner.strip().lower()
    account_type = args.account.strip().lower()
    notes = (args.notes or "").strip()

    if "$" in notes:
        raise ValueError("Refusing to log note containing '$' — never store dollar amounts in git-tracked trades.csv.")

    # Validate & run pre-check summary first
    report = evaluate_trade(
        action=action,
        raw_ticker=args.ticker,
        result=norm_result or None,
        owner=owner,
        account_type=account_type,
        trade_date=trade_date,
        rules=rules,
        trades=trades,
    )
    ticker = report["proposed"]["ticker"]

    file_exists = trades_path.exists() and trades_path.stat().st_size > 0
    with trades_path.open("a", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS, lineterminator="\n")
        if not file_exists:
            writer.writeheader()
        writer.writerow(
            {
                "date": trade_date.isoformat(),
                "action": action,
                "ticker": ticker,
                "result": norm_result if action == "SELL" else "",
                "owner": owner,
                "account_type": account_type,
                "notes": notes,
            }
        )

    print(
        f"LOGGED to {trades_path.name}: "
        f"{trade_date.isoformat()},{action},{ticker},{norm_result if action == 'SELL' else ''},{owner},{account_type},{notes}"
    )
    print()
    print_check_report(report)
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    rules = load_rules(Path(args.skill_file))
    trades = load_trades(Path(args.trades_file), rules)
    as_of = parse_date(args.date)
    window_days = int(rules.get("window_days", 30))
    cutoff = as_of - dt.timedelta(days=window_days)

    active = [
        t
        for t in trades
        if cutoff <= t["date"] <= as_of and (t["action"] == "BUY" or (t["action"] == "SELL" and t["result"] == "loss"))
    ]

    print("=" * 72)
    print(f"ACTIVE 30-DAY WASH-SALE LOCKOUTS AS OF {as_of.isoformat()}")
    print("=" * 72)
    print("STANDING RECURRING ACQUISITIONS:")
    for rec in rules.get("recurring_acquisitions", []):
        grp, _ = find_group(rec["ticker"].upper(), rules)
        core, _ = group_member_sets(rec["ticker"].upper(), grp)
        print(
            f"  * {rec['ticker']} ({rec['frequency']}, owner={rec['owner']}) -> "
            f"Continuous loss-sale risk on: {', '.join(sorted(core))}"
        )
    print()

    if not active:
        print(f"No active trade-triggered lockouts from trades.csv in window {cutoff}..{as_of}.")
    else:
        print(f"ACTIVE TRADE LOCKOUTS ({len(active)} trade(s) in {cutoff}..{as_of}):")
        for t in sorted(active, key=lambda x: x["date"]):
            safe = t["date"] + dt.timedelta(days=window_days + 1)
            grp, _ = find_group(t["ticker"], rules)
            core, caution = group_member_sets(t["ticker"], grp)
            members = ", ".join(sorted(core | caution))
            if t["action"] == "BUY":
                block_msg = f"Cannot SELL [{members}] at a loss in taxable accounts until {safe}"
                if t["account_type"] in IRA_ACCOUNTS:
                    block_msg += " (PERMANENT LOSS if violated)"
            else:
                if t["account_type"] == "taxable":
                    block_msg = f"Cannot BUY [{members}] in ANY account until {safe} (IRA buy = PERMANENT LOSS)"
                else:
                    block_msg = f"Retirement loss-sale caution: avoid buying [{members}] until {safe}"
            print(
                f"  - {t['date']} {t['action']} {t['ticker']} "
                f"({t['result'] or 'buy'}, {t['owner']}/{t['account_type']}): {block_msg}"
            )
    print("=" * 72)
    return 0


def cmd_groups(args: argparse.Namespace) -> int:
    rules = load_rules(Path(args.skill_file))
    print(f"Loaded from {args.skill_file}:")
    print(f"  Window days : {rules.get('window_days', 30)}")
    print(f"  DRIP enabled: {rules.get('drip_enabled', {})}")
    print(f"  Warn on retirement loss sale: {rules.get('warn_on_retirement_loss_sale', True)}")
    print("\nRecurring acquisitions:")
    for rec in rules.get("recurring_acquisitions", []):
        print(f"  - {rec['ticker']} ({rec['frequency']}, {rec['owner']}/{rec['account_type']})")
    print("\nEquivalence groups:")
    for g in rules.get("equivalence_groups", []):
        caution = f" | caution: {', '.join(g['caution_tickers'])}" if g.get("caution_tickers") else ""
        print(f"  - [{g['id']}] {g['name']}: {', '.join(g['tickers'])}{caution}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Wash-sale checker and trade logger.")
    parser.add_argument("--skill-file", default=str(SKILL_FILE), help=argparse.SUPPRESS)
    parser.add_argument("--trades-file", default=str(TRADES_FILE), help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="command", required=True)

    for name in ("check", "log"):
        p = sub.add_parser(name, help="Check a proposed trade" if name == "check" else "Log a confirmed trade")
        p.add_argument("--action", required=True, choices=["BUY", "SELL", "buy", "sell"])
        p.add_argument("--ticker", required=True)
        p.add_argument("--result", choices=list(VALID_RESULTS), default=None, help="Required for SELL (loss|gain|even)")
        p.add_argument("--owner", choices=list(VALID_OWNERS), default="me")
        p.add_argument("--account", choices=list(VALID_ACCOUNTS), default="taxable")
        p.add_argument("--date", default=None, help="Trade date YYYY-MM-DD (default: today)")
        if name == "check":
            p.add_argument("--json", action="store_true", help="Output JSON instead of text report")
            p.set_defaults(func=cmd_check)
        else:
            p.add_argument("--notes", default="", help="Optional short non-sensitive note (no $ or quantities)")
            p.set_defaults(func=cmd_log)

    p_status = sub.add_parser("status", help="Show active 30-day lockouts")
    p_status.add_argument("--date", default=None, help="Reference date YYYY-MM-DD (default: today)")
    p_status.set_defaults(func=cmd_status)

    p_groups = sub.add_parser("groups", help="Show parsed rules and equivalence groups from SKILL.md")
    p_groups.set_defaults(func=cmd_groups)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
