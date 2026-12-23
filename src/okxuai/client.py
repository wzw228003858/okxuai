"""OKX REST client with demo / live header support."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from typing import Any, Optional
from urllib.parse import urlencode

import requests


def _explicit_proxy_url() -> str:
    """Local Clash / explicit proxy only — ignore broken system WinHTTP proxies."""
    for k in ("OKX_HTTPS_PROXY", "OKX_HTTP_PROXY", "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):
        v = (os.environ.get(k) or "").strip()
        if v:
            return v
    return ""


class OkxClient:
    def __init__(
        self,
        api_key: str,
        api_secret: str,
        passphrase: str,
        *,
        base_url: str = "https://www.okx.com",
        demo: bool = False,
        timeout: float = 30.0,
    ) -> None:
        self.api_key = api_key
        self.api_secret = api_secret
        self.passphrase = passphrase
        self.base_url = base_url.rstrip("/")
        self.demo = demo
        self.timeout = timeout
        self.session = requests.Session()
        # Avoid broken system proxies hanging OKX requests on some Windows setups.
        # When an explicit proxy env is set (Clash etc.), pin it on the session.
        proxy = _explicit_proxy_url()
        if proxy:
            self.session.trust_env = False
            self.session.proxies = {"http": proxy, "https": proxy}
        else:
            self.session.trust_env = False

    def _timestamp(self) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())

    def _sign(self, ts: str, method: str, path: str, body: str) -> str:
        msg = f"{ts}{method.upper()}{path}{body}"
        dig = hmac.new(
            self.api_secret.encode(), msg.encode(), hashlib.sha256
        ).digest()
        return base64.b64encode(dig).decode()

    def request(
        self,
        method: str,
        path: str,
        params: Optional[dict] = None,
        body: Optional[dict] = None,
        *,
        auth: bool = True,
        retries: int = 6,
    ) -> dict[str, Any]:
        method = method.upper()
        query = ""
        if params:
            query = "?" + urlencode({k: v for k, v in params.items() if v is not None})
        full_path = path + query
        body_str = json.dumps(body) if body is not None else ""
        url = self.base_url + full_path
        last_err: Optional[Exception] = None
        for attempt in range(max(1, int(retries))):
            headers = {"Content-Type": "application/json"}
            if auth:
                ts = self._timestamp()
                headers.update(
                    {
                        "OK-ACCESS-KEY": self.api_key,
                        "OK-ACCESS-SIGN": self._sign(ts, method, full_path, body_str),
                        "OK-ACCESS-TIMESTAMP": ts,
                        "OK-ACCESS-PASSPHRASE": self.passphrase,
                    }
                )
                if self.demo:
                    headers["x-simulated-trading"] = "1"
            try:
                resp = self.session.request(
                    method,
                    url,
                    headers=headers,
                    data=body_str or None,
                    timeout=self.timeout,
                )
                try:
                    data = resp.json()
                except Exception:
                    resp.raise_for_status()
                    raise
                if resp.status_code >= 400:
                    raise RuntimeError(f"HTTP {resp.status_code}: {data}")
                if str(data.get("code", "0")) != "0":
                    raise RuntimeError(
                        f"OKX error code={data.get('code')} msg={data.get('msg')} data={data.get('data')}"
                    )
                return data
            except Exception as e:
                last_err = e
                # SSL / connection flaps — new session + backoff
                try:
                    self.session.close()
                except Exception:
                    pass
                self.session = requests.Session()
                proxy = _explicit_proxy_url()
                if proxy:
                    self.session.trust_env = False
                    self.session.proxies = {"http": proxy, "https": proxy}
                else:
                    # Alternate proxy modes across retries (some networks need env proxy).
                    self.session.trust_env = bool(attempt % 2)
                if attempt + 1 >= retries:
                    break
                time.sleep(0.8 * (attempt + 1) + 0.2)
        assert last_err is not None
        raise last_err

    # ---- market (public) ----
    def get_ticker(self, inst_id: str) -> dict:
        return self.request("GET", "/api/v5/market/ticker", {"instId": inst_id}, auth=False)

    def get_candles(self, inst_id: str, bar: str = "1D", limit: int = 7) -> dict:
        return self.request(
            "GET",
            "/api/v5/market/candles",
            {"instId": inst_id, "bar": bar, "limit": str(limit)},
            auth=False,
        )

    # ---- account ----
    def get_balance(self, ccy: Optional[str] = None) -> dict:
        params = {"ccy": ccy} if ccy else None
        return self.request("GET", "/api/v5/account/balance", params)

    # ---- grid bot ----
    def grid_orders_pending(self, algo_ord_type: str = "contract_grid", inst_id: Optional[str] = None) -> dict:
        params = {"algoOrdType": algo_ord_type}
        if inst_id:
            params["instId"] = inst_id
        return self.request("GET", "/api/v5/tradingBot/grid/orders-algo-pending", params)

    def grid_order_details(self, algo_ord_type: str, algo_id: str) -> dict:
        return self.request(
            "GET",
            "/api/v5/tradingBot/grid/orders-algo-details",
            {"algoOrdType": algo_ord_type, "algoId": algo_id},
        )

    def grid_sub_orders(self, algo_ord_type: str, algo_id: str, order_type: str = "live") -> dict:
        # type: live | filled
        return self.request(
            "GET",
            "/api/v5/tradingBot/grid/sub-orders",
            {"algoOrdType": algo_ord_type, "algoId": algo_id, "type": order_type},
        )

    def grid_create(self, payload: dict) -> dict:
        return self.request("POST", "/api/v5/tradingBot/grid/order-algo", body=payload)

    def grid_stop(self, algo_id: str, inst_id: str, algo_ord_type: str, stop_type: str = "1") -> dict:
        return self.request(
            "POST",
            "/api/v5/tradingBot/grid/stop-order-algo",
            body=[
                {
                    "algoId": algo_id,
                    "instId": inst_id,
                    "algoOrdType": algo_ord_type,
                    "stopType": stop_type,
                }
            ],
        )

    # ---- trade / account ops ----
    def get_account_config(self) -> dict:
        return self.request("GET", "/api/v5/account/config")

    def get_instrument(self, inst_id: str, inst_type: str = "SWAP") -> dict:
        data = self.request(
            "GET",
            "/api/v5/public/instruments",
            {"instType": inst_type, "instId": inst_id},
            auth=False,
        )
        rows = data.get("data") or []
        if not rows:
            raise RuntimeError(f"instrument not found: {inst_id}")
        return rows[0]

    def set_leverage(self, body: dict) -> dict:
        return self.request("POST", "/api/v5/account/set-leverage", body=body)

    def get_positions(
        self,
        inst_id: Optional[str] = None,
        *,
        inst_type: Optional[str] = None,
    ) -> dict:
        params: dict[str, str] = {}
        if inst_id:
            params["instId"] = inst_id
        if inst_type:
            params["instType"] = inst_type
        return self.request("GET", "/api/v5/account/positions", params or None)

    def get_orders_pending(
        self,
        *,
        inst_type: str = "SWAP",
        inst_id: Optional[str] = None,
    ) -> dict:
        params: dict[str, str] = {"instType": inst_type}
        if inst_id:
            params["instId"] = inst_id
        return self.request("GET", "/api/v5/trade/orders-pending", params)

    def place_order(self, body: dict) -> dict:
        # No blind retries: timeout after accept can duplicate fills
        return self.request("POST", "/api/v5/trade/order", body=body, retries=1)

    def place_batch(self, orders: list[dict]) -> dict:
        return self.request("POST", "/api/v5/trade/batch-orders", body=orders, retries=1)

    def cancel_order(
        self,
        inst_id: str,
        *,
        ord_id: Optional[str] = None,
        cl_ord_id: Optional[str] = None,
    ) -> dict:
        body: dict[str, str] = {"instId": inst_id}
        if ord_id:
            body["ordId"] = ord_id
        if cl_ord_id:
            body["clOrdId"] = cl_ord_id
        return self.request("POST", "/api/v5/trade/cancel-order", body=body, retries=2)

    def cancel_batch(self, orders: list[dict]) -> dict:
        return self.request(
            "POST", "/api/v5/trade/cancel-batch-orders", body=orders, retries=2
        )

    def close_position(
        self,
        inst_id: str,
        *,
        mgn_mode: str = "cross",
        pos_side: Optional[str] = None,
        auto_cancel: bool = True,
    ) -> dict:
        body: dict[str, Any] = {
            "instId": inst_id,
            "mgnMode": mgn_mode,
            "autoCxl": str(auto_cancel).lower(),
        }
        if pos_side:
            body["posSide"] = pos_side
        # close-position is not idempotent; do not retry on timeout
        return self.request("POST", "/api/v5/trade/close-position", body=body, retries=1)

    def get_order(
        self,
        inst_id: str,
        *,
        ord_id: Optional[str] = None,
        cl_ord_id: Optional[str] = None,
    ) -> dict:
        params: dict[str, str] = {"instId": inst_id}
        if ord_id:
            params["ordId"] = ord_id
        if cl_ord_id:
            params["clOrdId"] = cl_ord_id
        return self.request("GET", "/api/v5/trade/order", params=params)

    def get_fills(
        self,
        *,
        inst_type: str = "SWAP",
        inst_id: Optional[str] = None,
        limit: int = 50,
    ) -> dict:
        """Recent fills (last ~3 days). Used to detect SL vs TP after flat."""
        params: dict[str, str] = {
            "instType": inst_type,
            "limit": str(max(1, min(100, int(limit)))),
        }
        if inst_id:
            params["instId"] = inst_id
        return self.request("GET", "/api/v5/trade/fills", params)

    def get_positions_history(
        self,
        *,
        inst_type: str = "SWAP",
        inst_id: Optional[str] = None,
        limit: int = 20,
        after: Optional[str] = None,
        before: Optional[str] = None,
    ) -> dict:
        """Closed position history (last ~3 months). closeAvgPx for exit-price fallback."""
        params: dict[str, str] = {
            "instType": inst_type,
            "limit": str(max(1, min(100, int(limit)))),
        }
        if inst_id:
            params["instId"] = inst_id
        if after:
            params["after"] = after
        if before:
            params["before"] = before
        return self.request("GET", "/api/v5/account/positions-history", params)

    def get_orders_algo_history(
        self,
        *,
        ord_type: str = "conditional,oco",
        state: str = "effective",
        inst_type: str = "SWAP",
        inst_id: Optional[str] = None,
        limit: int = 100,
    ) -> dict:
        """Triggered algo orders (TP/SL). actualSide is tp or sl when state=effective."""
        params: dict[str, str] = {
            "ordType": ord_type,
            "state": state,
            "instType": inst_type,
            "limit": str(max(1, min(100, int(limit)))),
        }
        if inst_id:
            params["instId"] = inst_id
        return self.request("GET", "/api/v5/trade/orders-algo-history", params)

    def get_orders_algo_pending(
        self,
        *,
        inst_type: str = "SWAP",
        inst_id: Optional[str] = None,
        ord_type: str = "conditional",
    ) -> dict:
        """Pending conditional / OCO / trigger algos (attached TP/SL after fill)."""
        params: dict[str, str] = {"instType": inst_type, "ordType": ord_type}
        if inst_id:
            params["instId"] = inst_id
        return self.request("GET", "/api/v5/trade/orders-algo-pending", params)

    def amend_algo_order(self, body: dict) -> dict:
        """Amend pending algo TP/SL (OKX /api/v5/trade/amend-algos)."""
        return self.request("POST", "/api/v5/trade/amend-algos", body=[body], retries=1)

    def place_algo_order(self, body: dict) -> dict:
        return self.request("POST", "/api/v5/trade/order-algo", body=body, retries=1)

    def cancel_algo_order(
        self,
        inst_id: str,
        *,
        algo_id: Optional[str] = None,
        algo_cl_ord_id: Optional[str] = None,
    ) -> dict:
        row: dict[str, str] = {"instId": inst_id}
        if algo_id:
            row["algoId"] = algo_id
        if algo_cl_ord_id:
            row["algoClOrdId"] = algo_cl_ord_id
        return self.request("POST", "/api/v5/trade/cancel-algos", body=[row], retries=2)
