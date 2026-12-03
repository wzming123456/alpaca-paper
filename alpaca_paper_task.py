"""Complete the 100-order exercise in Alpaca Paper and export JSON results."""

import argparse
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
import getpass
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

from alpaca_streams import Stream, StreamDisconnected, order_update


VERSION = "1.1.1"
PAPER = "https://paper-api.alpaca.markets"
DATA = "https://data.alpaca.markets"
SYMBOLS = "SPY,QQQ,AAPL,MSFT,NVDA,AMZN,GOOGL,META,TSLA,AMD".split(",")
COUNT = 100
STOCK_PLAN = {"symbol": "SPY", "qty": "0.10", "time_in_force": "day"}
CRYPTO_SYMBOLS = ("BTC/USD", "ETH/USD", "SOL/USD", "LTC/USD")
OUTPUT = Path(__file__).resolve().parent
WORK = Path(os.environ.get("ALPACA_PAPER_HOME", str(OUTPUT / ".local"))).expanduser().resolve()
STATE = WORK / "alpaca_paper_progress.json"
DOTENV = WORK / ".env"
KEY_NAMES = ("APCA_API_KEY_ID", "APCA_API_SECRET_KEY")
REPORT = WORK / "alpaca_paper_report.json"
TERMINAL = {"canceled", "expired", "rejected", "replaced", "suspended", "done_for_day"}
CHINA_TIME = timezone(timedelta(hours=8))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class HTTPFailure(RuntimeError):
    def __init__(self, method, path, status):
        self.status = status
        super().__init__(f"{method} {path}: HTTP {status}")


