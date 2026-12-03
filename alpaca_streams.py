"""Alpaca WebSocket subscriptions for Paper orders and market data."""

import json
import time


PAPER_ORDERS = "wss://paper-api.alpaca.markets/stream"
STOCK_TRADES = "wss://stream.data.alpaca.markets/v2/iex"
CRYPTO_TRADES = "wss://stream.data.alpaca.markets/v1beta3/crypto/us"


class StreamDisconnected(RuntimeError):
    pass


class Stream:
    def __init__(self, api, symbols=None):
        try:
            import websocket
        except ImportError:
            raise RuntimeError("请先运行 python -m pip install -r requirements.txt 安装 WebSocket 依赖。") from None
        self.websocket = websocket
        self.api = api
        self.symbols = symbols
        self.socket = None
        self.last_frame_at = None
        self.ping_sent_at = None
        self.url = PAPER_ORDERS if symbols is None else (CRYPTO_TRADES if "/" in symbols[0] else STOCK_TRADES)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        if self.socket is not None:
            self.socket.shutdown()
            self.socket = None
        self.last_frame_at = None
        self.ping_sent_at = None

    def _send(self, payload):
        self.socket.send(json.dumps(payload))

    def receive(self, timeout):
        self.socket.settimeout(max(0.01, timeout))
        try:
            opcode, frame = self.socket.recv_data(control_frame=True)
        except self.websocket.WebSocketTimeoutException:
            return []
        except (self.websocket.WebSocketException, OSError):
            raise StreamDisconnected("WebSocket 连接已断开。") from None
        if opcode == self.websocket.ABNF.OPCODE_CLOSE:
            raise StreamDisconnected("WebSocket 已关闭。")
        self.last_frame_at = time.monotonic()
        self.ping_sent_at = None
        if opcode in (self.websocket.ABNF.OPCODE_PING, self.websocket.ABNF.OPCODE_PONG):
            return []
        try:
            decoded = json.loads(frame, parse_float=str)
        except (ValueError, UnicodeError):
            raise StreamDisconnected("WebSocket 返回了无法解析的消息。") from None
        messages = decoded if isinstance(decoded, list) else [decoded]
        for message in messages:
            if message.get("T") == "error":
                code = message.get("code")
                if self.symbols and code in (407, 500):
                    raise StreamDisconnected(f"行情 WebSocket 暂时中断（代码 {code}）。")
                raise RuntimeError(f"行情 WebSocket 拒绝请求（代码 {code}）。")
            if message.get("stream") == "authorization" and message.get("data", {}).get("status") == "unauthorized":
                raise RuntimeError("Paper WebSocket 认证失败。")
        return messages

    def check_heartbeat(self):
        now = time.monotonic()
        if self.ping_sent_at is not None:
            if now - self.ping_sent_at >= 10:
                raise StreamDisconnected("行情 WebSocket 心跳超时。")
            return
        if now - self.last_frame_at < 20:
            return
        try:
            self.socket.ping()
        except (self.websocket.WebSocketException, OSError):
            raise StreamDisconnected("行情 WebSocket 心跳发送失败。") from None
        self.ping_sent_at = now

    def _expect(self, predicate):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if any(predicate(message) for message in self.receive(deadline - time.monotonic())):
                return
        raise StreamDisconnected("等待 WebSocket 确认超时。")

    def connect(self):
        if self.socket is not None:
            return
        try:
            self.socket = self.websocket.create_connection(self.url, timeout=10, redirect_limit=0,
                                                           header={"Content-Type": "application/json"})
            self._send({"action": "auth", "key": self.api.headers["APCA-API-KEY-ID"],
                        "secret": self.api.headers["APCA-API-SECRET-KEY"]})
            if self.symbols is None:
                self._expect(lambda m: m.get("stream") == "authorization" and m["data"].get("status") == "authorized")
                self._send({"action": "listen", "data": {"streams": ["trade_updates"]}})
                self._expect(lambda m: m.get("stream") == "listening" and "trade_updates" in m["data"].get("streams", []))
            else:
                self._expect(lambda m: m.get("T") == "success" and m.get("msg") == "authenticated")
                self._send({"action": "subscribe", "trades": self.symbols, "quotes": self.symbols})
                self._expect(lambda m: m.get("T") == "subscription" and all(
                    set(self.symbols) <= set(m.get(channel, [])) for channel in ("trades", "quotes")))
        except (self.websocket.WebSocketException, OSError):
            self.close()
            raise StreamDisconnected("无法连接 Alpaca WebSocket。") from None
        except BaseException:
            self.close()
            raise


def order_update(message):
    if message.get("stream") == "trade_updates":
        return message["data"].get("order")
    return None
