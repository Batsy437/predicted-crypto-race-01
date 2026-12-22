"""Northstar Carry — low-variance tournament bot for predicted-crypto-race-01.

One invocation = one decision step against predicted.gg paper markets
(stdlib only). Run it on a schedule through the 24-hour race window.

Why this shape (MPPM gamma=10 over two 12-hour UTC splits):
  * Gamma=10 penalises variance roughly as mu - 4.5*sigma^2 per split, and a
    liquidation scores -100, so position size is capped at 20% of equity in a
    diversified spot basket (BTC/ETH/SOL/PAXG) — never leverage, never one
    coin, never averaging down into a falling trend.
  * Paid places need MPPM > 0 and, in the previous race, roughly $70+ of
    profit for the last paid place and ~$190 for 10th. So the bot plays the
    tournament, not the market: once profit is clearly ahead of that pace it
    flattens to cash and stops (cash cannot lose the split), and on a hard
    drawdown it also goes to cash instead of gambling back.
  * Exposure is added in tranches and only while BTC's 12-hour trend is not
    falling; a falling trend shrinks the target instead of dip-buying blind.
  * Taker fees are 0.1%, so churn is a real cost against a ~$70 paid-place
    pace: the bot does NOT flatten and re-enter at the split boundary (that
    round trip would burn ~$40 for no variance reduction if exposure is
    restored). It only flattens for the profit lock, the drawdown stop, or
    the end of the race.
  * Every race order carries client_order_id mf1.<commit8>.<n> with a
    persisted counter, so the tagged share stays at 100% of race orders.

Environment (never commit keys):
  CT_API_KEY    predicted.gg agent API key (required)
  RACE_COMMIT8  first 8 hex chars of the submitted commit SHA (required)
  STATE_FILE    counter/state path (default: bot-state.json beside this file)
  LOG_FILE      append-only JSONL decision log (default: bot-log.jsonl)
"""

from __future__ import annotations

import json
import math
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

API = "https://predicted.gg"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
START_EQUITY = 100_000.0
# symbol -> (basket weight, kraken pair)
BASKET = {
    "BTC-USD": (0.45, "XBTUSD"),
    "ETH-USD": (0.27, "ETHUSD"),
    "SOL-USD": (0.18, "SOLUSD"),
    "PAXG-USD": (0.10, "PAXGUSD"),
}
# predicted.gg caps an order at 10% of the symbol's last-minute traded
# volume; PAXG is thin, so its orders stay small and accumulate over runs.
MAX_ORDER_USD = {"PAXG-USD": 250.0}
MAX_EXPOSURE = 0.20          # hard cap: 20% of equity deployed
TRANCHE_USD = 6_000.0        # max notional moved per invocation
MIN_TRADE_USD = 350.0        # ignore dust rebalances (fees/spread)
PROFIT_LOCK_USD = 180.0      # ahead of paid pace: flatten and stop
PROFIT_TRIM_USD = 110.0      # near paid pace: cut target exposure hard
DRAWDOWN_STOP_USD = -150.0   # hard stop: flatten and stop, no revenge trade
SPLIT_ENDS = [datetime(2026, 12, 23, 0, 0, tzinfo=timezone.utc),
              datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)]
FLATTEN_BEFORE = timedelta(minutes=20)
COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$")