class API:
    def __init__(self, key, secret):
        self.headers = {
            "APCA-API-KEY-ID": key,
            "APCA-API-SECRET-KEY": secret,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        self.opener = build_opener(NoRedirect())

    def request(self, path, *, params=None, body=None, market_data=False):
        base = DATA if market_data else PAPER
        url = base + path + ("?" + urlencode(params) if params else "")
        method = "GET" if body is None else "POST"
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = Request(url, data=data, headers=self.headers, method=method)
        try:
            with self.opener.open(request, timeout=15) as response:
                return json.load(response, parse_float=str)
        except HTTPError as exc:
            raise HTTPFailure(method, path, exc.code) from None
        except (URLError, TimeoutError, OSError, ValueError):
            raise RuntimeError(f"{method} {path}: connection or response error") from None


def write_json(path, payload):
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as file:
        json.dump(payload, file, ensure_ascii=False, indent=2)
        file.write("\n")
        file.flush()
        os.fsync(file.fileno())
    temporary.replace(path)


def load_progress(account_id):
    if not STATE.exists():
        return {"account_id": account_id, "run_id": uuid4().hex, "orders": [], "pending": None}
    state = json.loads(STATE.read_text(encoding="utf-8"))
    if state["account_id"] != account_id:
        raise RuntimeError("Progress belongs to a different Paper account.")
    return state


def wait_for_market(api):
    announced_open = None
    while True:
        clock = api.request("/v2/clock")
        if clock["is_open"]:
            if announced_open is not None:
                print("美股已开盘，开始执行模拟订单。", flush=True)
            return
        next_open = clock["next_open"]
        try:
            open_time = datetime.fromisoformat(next_open.replace("Z", "+00:00"))
            display_time = open_time.astimezone(CHINA_TIME).strftime("北京时间 %Y-%m-%d %H:%M:%S")
            delay = min(60, max(2, (open_time - datetime.now(timezone.utc)).total_seconds()))
        except ValueError:
            display_time = next_open
            delay = 60
        if next_open != announced_open:
            print(f"美股休市，下次开盘 {display_time}。请保持窗口打开，开盘后自动下单。", flush=True)
            announced_open = next_open
        time.sleep(delay)


def choose_plan(api, account):
    if api.request("/v2/clock")["is_open"]:
        return STOCK_PLAN
    if account.get("crypto_status") not in (None, "ACTIVE", "APPROVED"):
        print(f"Paper crypto status: {account['crypto_status']}. Checking SPY instead.", flush=True)
        return STOCK_PLAN

    assets = api.request("/v2/assets", params={"status": "active", "asset_class": "crypto"})
    candidates = {a["symbol"]: a for a in assets if a.get("tradable") and a["symbol"] in CRYPTO_SYMBOLS}
    if not candidates:
        return STOCK_PLAN
    trades = api.request("/v1beta3/crypto/us/latest/trades", market_data=True,
                         params={"symbols": ",".join(candidates)})["trades"]
    budget = Decimal(account.get("non_marginable_buying_power") or account["cash"])
    for symbol in CRYPTO_SYMBOLS:
        if symbol not in candidates or symbol not in trades:
            continue
        asset = candidates[symbol]
        if not asset.get("min_order_size") or not asset.get("min_trade_increment"):
            continue
        minimum = Decimal(str(asset["min_order_size"]))
        step = Decimal(str(asset["min_trade_increment"]))
        price = Decimal(str(trades[symbol]["p"]))
        if min(minimum, step, price) <= 0:
            continue
        desired = max(Decimal("25") / price, minimum + step)
        qty = (desired / step).to_integral_value(rounding=ROUND_CEILING) * step
        if qty * price * Decimal("1.05") <= budget:
            print(f"美股休市，选择 {symbol}，每次买入约 {qty * price:.2f} 模拟美元。", flush=True)
            return {"symbol": symbol, "qty": format(qty, "f"), "time_in_force": "gtc",
                    "minimum": str(minimum), "step": str(step)}
    print("未找到余额和最小下单量均符合要求的候选币对，改为等待 SPY 开盘。", flush=True)
    return STOCK_PLAN


def position_quantity(api, symbol, field):
    for position in api.request("/v2/positions"):
        if position["symbol"].replace("/", "") == symbol.replace("/", ""):
            return Decimal(position.get(field) or position["qty"])
    return Decimal(0)


def order_quantity(api, state, plan, side):
    if "step" not in plan:
        wait_for_market(api)
        return plan["qty"]
    symbol = plan["symbol"]
    if side == "buy":
        state["crypto_baseline"] = str(position_quantity(api, symbol, "qty"))
        return plan["qty"]

    step = Decimal(plan["step"])
    minimum = Decimal(plan["minimum"])
    bought = Decimal(state["orders"][-1]["filled_qty"])
    baseline = Decimal(state["crypto_baseline"])
    for attempt in range(5):
        available = position_quantity(api, symbol, "qty_available") - baseline
        qty = (min(bought, available) / step).to_integral_value(rounding=ROUND_FLOOR) * step
        if qty >= minimum:
            return format(qty, "f")
        if attempt < 4:
            time.sleep(2)
    raise RuntimeError(f"{symbol}: 本次买入后可卖数量不足最小下单量，已暂停。")


def lookup_order(api, client_id):
    try:
        return api.request("/v2/orders:by_client_order_id", params={"client_order_id": client_id})
    except HTTPFailure as exc:
        if exc.status == 404:
            return None
        raise


def finished(order):
    return order is not None and order["status"] in TERMINAL.union({"filled"})


def wait_for_order(api, updates, client_id, order):
    deadline = time.monotonic() + 90
    reconnected = False
    while not finished(order) and time.monotonic() < deadline:
        try:
            for message in updates.receive(min(15, deadline - time.monotonic())):
                event_order = order_update(message)
                if event_order and event_order["client_order_id"] == client_id and finished(event_order):
                    return event_order
        except StreamDisconnected:
            updates.close()
            if reconnected:
                break
            reconnected = True
            print("订单流中断，正在重连并核对订单状态。", flush=True)
            try:
                updates.connect()
            except StreamDisconnected:
                break
            order = lookup_order(api, client_id)
    if finished(order):
        return order
    return lookup_order(api, client_id)


def complete_orders(api, state, updates):
    plan = state.get("plan", STOCK_PLAN)
    symbol = plan["symbol"]
    while len(state["orders"]) < COUNT:
        index = len(state["orders"])
        side = "buy" if index % 2 == 0 else "sell"
        client_id = f"paper100-{state['run_id']}-{index + 1:03d}"
        if state["pending"] is None:
            qty = order_quantity(api, state, plan, side)
            updates.connect()
            state["pending"] = client_id
            state["pending_qty"] = qty
            write_json(STATE, state)
            try:
                order = api.request("/v2/orders", body={
                    "symbol": symbol, "qty": qty, "side": side, "type": "market",
                    "time_in_force": plan["time_in_force"], "client_order_id": client_id,
                })
            except RuntimeError as exc:
                print(f"{exc}. Checking order {client_id} before proceeding.", flush=True)
                order = lookup_order(api, client_id)
        elif state["pending"] != client_id:
            raise RuntimeError("Saved progress does not match the pending order.")
        else:
            qty = state.get("pending_qty", STOCK_PLAN["qty"])
            updates.connect()
            order = lookup_order(api, client_id)
        order = wait_for_order(api, updates, client_id, order)
        status = order["status"] if order else "unconfirmed"
        if status != "filled":
            raise RuntimeError(f"Order {client_id} is {status}. Check it before sending more orders.")
        if (order["client_order_id"] != client_id
                or order["symbol"].replace("/", "") != symbol.replace("/", "")
                or order["side"] != side or Decimal(order["filled_qty"]) != Decimal(qty)):
            raise RuntimeError(f"Unexpected fill details for {client_id}.")

        fields = ("id", "client_order_id", "symbol", "side", "status",
                  "filled_qty", "filled_avg_price", "filled_at")
        state["orders"].append({field: order[field] for field in fields})
        state["pending"] = None
        state.pop("pending_qty", None)
        write_json(STATE, state)
        print(f"{index + 1:03d}/{COUNT} filled: {side} {qty} {symbol} @ {order['filled_avg_price']}", flush=True)
        time.sleep(1.1)


def account_snapshot(api):
    account = api.request("/v2/account")
    fields = ("status", "currency", "cash", "buying_power", "equity", "last_equity", "trading_blocked")
    snapshot = {field: account.get(field) for field in fields}
    snapshot["equity_change_since_previous_close"] = str(
        Decimal(account["equity"]) - Decimal(account["last_equity"])
    )
    positions = api.request("/v2/positions")
    fields = ("symbol", "qty", "side", "market_value", "avg_entry_price", "current_price", "unrealized_pl")
    snapshot["positions"] = [{field: position.get(field) for field in fields} for position in positions]
    return snapshot


def latest_prices(api, symbols=SYMBOLS, *, crypto=False):
    path = "/v1beta3/crypto/us/latest/trades" if crypto else "/v2/stocks/trades/latest"
    params = {"symbols": ",".join(symbols)}
    if not crypto:
        params["feed"] = "iex"
    trades = api.request(path, market_data=True, params=params)["trades"]
    return [{"symbol": symbol, "price_usd": trades[symbol]["p"], "trade_time": trades[symbol]["t"]}
            for symbol in symbols if symbol in trades]


def beijing_time(value):
    if not value:
        return "-"
    value = re.sub(r"\.\d+", "", value.replace("Z", "+00:00"))
    return datetime.fromisoformat(value).astimezone(CHINA_TIME).strftime("%m-%d %H:%M:%S")


def show_account(account):
    print("\n[账户信息与盈亏]")
    print(f"状态 {account['status']} | 币种 {account['currency']} | 持仓 {len(account['positions'])} 项")
    print(f"现金 {Decimal(account['cash']):,.2f} | 购买力 {Decimal(account['buying_power']):,.2f} | 净值 {Decimal(account['equity']):,.2f}")
    print(f"净值较前收 {Decimal(account['equity_change_since_previous_close']):+,.2f} USD")
    for position in account["positions"]:
        print(f"  {position['symbol']} {position['side']} {position['qty']} | 浮动盈亏 {position['unrealized_pl']} USD")


def show_fills(history):
    if not history:
        print("没有成交记录。")
        return
    print("北京时间       标的       方向     数量           成交价")
    for fill in history:
        side = {"buy": "买入", "sell": "卖出"}.get(fill["side"], fill["side"])
        qty = format(Decimal(fill['qty']).normalize(), "f")
        price = format(Decimal(fill['price']).normalize(), "f")
        print(f"{beijing_time(fill['transaction_time'])}  {fill['symbol']:<9}  {side}  {qty:>12}  {price:>14}")


def show_prices(rows):
    print("标的           成交价  币种  北京时间")
    for row in rows:
        price = format(Decimal(str(row['price_usd'])).normalize(), "f")
        currency = row['symbol'].split("/")[-1] if "/" in row['symbol'] else "USD"
        print(f"{row['symbol']:<9} {price:>11}  {currency:<4}  {beijing_time(row['trade_time'])}")


def print_report(report):
    print("\n=== Alpaca Paper 模拟交易报告（时间为北京时间） ===")
    print(f"数据读取时间 {beijing_time(report['as_of_utc'])}")
    account = report.get("account")
    if account:
        show_account(account)
        batch = Decimal(report['batch_paired_gross_pnl_usd_before_fees'])
        print(f"本批配对盈亏（费用前） {batch:+,.2f} USD")

    history = report.get("latest_100_fill_activities", [])
    print(f"\n[交易历史] 本批全额成交 {report['filled_orders']}/{report['target_filled_orders']} 笔 | 账户成交记录 {len(history)} 条")
    if history:
        print("最近 5 条")
        show_fills(history[:5])

    prices = report.get("latest_prices", [])
    print(f"\n[最新成交价] {len(prices)}/{len(SYMBOLS)} 个标的 | {report['price_feed'].upper()}")
    show_prices(prices)
    print()


def export_report(api, state, trade_error):
    orders = state["orders"]
    pairs = zip(orders[::2], orders[1::2])
    pnl = sum((Decimal(sell["filled_avg_price"]) - Decimal(buy["filled_avg_price"]))
              * Decimal(sell["filled_qty"]) for buy, sell in pairs)
    report = {
        "environment": "paper",
        "as_of_utc": datetime.now(timezone.utc).isoformat(),
        "target_filled_orders": COUNT,
        "filled_orders": len(orders),
        "batch_symbol": state.get("plan", STOCK_PLAN)["symbol"] if orders or state.get("plan") else None,
        "batch_paired_gross_pnl_usd_before_fees": str(pnl),
        "batch_orders": orders,
        "pending_client_order_id": state["pending"],
        "price_feed": "iex",
        "errors": {"orders": trade_error} if trade_error else {},
    }
    sections = {
        "account": lambda: account_snapshot(api),
        "latest_100_fill_activities": lambda: api.request(
            "/v2/account/activities/FILL", params={"page_size": 100, "direction": "desc"}),
        "latest_prices": lambda: latest_prices(api),
    }
    for name, fetch in sections.items():
        try:
            report[name] = fetch()
        except RuntimeError as exc:
            report["errors"][name] = str(exc)
    available = {row["symbol"] for row in report.get("latest_prices", [])}
    report["missing_price_symbols"] = [symbol for symbol in SYMBOLS if symbol not in available]
    write_json(REPORT, report)
    print_report(report)
    print(f"Report: {REPORT}", flush=True)
    print(f"Filled orders: {len(orders)}/{COUNT}. Prices: {len(available)}/{len(SYMBOLS)}.", flush=True)
    for name, error in report["errors"].items():
        print(f"{name}: {error}", file=sys.stderr)
    return 1 if report["errors"] or report["missing_price_symbols"] else 0


def run(api, mode, account):
    state = load_progress(account["id"])
    trade_error = None
    if mode == "trade" and len(state["orders"]) < COUNT:
        try:
            if account["trading_blocked"]:
                raise RuntimeError("This Paper account is blocked from trading.")
            fresh = not state["orders"] and not state["pending"]
            if fresh:
                state["plan"] = choose_plan(api, account)
            plan = state.get("plan", STOCK_PLAN)
            if plan["symbol"] == "SPY" and fresh:
                asset = api.request("/v2/assets/SPY")
                if not asset["tradable"] or not asset["fractionable"]:
                    raise RuntimeError("This Paper account cannot trade fractional SPY orders.")
                positions = api.request("/v2/positions")
                if any(p["symbol"] == "SPY" and p["side"] == "short" for p in positions):
                    raise RuntimeError("The account already holds a short SPY position.")
            with Stream(api) as updates:
                complete_orders(api, state, updates)
        except RuntimeError as exc:
            trade_error = str(exc)
    return export_report(api, state, trade_error)


def read_credentials():
    values = {}
    if DOTENV.is_file():
        for line in DOTENV.read_text(encoding="utf-8-sig").splitlines():
            name, separator, value = line.strip().partition("=")
            if separator and name.strip() in KEY_NAMES:
                value = value.strip()
                if len(value) >= 2 and value[0] in "\"'" and value[-1] == value[0]:
                    value = value[1:-1]
                values[name.strip()] = value
    else:
        values = os.environ
    return tuple(values.get(name, "").strip() for name in KEY_NAMES)


def save_credentials(key, secret):
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=DOTENV.parent,
                            prefix=".env-", delete=False) as file:
        temporary = Path(file.name)
        try:
            for name, value in zip(KEY_NAMES, (key, secret)):
                file.write(f"{name}={value}\n")
            file.flush()
        except BaseException:
            file.close()
            temporary.unlink()
            raise
    try:
        temporary.replace(DOTENV)
    finally:
        if temporary.exists():
            temporary.unlink()


