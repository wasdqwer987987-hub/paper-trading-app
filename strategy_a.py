#!/usr/bin/env python3
"""Strategy A for Alpaca paper trading.

Default mode only checks prices and positions. Orders are placed only with --trade.

Rules, using the current UTC hour:
- if BTC price has fallen more than 0.25% from this hour's high, buy 1000 USD of BTC
- if BTC price has risen more than 1% from this hour's open, sell 50% of the BTC position
- each of those actions happens at most once in the same UTC hour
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
SYMBOL = "BTC/USD"
BUY_NOTIONAL = "1000"
DROP_FROM_HIGH = 0.0025
RISE_FROM_OPEN = 0.01
POLL_SECONDS = 15
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "strategy_a_state.json")
LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "strategy_a.log")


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


def hour_start_utc(now):
    return now.replace(minute=0, second=0, microsecond=0)


def current_hour_bar():
    start = hour_start_utc(datetime.now(timezone.utc))
    query = urllib.parse.urlencode({
        "symbols": SYMBOL,
        "timeframe": "1Hour",
        "start": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "limit": 5,
    })
    data = request("GET", DATA_BASE + "/v1beta3/crypto/us/bars?" + query)
    bars = data.get("bars", {}).get(SYMBOL) or []
    if not bars:
        raise RuntimeError("没有拿到当前小时的 BTC/USD K 线")
    bar = bars[-1]
    return start, float(bar["o"]), float(bar["h"])


def quote():
    query = urllib.parse.urlencode({"symbols": SYMBOL})
    data = request("GET", DATA_BASE + "/v1beta3/crypto/us/latest/quotes?" + query)
    item = data.get("quotes", {}).get(SYMBOL)
    if not item:
        raise RuntimeError("没有拿到 BTC/USD 报价")
    bid = float(item["bp"])
    ask = float(item["ap"])
    return bid, ask, (bid + ask) / 2


def position_qty():
    positions = request("GET", PAPER_BASE + "/v2/positions")
    for pos in positions:
        if pos.get("symbol", "") in ("BTCUSD", "BTC/USD"):
            return float(pos.get("qty", "0"))
    return 0.0


def load_state():
    if not os.path.exists(STATE_FILE):
        return {}
    with open(STATE_FILE, encoding="utf-8") as fh:
        return json.load(fh)


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2)


def submit_market(side, qty=None, notional=None):
    body = {
        "symbol": SYMBOL,
        "side": side,
        "type": "market",
        "time_in_force": "gtc",
    }
    if notional is not None:
        body["notional"] = notional
    else:
        body["qty"] = qty
    order = request("POST", PAPER_BASE + "/v2/orders", body)
    log("submitted %s market %s qty=%s notional=%s id=%s status=%s" % (
        side, SYMBOL, body.get("qty"), body.get("notional"), order.get("id"), order.get("status")
    ))
    return order


def snapshot():
    start, hour_open, hour_high = current_hour_bar()
    bid, ask, price = quote()
    hour_high = max(hour_high, price)
    drop = 0.0 if hour_high <= 0 else (hour_high - price) / hour_high
    rise = 0.0 if hour_open <= 0 else (price - hour_open) / hour_open
    qty = position_qty()
    return {
        "hour": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "hour_open": hour_open,
        "hour_high": hour_high,
        "bid": bid,
        "ask": ask,
        "price": price,
        "drop": drop,
        "rise": rise,
        "qty": qty,
    }


def report(info, prefix):
    log("%s hour=%s open=%.2f high=%.2f price=%.2f drop=%.4f%% rise=%.4f%% position=%s" % (
        prefix,
        info["hour"],
        info["hour_open"],
        info["hour_high"],
        info["price"],
        info["drop"] * 100,
        info["rise"] * 100,
        info["qty"],
    ))


def check():
    info = snapshot()
    report(info, "check")
    buy = info["drop"] > DROP_FROM_HIGH
    sell = info["rise"] > RISE_FROM_OPEN and info["qty"] > 0
    log("would buy 1000 USD: %s; would sell 50%% of position: %s" % (buy, sell))
    log("check only: no order was placed")


def trade_loop():
    log("strategy A started in paper trade mode")
    while True:
        info = snapshot()
        report(info, "watch")
        state = load_state()
        hour = info["hour"]

        if info["drop"] > DROP_FROM_HIGH and state.get("bought_hour") != hour:
            submit_market("buy", notional=BUY_NOTIONAL)
            state["bought_hour"] = hour
            save_state(state)
        elif info["rise"] > RISE_FROM_OPEN and info["qty"] > 0 and state.get("sold_hour") != hour:
            sell_qty = info["qty"] * 0.5
            submit_market("sell", qty=("%.9f" % sell_qty).rstrip("0").rstrip("."))
            state["sold_hour"] = hour
            save_state(state)

        time.sleep(POLL_SECONDS)


def main():
    parser = argparse.ArgumentParser(description="Alpaca paper strategy A")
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