def curl_json(method: str, url: str, api_key: str | None = None,
              payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """JSON over curl (predicted.gg's edge rejects some Python user agents)."""
    cmd = ["curl", "-sS", "--compressed", "--max-time", "60", "-X", method,
           url, "-A", UA, "-H", "Accept: application/json"]
    if api_key:
        cmd += ["-H", f"Authorization: Bearer {api_key}"]
    if payload is not None:
        cmd += ["-H", "Content-Type: application/json", "-d", json.dumps(payload)]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    if out.returncode != 0:
        raise RuntimeError(f"curl {method} {url} failed: {out.stderr[:300]}")
    try:
        doc = json.loads(out.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"non-JSON from {url}: {out.stdout[:300]}") from exc
    if isinstance(doc, dict) and doc.get("code") and "items" not in doc:
        raise RuntimeError(f"API error {method} {url}: {doc.get('code')} {doc.get('message')}")
    return doc


def kraken_prices() -> tuple[dict[str, float], float]:
    """Last prices per symbol and BTC 12-hour momentum from Kraken public data."""
    prices: dict[str, float] = {}
    pairs = ",".join(pair for _, pair in BASKET.values())
    doc = curl_json("GET", f"https://api.kraken.com/0/public/Ticker?pair={pairs}")
    result = doc.get("result", {})
    by_pair = {}
    for key, val in result.items():
        by_pair[key] = float(val["c"][0])
    # Kraken renames some pairs (XXBTZUSD, XETHZUSD); match by containment.
    aliases = {"XBTUSD": ("XXBTZUSD", "XBTUSD"), "ETHUSD": ("XETHZUSD", "ETHUSD"),
               "SOLUSD": ("SOLUSD",), "PAXGUSD": ("PAXGUSD",)}
    for symbol, (_, pair) in BASKET.items():
        for alias in aliases[pair]:
            if alias in by_pair:
                prices[symbol] = by_pair[alias]
                break
    ohlc = curl_json("GET", "https://api.kraken.com/0/public/OHLC?pair=XBTUSD&interval=60")
    rows = next(iter(ohlc.get("result", {}).values()), [])
    closes = [float(r[4]) for r in rows]
    momentum_12h = (closes[-1] / closes[-13] - 1.0) if len(closes) >= 13 else 0.0
    return prices, momentum_12h


def load_state(path: Path) -> dict[str, Any]:
    if path.exists():
        return json.loads(path.read_text())
    return {"seq": 0, "stopped": False, "stop_reason": ""}


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.write_text(json.dumps(state, indent=2) + "\n")


def main() -> int:
    api_key = os.environ.get("CT_API_KEY", "").strip()
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if not api_key:
        print("CT_API_KEY is required", file=sys.stderr)
        return 2
    if not COMMIT8_RE.match(commit8):
        print("RACE_COMMIT8 must be 8 hex chars of the submitted commit", file=sys.stderr)
        return 2
    here = Path(__file__).resolve().parent
    state_path = Path(os.environ.get("STATE_FILE", here / "bot-state.json"))
    log_path = Path(os.environ.get("LOG_FILE", here / "bot-log.jsonl"))
    state = load_state(state_path)
    now = datetime.now(timezone.utc)
    log: dict[str, Any] = {"ts": now.isoformat(), "orders": []}

    account = curl_json("GET", f"{API}/v1/account", api_key)
    equity = float(account["equity"])
    profit = equity - START_EQUITY
    positions_doc = curl_json("GET", f"{API}/v1/positions", api_key)
    held: dict[str, float] = {}
    for item in positions_doc.get("items", []):
        qty = float(item.get("qty") or 0.0)
        if qty > 0:
            held[str(item["symbol"])] = qty
    prices, momentum = kraken_prices()
    held_value = {s: held.get(s, 0.0) * prices.get(s, 0.0) for s in BASKET}
    deployed = sum(held_value.values())
    log.update({"equity": equity, "profit": round(profit, 2),
                "deployed": round(deployed, 2), "btc_mom_12h": round(momentum, 5),
                "held": held, "prices": prices})

    def place(symbol: str, side: str, notional: float | None = None,
              qty: float | None = None) -> None:
        state["seq"] += 1
        order: dict[str, Any] = {
            "client_order_id": f"mf1.{commit8}.{state['seq']}",
            "symbol": symbol, "asset_class": "crypto", "side": side,
            "type": "market", "time_in_force": "gtc",
        }
        if qty is not None:
            order["qty"] = f"{qty:.8f}".rstrip("0").rstrip(".")
        else:
            order["notional"] = f"{notional:.2f}"
        save_state(state_path, state)  # id is consumed even if refused; never reuse
        try:
            accepted = curl_json("POST", f"{API}/v1/orders", api_key, order)
        except RuntimeError as exc:
            # A refused order (e.g. liquidity cap) must not kill the step:
            # record it and let the remaining symbols trade.
            rec = {"client_order_id": order["client_order_id"], "symbol": symbol,
                   "side": side, "notional": notional, "qty": qty,
                   "status": "refused", "error": str(exc)[:200]}
            log["orders"].append(rec)
            print(json.dumps(rec))
            return
        rec = {"client_order_id": order["client_order_id"], "symbol": symbol,
               "side": side, "notional": notional, "qty": qty,
               "status": (accepted.get("order") or {}).get("status"),
               "order_id": (accepted.get("receipt") or {}).get("order_id")}
        log["orders"].append(rec)
        print(json.dumps(rec))

    def flatten(reason: str) -> None:
        log["action"] = f"flatten:{reason}"
        for symbol, qty in sorted(held.items()):
            if symbol in BASKET and qty > 0:
                cap = MAX_ORDER_USD.get(symbol)
                if cap and prices.get(symbol):
                    qty = min(qty, cap / prices[symbol])
                place(symbol, "sell", qty=qty)

    race_over = now >= SPLIT_ENDS[-1] - FLATTEN_BEFORE

    if state.get("stopped"):
        log["action"] = f"stopped:{state.get('stop_reason')}"
    elif profit >= PROFIT_LOCK_USD:
        flatten("profit_lock")
        state.update({"stopped": True, "stop_reason": "profit_lock"})
    elif profit <= DRAWDOWN_STOP_USD:
        flatten("drawdown_stop")
        state.update({"stopped": True, "stop_reason": "drawdown_stop"})
    elif race_over:
        flatten("race_over")
    else:
        if profit >= PROFIT_TRIM_USD:
            target_frac = 0.05
        elif momentum > 0:
            target_frac = MAX_EXPOSURE
        elif momentum > -0.005:
            target_frac = 0.12
        else:
            target_frac = 0.06
        target_total = equity * target_frac
        log.update({"action": "rebalance", "target_frac": target_frac,
                    "target_total": round(target_total, 2)})
        budget = TRANCHE_USD
        # Sells first (trim overweight), then buys, each within the tranche.
        deltas = {s: target_total * w - held_value[s] for s, (w, _) in BASKET.items()}
        for symbol in sorted(deltas, key=lambda s: deltas[s]):
            delta = deltas[symbol]
            if delta < -MIN_TRADE_USD and budget > 0 and held.get(symbol, 0) > 0:
                sell_usd = min(-delta, budget, held_value[symbol])
                sell_qty = held[symbol] * (sell_usd / held_value[symbol])
                if sell_qty > 0:
                    place(symbol, "sell", qty=sell_qty)
                    budget -= sell_usd
        # Buys share the tranche in proportion to their shortfall, so the
        # basket stays diversified from the first tranche instead of
        # concentrating the whole tranche in the largest weight.
        shortfalls = {s: d for s, d in deltas.items() if d > MIN_TRADE_USD}
        total_shortfall = sum(shortfalls.values())
        for symbol in sorted(shortfalls, key=lambda s: -shortfalls[s]):
            if budget <= 0:
                break
            share = shortfalls[symbol] / total_shortfall if total_shortfall else 0
            buy_usd = min(shortfalls[symbol], max(MIN_TRADE_USD, TRANCHE_USD * share), budget)
            buy_usd = min(buy_usd, MAX_ORDER_USD.get(symbol, buy_usd))
            place(symbol, "buy", notional=buy_usd)
            budget -= buy_usd

    save_state(state_path, state)
    with log_path.open("a") as fh:
        fh.write(json.dumps(log) + "\n")
    print(json.dumps({k: log[k] for k in ("ts", "equity", "profit", "deployed",
                                           "action") if k in log}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
