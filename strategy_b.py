#!/usr/bin/env python3
"""Strategy B for Alpaca paper trading.

Default mode only checks recent BTC/USD fills and the ETH position.
Orders are placed only with --trade.

Rule:
- when a new BTC/USD buy fills, sell ETH/USD for about the same USD amount
- when a new BTC/USD sell fills, buy ETH/USD for about the same USD amount
- fills that already existed when --trade first starts are recorded and not reversed
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

PAPER_BASE = "https://paper-api.alpaca.markets"
DATA_BASE = "https://data.alpaca.markets"
BTC = "BTC/USD"
ETH = "ETH/USD"
POLL_SECONDS = 15
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "strategy_b_state.json")
LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "strategy_b.log")


def log(message):
    line = "%s %s" % (datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), message)
    print(line, flush=True)
    with open(LOG_FILE, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def keys():
    key = os.environ.get("APCA_API_KEY_ID", "").strip()
    secret = os.environ.get("APCA_API_SECRET_KEY", "").strip()
    if not key or not secret:
        raise SystemExit("缺少 APCA_API_KEY_ID 或 APCA_API_SECRET_KEY。请在服务器上设置，不要发到聊天里。")
    return key, secret


def request(method, url, body=None):
    if url.startswith("https://api.alpaca.markets"):
        raise SystemExit("拒绝连接实盘地址。")
    key, secret = keys()
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("APCA-API-KEY-ID", key)
    req.add_header("APCA-API-SECRET-KEY", secret)
    req.add_header("Accept", "application/json")
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError("HTTP %s %s: %s" % (exc.code, url, detail)) from exc


def is_btc(symbol):
    return symbol in ("BTC/USD", "BTCUSD")


def filled_btc_orders():
    query = urllib.parse.urlencode({
        "status": "closed",
        "limit": 100,
        "direction": "desc",
        "nested": "false",
    })
    orders = request("GET", PAPER_BASE + "/v2/orders?" + query)
    filled = []
    for order in orders:
        if order.get("status") != "filled":
            continue
        if not is_btc(order.get("symbol", "")):
            continue
        filled.append(order)
    filled.sort(key=lambda item: item.get("filled_at") or "")
    return filled


def position_qty(asset):
    positions = request("GET", PAPER_BASE + "/v2/positions")
    names = {asset, asset.replace("/", "")}
    for pos in positions:
        if pos.get("symbol", "") in names:
            return float(pos.get("qty", "0"))
    return 0.0


def eth_price():
    query = urllib.parse.urlencode({"symbols": ETH})
    data = request("GET", DATA_BASE + "/v1beta3/crypto/us/latest/quotes?" + query)
    item = data.get("quotes", {}).get(ETH)
    if not item:
        raise RuntimeError("没有拿到 ETH/USD 报价")
    bid = float(item["bp"])
    ask = float(item["ap"])
    return bid, ask


def order_notional(order):
    qty = float(order.get("filled_qty") or 0)
    price = float(order.get("filled_avg_price") or 0)
    return qty * price


def load_state():
    if not os.path.exists(STATE_FILE):
        return {"initialized": False, "seen": []}
    with open(STATE_FILE, encoding="utf-8") as fh:
        return json.load(fh)


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2)


def submit_eth(side, qty=None, notional=None):
    body = {
        "symbol": ETH,
        "side": side,
        "type": "market",
        "time_in_force": "gtc",
    }
    if notional is not None:
        body["notional"] = "%.2f" % notional
    else:
        body["qty"] = qty
    order = request("POST", PAPER_BASE + "/v2/orders", body)
    log("submitted %s market %s qty=%s notional=%s id=%s status=%s" % (
        side, ETH, body.get("qty"), body.get("notional"), order.get("id"), order.get("status")
    ))
    return order


def describe(order):
    return "btc %s filled qty=%s price=%s notional=%.2f id=%s filled_at=%s" % (
        order.get("side"),
        order.get("filled_qty"),
        order.get("filled_avg_price"),
        order_notional(order),
        order.get("id"),
        order.get("filled_at"),
    )


def check():
    orders = filled_btc_orders()
    eth_qty = position_qty("ETHUSD")
    btc_qty = position_qty("BTCUSD")
    bid, ask = eth_price()
    log("check btc position=%s eth position=%s eth bid=%s ask=%s" % (btc_qty, eth_qty, bid, ask))
    log("filled BTC/USD orders=%s" % len(orders))
    for order in orders[-5:]:
        reverse = "sell ETH/USD" if order.get("side") == "buy" else "buy ETH/USD"
        log("%s; reverse would be %s" % (describe(order), reverse))
    log("check only: no order was placed")


def reverse(order):
    amount = order_notional(order)
    if amount <= 0:
        log("skip %s because notional is 0" % order.get("id"))
        return
    if order.get("side") == "buy":
        bid, ask = eth_price()
        eth_qty = position_qty("ETHUSD")
        want = amount / bid if bid > 0 else 0
        sell_qty = min(eth_qty, want)
        if sell_qty <= 0:
            log("cannot sell ETH/USD: eth position=%s, needed about %.8f" % (eth_qty, want))
            return
        if sell_qty < want:
            log("eth position is smaller than the reverse amount; selling available %s" % sell_qty)
        submit_eth("sell", qty=("%.9f" % sell_qty).rstrip("0").rstrip("."))
    else:
        submit_eth("buy", notional=amount)


def trade_loop():
    log("strategy B started in paper trade mode")
    state = load_state()
    if not state.get("initialized"):
        existing = filled_btc_orders()
        state["seen"] = [order.get("id") for order in existing]
        state["initialized"] = True
        save_state(state)
        log("recorded %s existing BTC/USD fills; they will not be reversed" % len(state["seen"]))

    while True:
        seen = set(state.get("seen", []))
        for order in filled_btc_orders():
            order_id = order.get("id")
            if order_id in seen:
                continue
            reverse_side = "sell" if order.get("side") == "buy" else "buy"
            log("new %s; reverse %s ETH/USD" % (describe(order), reverse_side))
            reverse(order)
            state.setdefault("seen", []).append(order_id)
            seen.add(order_id)
            save_state(state)
        time.sleep(POLL_SECONDS)


def main():
    parser = argparse.ArgumentParser(description="Alpaca paper strategy B")
    parser.add_argument("--trade", action="store_true", help="place paper orders; otherwise check only")
    args = parser.parse_args()
    if args.trade:
        trade_loop()
    else:
        check()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("stopped")
    except Exception as exc:
        log("error: %s" % exc)
        sys.exit(1)