def authenticate(*, save=False, replace=False):
    saved_key, saved_secret = ("", "") if replace else read_credentials()
    interactive = sys.stdin.isatty()
    for attempt in range(3):
        if attempt == 0 and saved_key and saved_secret:
            key, secret = saved_key, saved_secret
        elif interactive:
            key = getpass.getpass("Paper API Key ID: ").strip()
            secret = getpass.getpass("Paper API Secret: ").strip()
        else:
            raise RuntimeError("需要 Paper Key ID 和 Secret。请在本机终端打开启动器输入。")
        if not key or not secret:
            print("Key ID 和 Secret 都需要填写。", file=sys.stderr)
            continue
        if any(not re.fullmatch(r"[A-Za-z0-9_-]+", value) for value in (key, secret)):
            print("密钥格式无效，请分别输入 Key ID 和 Secret。", file=sys.stderr)
            continue

        api = API(key, secret)
        try:
            account = api.request("/v2/account")
        except HTTPFailure as exc:
            if exc.status != 401:
                raise
            message = "Alpaca 拒绝了认证（401）。请在 Paper Trading 面板获取同一次生成的 Key ID 和 Secret。"
            if not interactive or attempt == 2:
                raise RuntimeError(message) from None
            print(message + " 请重新输入。", file=sys.stderr)
        else:
            print("Paper 账户认证成功。", flush=True)
            if save and (attempt > 0 or replace or not (saved_key and saved_secret) or not DOTENV.is_file()):
                save_credentials(key, secret)
                print(f"密钥已保存到 {DOTENV}。")
            return api, account

    raise RuntimeError("未能完成 Paper 账户认证。")


