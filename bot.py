"""Arunika Crypto Steady - live paper-trading bot for predicted-crypto-race-01.

Runs outside the make.fun sandbox on the entrant's machine against
https://api.predicted.gg (paper money only, no real funds). Strategy is
deliberately small for the MPPM(gamma=10) variance penalty: spot-long only,
at most about 5% of equity across BTC/ETH/SOL, bought in small tranches,
with a dip pause, per-symbol stop-loss / take-profit, an equity circuit
breaker, and a hard flatten well before the 19:00 WIB deadline.

Every race order is tagged client_order_id "mf1.<commit8>.<n>".
Secrets are read from the environment or ../secret.json (outside the repo)
and are never printed or committed.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
STATE_PATH = Path(os.environ.get("BOT_STATE", HERE.parent / "bot-state.json"))
LOG_PATH = Path(os.environ.get("BOT_LOG", HERE.parent / "bot.log"))

# Target weights of equity. Sum = 5%: a 1% crypto move is ~0.05% of equity,
# which keeps drawdown tiny while still beating the cash par floor if the
# market drifts up during the scoring split.
TARGETS = {"BTC-USD": 0.025, "ETH-USD": 0.015, "SOL-USD": 0.010}
TRANCHES = 10                # buys per symbol to reach target (finer ladder)
DIP_PAUSE_PCT = 0.006        # pause buys after a >0.6% slide vs recent peak
STOP_LOSS_PCT = 0.018        # exit a symbol down 1.8% from average entry
TAKE_PROFIT_PCT = 0.022      # exit a symbol up 2.2% from average entry
BREAKER_DRAWDOWN = 0.0035    # flatten everything if equity falls 0.35% from peak
FLATTEN_AT = os.environ.get("FLATTEN_AT_UTC", "2026-12-23T11:30:00+00:00")  # 18:30 WIB
DEADLINE = "2026-12-23T12:00:00+00:00"                                      # 19:00 WIB
CATCHUP_AT = "2026-12-23T09:00:00+00:00"  # after 16:00 WIB, finish tranches faster


def stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(message: str) -> None:
    line = f"[{stamp()}] {message}"
    print(line, flush=True)
    try:
        with LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def load_secret_key() -> str:
    key = os.environ.get("CT_API_KEY", "").strip()
    if key:
        return key
    secret_file = HERE.parent / "secret.json"
    data = json.loads(secret_file.read_text(encoding="utf-8"))
    return str(data["api_key"])


def load_commit8() -> str:
    value = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if not value:
        marker = HERE.parent / "commit8.txt"
        if marker.exists():
            value = marker.read_text(encoding="utf-8").strip().lower()
    if len(value) != 8 or any(c not in "0123456789abcdef" for c in value):
        raise RuntimeError("commit8 not set yet (env RACE_COMMIT8 or ../commit8.txt)")
    return value


def http_json(method: str, url: str, key: str | None = None,
              payload: dict | None = None) -> dict:
    """curl transport: the venue's edge rejects some Python user agents."""
    cmd = ["curl", "-sS", "-m", "30", "-A", "Mozilla/5.0",
           "-H", "Accept: application/json", "-X", method]
    if key:
        cmd += ["-H", f"Authorization: Bearer {key}"]
    if payload is not None:
        cmd += ["-H", "Content-Type: application/json", "-d", json.dumps(payload)]
    cmd.append(url)
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
    if proc.returncode != 0:
        raise RuntimeError(f"curl {method} {url} failed: {proc.stderr.strip()[:200]}")
    try:
        doc = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"non-JSON reply from {url}: {proc.stdout[:200]}") from exc
    if isinstance(doc, dict) and doc.get("code") and "order" not in doc:
        raise RuntimeError(f"api error {doc.get('code')}: {str(doc.get('message'))[:200]}")
    return doc


def spot_price(symbol: str) -> float:
    doc = http_json("GET", f"https://api.exchange.coinbase.com/products/{symbol}/ticker")
    price = float(doc["price"])
    if price <= 0:
        raise RuntimeError(f"bad price for {symbol}")
    return price


def fresh_state() -> dict:
    return {"seq": 0, "peak_equity": 0.0, "halted": False, "flattened": False,
            "first_price": {}, "recent_peak": {}, "exited": {}, "fills_seen": 0,
            "orders_sent": 0, "last_equity": None, "history": []}


def read_state() -> dict:
    if STATE_PATH.exists():
        try:
            state = fresh_state()
            state.update(json.loads(STATE_PATH.read_text(encoding="utf-8")))
            return state
        except (OSError, json.JSONDecodeError):
            log("state file unreadable, starting fresh state")
    return fresh_state()


def write_state(state: dict) -> None:
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    tmp.replace(STATE_PATH)


def positions_by_symbol(key: str) -> dict[str, dict]:
    doc = http_json("GET", f"{API}/v1/positions", key)
    out: dict[str, dict] = {}
    for item in doc.get("items", []):
        qty = float(item.get("qty") or item.get("quantity") or 0)
        if qty == 0:
            continue
        # The venue reports the average entry as avg_cost on spot positions.
        entry = item.get("avg_cost") or item.get("avg_entry_price") \
            or item.get("average_entry_price") or item.get("entry_price")
        out[str(item["symbol"])] = {
            "qty": qty,
            "entry": float(entry) if entry not in (None, "", "0") else None,
            "mark": float(item["mark_price"]) if item.get("mark_price") else None,
        }
    return out