def symbol_code(value):
    symbol = value.strip().upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,14}(?:/[A-Z0-9]{2,10})?", symbol):
        raise ValueError("请输入标的代码，例如 AAPL、SPY 或 BTC/USD。")
    return symbol


def positive_decimal(value):
    if not re.fullmatch(r"(?:\d{1,12}(?:\.\d{1,9})?|\.\d{1,9})", value) or Decimal(value) <= 0:
        raise ValueError("请输入有效的正数（最多 9 位小数）。")
    return format(Decimal(value), "f")


def read_symbols(prompt, default):
    raw = input(prompt).strip()
    return list(dict.fromkeys(symbol_code(value) for value in re.split(r"[,，\s]+", raw) if value)) or default


def console_prices(api):
    symbols = read_symbols("标的代码，用逗号或空格分隔，直接回车查看默认 10 个标的：", SYMBOLS)
    for crypto in (False, True):
        selected = [symbol for symbol in symbols if ("/" in symbol) == crypto]
        if not selected:
            continue
        try:
            rows = latest_prices(api, selected, crypto=crypto)
        except RuntimeError as exc:
            print(f"{', '.join(selected)} 查询失败：{exc}")
            continue
        print("\n[加密货币 · Alpaca US]" if crypto else "\n[美股及 ETF · IEX]")
        show_prices(rows)
        received = {row["symbol"] for row in rows}
        missing = [symbol for symbol in selected if symbol not in received]
        if missing:
            print("未返回成交价：" + ", ".join(missing))


def console_order(api):
    symbol = symbol_code(input("标的代码（例如 AAPL 或 BTC/USD）："))
    side = {"1": "buy", "2": "sell"}.get(input("方向 [1] 买入 [2] 卖出：").strip())
    kind = {"1": "market", "2": "limit"}.get(input("类型 [1] 市价 [2] 限价：").strip())
    if not side or not kind:
        raise ValueError("方向和类型请选择 1 或 2。")
    body = {
        "symbol": symbol, "side": side, "type": kind,
        "qty": positive_decimal(input("数量（股数或币数）：").strip()),
        "time_in_force": "gtc" if "/" in symbol else "day",
        "client_order_id": f"paper-cli-{uuid4().hex}",
    }
    if kind == "limit":
        body["limit_price"] = positive_decimal(input("限价：").strip())
    print(f"Paper 模拟订单 | {symbol} {side.upper()} {body['qty']} | {kind} | {body['time_in_force']}")
    if kind == "limit":
        print(f"限价 {body['limit_price']}")
    if input("输入 YES 提交，直接回车返回：").strip().upper() != "YES":
        print("已取消操作。")
        return
    print(f"客户端订单号 {body['client_order_id']}", flush=True)
    try:
        order = api.request("/v2/orders", body=body)
    except RuntimeError as exc:
        raise RuntimeError(f"{exc}。重复提交前，请在菜单 5 用上述订单号查询状态。") from exc
    show_orders([order])