def send_order(key: str, state: dict, commit8: str, symbol: str, side: str,
               notional: float | None = None, qty: float | None = None) -> bool:
    """One tagged market order. The counter only advances on acceptance, so a
    retry after an ambiguous failure reuses the same client_order_id."""
    for attempt in range(2):
        tag = f"mf1.{commit8}.{state['seq'] + 1}"
        body: dict = {"client_order_id": tag, "symbol": symbol,
                      "asset_class": "crypto", "side": side, "type": "market",
                      "time_in_force": "gtc"}
        if notional is not None:
            body["notional"] = f"{notional:.2f}"
            desc = f"${notional:.2f}"
        else:
            body["qty"] = f"{qty:.8f}".rstrip("0").rstrip(".")
            desc = body["qty"]
        try:
            reply = http_json("POST", f"{API}/v1/orders", key, body)
        except RuntimeError as exc:
            if "duplicate" in str(exc).lower() or "client_order_id" in str(exc):
                state["seq"] += 1  # tag already used upstream; move on
                continue
            log(f"order failed {side} {desc} {symbol} tag={tag}: {exc}")
            return False
        state["seq"] += 1
        state["orders_sent"] += 1
        order = reply.get("order") or {}
        log(f"order {side} {desc} {symbol} tag={tag} status={order.get('status', 'accepted')}")
        return True
    return False


def flatten_all(key: str, state: dict, commit8: str, reason: str) -> None:
    held = positions_by_symbol(key)
    if not held:
        log(f"flatten ({reason}): already flat")
        state["flattened"] = True
        return
    for symbol, pos in held.items():
        if pos["qty"] > 0:
            send_order(key, state, commit8, symbol, "sell", qty=pos["qty"])
        elif pos["qty"] < 0:  # never expected (long only), but close it anyway
            send_order(key, state, commit8, symbol, "buy", qty=abs(pos["qty"]))
    remaining = positions_by_symbol(key)
    state["flattened"] = not remaining
    log(f"flatten ({reason}): remaining={list(remaining)}")


def one_cycle(key: str, state: dict, commit8: str) -> None:
    now = datetime.now(timezone.utc)
    account = http_json("GET", f"{API}/v1/account", key)
    equity = float(account.get("equity") or 0)
    state["last_equity"] = equity
    state["peak_equity"] = max(state["peak_equity"], equity)
    held = positions_by_symbol(key)
    prices = {sym: spot_price(sym) for sym in TARGETS}
    log(f"cycle equity={equity:.2f} held={ {s: round(p['qty'], 6) for s, p in held.items()} } "
        f"prices={ {s: round(p, 2) for s, p in prices.items()} } seq={state['seq']}")

    if now >= datetime.fromisoformat(FLATTEN_AT):
        flatten_all(key, state, commit8, "scheduled flatten 18:30 WIB")
        return
    if state["halted"]:
        flatten_all(key, state, commit8, "circuit breaker latched")
        return
    if state["peak_equity"] > 0 and equity < state["peak_equity"] * (1 - BREAKER_DRAWDOWN):
        log(f"circuit breaker: equity {equity:.2f} vs peak {state['peak_equity']:.2f}")
        state["halted"] = True
        flatten_all(key, state, commit8, "circuit breaker")
        return

    # Per-symbol exits first: stop-loss and take-profit from average entry.
    for symbol, pos in list(held.items()):
        if pos["entry"]:
            move = prices[symbol] / pos["entry"] - 1
            if move <= -STOP_LOSS_PCT or move >= TAKE_PROFIT_PCT:
                kind = "stop-loss" if move < 0 else "take-profit"
                log(f"{kind} {symbol}: move={move:+.2%} entry={pos['entry']:.2f}")
                if send_order(key, state, commit8, symbol, "sell", qty=pos["qty"]):
                    state["exited"][symbol] = stamp()
                    held.pop(symbol, None)

    # Revision: never add exposure once equity is already below the cash par
    # floor by more than the breaker band - protecting the split return
    # matters more than completing the tranche schedule.
    if equity < 100_000 * (1 - BREAKER_DRAWDOWN):
        log(f"below par floor guard: equity={equity:.2f}, skipping buys")
        return

    catchup = now >= datetime.fromisoformat(CATCHUP_AT)
    for symbol, weight in TARGETS.items():
        price = prices[symbol]
        state["first_price"].setdefault(symbol, price)
        peak = max(state["recent_peak"].get(symbol, price), price)
        state["recent_peak"][symbol] = peak
        if symbol in state["exited"]:
            continue  # one exit per symbol per race; no re-entry churn
        if price < peak * (1 - DIP_PAUSE_PCT):
            log(f"dip pause {symbol}: {price:.2f} vs recent peak {peak:.2f}")
            continue
        target_value = equity * weight
        current_value = held.get(symbol, {}).get("qty", 0.0) * price
        remaining = target_value - current_value
        if remaining < 25:  # at (or above) target, or dust
            continue
        step = remaining if catchup else min(remaining, target_value / TRANCHES)
        send_order(key, state, commit8, symbol, "buy", notional=max(step, 25.0))


def main() -> int:
    key = load_secret_key()
    commit8 = load_commit8()
    state = read_state()
    log(f"Arunika bot start commit8={commit8} once={os.environ.get('ONCE') == '1'} "
        f"flatten_at={FLATTEN_AT} deadline={DEADLINE}")
    while True:
        try:
            one_cycle(key, state, commit8)
        except Exception as exc:  # keep the loop alive; state still saved below
            log(f"cycle error: {exc}")
        state["history"] = (state.get("history") or [])[-40:] + [
            {"at": stamp(), "equity": state.get("last_equity"), "seq": state["seq"]}]
        write_state(state)
        if os.environ.get("ONCE") == "1":
            return 0
        if datetime.now(timezone.utc) >= datetime.fromisoformat(DEADLINE):
            log("deadline reached, bot exiting")
            return 0
        time.sleep(max(30, int(os.environ.get("POLL_INTERVAL_SEC", "300"))))


if __name__ == "__main__":
    sys.exit(main())