def show_orders(orders):
    if not orders:
        print("没有订单记录。")
    for order in orders:
        print(f"{order['symbol']} {order['side']} | 状态 {order['status']} | 已成交 {order.get('filled_qty')}"
              f" | 均价 {order.get('filled_avg_price') or '-'} | 客户端订单号 {order['client_order_id']}")


def show_market_watch(symbols, trades, quotes, status):
    now = datetime.now(CHINA_TIME).strftime("%H:%M:%S")
    for symbol in symbols:
        trade = trades.get(symbol)
        quote = quotes.get(symbol)
        price = (f"{trade['p']}（{trade['source']} {beijing_time(trade['t'])}）"
                 if trade else "等待成交数据")
        bid_ask = (f"买一 {quote['bp']} / 卖一 {quote['ap']}（WS {beijing_time(quote['t'])}）"
                   if quote else "等待买卖报价")
        print(f"{now} | {symbol} | 成交价 {price} | {bid_ask} | {status}", flush=True)


def watch_market(api, symbols):
    trades = {}
    quotes = {}
    print("正在读取初始价格，随后连接 WebSocket。按 Ctrl+C 返回菜单。", flush=True)
    try:
        for row in latest_prices(api, symbols, crypto="/" in symbols[0]):
            trades[row["symbol"]] = {"p": row["price_usd"], "t": row["trade_time"], "source": "REST"}
    except RuntimeError as exc:
        print(f"初始价格查询失败，继续尝试订阅：{exc}", flush=True)
    except KeyboardInterrupt:
        print("\n已取消行情查询。")
        return
    show_market_watch(symbols, trades, quotes, "连接中")

    try:
        with Stream(api, symbols) as stream:
            retry_delay = 2
            while True:
                try:
                    stream.connect()
                    print("已订阅成交及买卖报价。", flush=True)
                    next_display = time.monotonic()
                    received_update = False
                    while True:
                        now = time.monotonic()
                        if now >= next_display:
                            status = "已连接" if received_update else "已连接，等待本次订阅首条行情"
                            show_market_watch(symbols, trades, quotes, status)
                            next_display = now + 2
                        for message in stream.receive(next_display - now):
                            symbol = message.get("S")
                            if symbol not in symbols:
                                continue
                            if message.get("T") == "t":
                                trades[symbol] = {**message, "source": "WS"}
                                received_update = True
                            elif message.get("T") == "q":
                                quotes[symbol] = message
                                received_update = True
                        stream.check_heartbeat()
                        if received_update:
                            retry_delay = 2
                except StreamDisconnected as exc:
                    stream.close()
                    show_market_watch(symbols, trades, quotes, f"{exc} {retry_delay} 秒后重连")
                    time.sleep(retry_delay)
                    retry_delay = min(retry_delay * 2, 30)
    except KeyboardInterrupt:
        print("\n已关闭行情订阅。")


def watch_orders(api):
    with Stream(api) as stream:
        try:
            stream.connect()
            print("已订阅 Paper 订单更新。等待新事件，按 Ctrl+C 返回菜单。", flush=True)
            while True:
                try:
                    messages = stream.receive(15)
                except StreamDisconnected:
                    stream.close()
                    print("连接中断，正在重新订阅。", flush=True)
                    time.sleep(2)
                    stream.connect()
                    print("断线后用 REST 核对最近 10 笔订单：")
                    show_orders(api.request("/v2/orders", params={"status": "all", "limit": 10, "direction": "desc"}))
                    continue
                for message in messages:
                    order = order_update(message)
                    if order:
                        print(f"事件 {message['data']['event']}", flush=True)
                        show_orders([order])
        except KeyboardInterrupt:
            print("\n已关闭订阅。")


def console():
    api, _ = authenticate(save=True)
    while True:
        print(f"\n=== Alpaca Paper 控制台 v{VERSION} ===")
        print("[1] 账户与持仓  [2] 下单  [3] 查看价格  [4] 成交历史")
        print("[5] 查询订单  [6] 更换密钥  [7] 实时行情  [8] 订单推送  [0] 退出")
        try:
            action = input("请选择：").strip()
            if action == "0":
                return 0
            if action == "1":
                show_account(account_snapshot(api))
            elif action == "2":
                console_order(api)
            elif action == "3":
                console_prices(api)
            elif action == "4":
                show_fills(api.request("/v2/account/activities/FILL", params={"page_size": 20, "direction": "desc"}))
            elif action == "5":
                client_id = input("客户端订单号（回车查看最近 10 笔）：").strip()
                if client_id:
                    show_orders([api.request("/v2/orders:by_client_order_id", params={"client_order_id": client_id})])
                else:
                    show_orders(api.request("/v2/orders", params={"status": "all", "limit": 10, "direction": "desc"}))
            elif action == "6":
                api, _ = authenticate(save=True, replace=True)
            elif action == "7":
                symbols = read_symbols("实时标的（同次选择美股或币对，默认 BTC/USD）：", ["BTC/USD"])
                if any("/" in symbol for symbol in symbols) and not all("/" in symbol for symbol in symbols):
                    raise ValueError("美股和加密货币使用两个行情源，请分开订阅。")
                watch_market(api, symbols)
            elif action == "8":
                watch_orders(api)
            else:
                print("请选择菜单中的数字。")
        except (RuntimeError, ValueError, OSError) as exc:
            print(f"操作未完成：{exc}", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    parser.add_argument("mode", choices=("report", "trade", "saved", "console"), help="console opens the interactive Paper menu")
    mode = parser.parse_args().mode
    if mode == "saved":
        if not REPORT.is_file():
            raise RuntimeError("还没有保存的报告。请先运行菜单中的 1 或 2。")
        print_report(json.loads(REPORT.read_text(encoding="utf-8")))
        return 0
    WORK.mkdir(parents=True, exist_ok=True)
    if mode == "console":
        return console()
    with (WORK / "alpaca_paper.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError("Another copy is running.") from None
        api, account = authenticate()
        return run(api, mode, account)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, OSError, KeyboardInterrupt, EOFError) as exc:
        print(str(exc) or "Interrupted. Rerun to check the saved order before continuing.", file=sys.stderr)
        sys.exit(1)
