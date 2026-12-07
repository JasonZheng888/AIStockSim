"""Anonymous public market adapters; sessions belong to their worker thread."""
import datetime as dt
import json
import math
import re
from typing import Any
import requests
from .models import Quote, MoneyFlow, DailyKLine, IntradayPoint
from .securities import normalize_code


def eastmoney_secid(code: str) -> str | None:
    norm = normalize_code(code)
    if not norm:
        return None
    if norm.startswith("hk"):
        return "116." + norm[2:].zfill(5)
    market = "1" if norm.startswith("sh") else "0"
    return market + "." + norm[-6:]


class QuoteService:
    def __init__(self) -> None:
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "Mozilla/5.0"})

    def fetch(self, codes: list[str]) -> dict[str, Quote]:
        requested = []
        for code in codes:
            norm = normalize_code(code)
            if norm and norm not in requested:
                requested.append(norm)
        if not requested:
            return {}

        quotes: dict[str, Quote] = {}
        self._fetch_hk_eastmoney([c for c in requested if c.startswith("hk")], quotes)
        missing = [c for c in requested if c not in quotes]
        self._fetch_sina(missing, quotes)
        return quotes

    def fetch_money_flows(self, codes: list[str]) -> dict[str, MoneyFlow]:
        flows: dict[str, MoneyFlow] = {}
        requested: list[str] = []
        for code in codes:
            norm = normalize_code(code)
            if norm and not norm.startswith("hk") and norm not in requested:
                requested.append(norm)
        for code in requested:
            flow = self._fetch_money_flow(code)
            if flow:
                flows[code] = flow
        return flows

    def fetch_daily_klines(self, codes: list[str], limit: int = 1000000) -> dict[str, list[DailyKLine]]:
        out: dict[str, list[DailyKLine]] = {}
        requested: list[str] = []
        for code in codes:
            norm = normalize_code(code)
            if norm and norm not in requested:
                requested.append(norm)
        for code in requested:
            rows = self._fetch_daily_kline(code, limit=limit)
            if rows:
                out[code] = rows
        return out

    def fetch_intraday_points(self, codes: list[str]) -> dict[str, list[IntradayPoint]]:
        out: dict[str, list[IntradayPoint]] = {}
        requested: list[str] = []
        for code in codes:
            norm = normalize_code(code)
            if norm and norm not in requested:
                requested.append(norm)
        for code in requested:
            rows = self._fetch_intraday_points(code)
            if rows:
                out[code] = rows
        return out

    def _fetch_intraday_points(self, code: str) -> list[IntradayPoint]:
        secid = eastmoney_secid(code)
        norm = normalize_code(code) or code
        if not secid:
            return []
        try:
            resp = self.session.get(
                "https://push2his.eastmoney.com/api/qt/stock/trends2/get",
                params={
                    "secid": secid,
                    "ndays": "1",
                    "iscr": "0",
                    "fields1": "f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13",
                    "fields2": "f51,f52,f53,f54,f55,f56,f57,f58",
                    "ut": "fa5fd1943c7b386f172d6893dbfba10b",
                },
                timeout=5,
            )
            payload = resp.json()
            data = (payload or {}).get("data") or {}
            trends = data.get("trends") or []
            rows: list[IntradayPoint] = []
            for raw in trends:
                parts = str(raw).split(",")
                if len(parts) < 2:
                    continue
                numeric = [self._to_float(part) for part in parts[1:]]
                if len(numeric) >= 7:
                    price = numeric[1]
                    high = numeric[2]
                    low = numeric[3]
                    volume = numeric[4]
                    amount = numeric[5]
                    avg_price = numeric[6]
                else:
                    high = low = None
                    price = numeric[0] if numeric else 0.0
                    avg_price = numeric[1] if len(numeric) >= 2 else 0.0
                    volume = numeric[2] if len(numeric) >= 3 else 0.0
                    amount = numeric[3] if len(numeric) >= 4 else 0.0
                if price <= 0:
                    continue
                if avg_price <= 0:
                    avg_price = price
                rows.append(
                    IntradayPoint(
                        code=norm,
                        time=parts[0],
                        price=price,
                        volume=volume,
                        amount=amount,
                        avg_price=avg_price,
                        source="东方财富分时",
                        high=high,
                        low=low,
                    )
                )
            return rows
        except Exception:
            return []

    def _fetch_daily_kline(self, code: str, limit: int = 1000000) -> list[DailyKLine]:
        secid = eastmoney_secid(code)
        norm = normalize_code(code) or code
        if not secid:
            return []
        try:
            resp = self.session.get(
                "https://push2his.eastmoney.com/api/qt/stock/kline/get",
                params={
                    "secid": secid,
                    "klt": "101",
                    "fqt": "1",
                    "lmt": str(limit),
                    "end": "20500101",
                    "fields1": "f1,f2,f3,f4,f5,f6",
                    "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
                    "ut": "fa5fd1943c7b386f172d6893dbfba10b",
                },
                timeout=8,
            )
            payload = resp.json()
            data = (payload or {}).get("data") or {}
            klines = data.get("klines") or []
            rows: list[DailyKLine] = []
            truncated = False
            for raw in klines:
                parts = str(raw).split(",")
                if len(parts) < 11:
                    rows.clear()
                    truncated = True
                    continue
                op, close, high, low = [self._to_float(parts[index]) for index in (1, 2, 3, 4)]
                if (not all(math.isfinite(value) and value > 0 for value in (op, close, high, low))
                        or not low <= min(op, close) <= max(op, close) <= high):
                    # Invalid adjusted prices must break the history. Keeping
                    # the bars on both sides would invent continuous structure.
                    rows.clear()
                    truncated = True
                    continue
                rows.append(
                    DailyKLine(
                        code=norm,
                        date=parts[0],
                        open=op,
                        close=close,
                        high=high,
                        low=low,
                        volume=self._to_float(parts[5]),
                        amount=self._to_float(parts[6]),
                        amplitude=self._to_float(parts[7]),
                        change_pct=self._to_float(parts[8]),
                        change=self._to_float(parts[9]),
                        turnover=self._to_float(parts[10]),
                        source="东方财富日K（无效前复权/缺损K线前史已截断）" if truncated else "东方财富日K",
                    )
                )
            return rows
        except Exception:
            return []

    def _fetch_money_flow(self, code: str) -> MoneyFlow | None:
        secid = eastmoney_secid(code)
        norm = normalize_code(code) or ""
        if not secid or norm.startswith("hk"):
            return None
        try:
            resp = self.session.get(
                "https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get",
                params={
                    "secid": secid,
                    "klt": "101",
                    "lmt": "1",
                    "fields1": "f1,f2,f3,f7",
                    "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63",
                    "ut": "b2884a393a59ad64002292a3e90d46a5",
                },
                timeout=4,
            )
            payload = resp.json()
            data = (payload or {}).get("data") or {}
            klines = data.get("klines") or []
            if not klines:
                return None
            parts = str(klines[-1]).split(",")
            if len(parts) < 13:
                return None
            return MoneyFlow(
                code=normalize_code(code) or code,
                name=str(data.get("name") or code),
                date=parts[0],
                main_net=self._to_float(parts[1]),
                super_large_net=self._to_float(parts[2]),
                large_net=self._to_float(parts[3]),
                medium_net=self._to_float(parts[4]),
                small_net=self._to_float(parts[5]),
                main_pct=self._to_float(parts[6]),
                close=self._to_float(parts[11]),
                change_pct=self._to_float(parts[12]),
                source="东方财富资金流",
            )
        except Exception:
            return None

    def _fetch_hk_eastmoney(self, hk_codes: list[str], out: dict[str, Quote]) -> None:
        if not hk_codes:
            return
        try:
            secids = ",".join("116." + c[2:] for c in hk_codes)
            fields = "f12,f14,f2,f3,f4,f124"
            resp = self.session.get(
                "https://push2.eastmoney.com/api/qt/ulist.np/get",
                params={"fltt": "2", "secids": secids, "fields": fields},
                timeout=4,
            )
            payload = resp.json()
            for item in (((payload or {}).get("data") or {}).get("diff") or []):
                code = "hk" + str(item.get("f12", "")).zfill(5)
                price = self._to_float(item.get("f2"))
                if price <= 0:
                    continue
                ts = int(item.get("f124") or 0)
                timestamp = dt.datetime.fromtimestamp(ts, tz=dt.timezone(dt.timedelta(hours=8))) if ts > 0 else None
                time_label = timestamp.strftime("%H:%M:%S") if timestamp else "-"
                out[code] = Quote(
                    code=code,
                    name=str(item.get("f14") or code),
                    price=price,
                    change=self._to_float(item.get("f4")),
                    change_pct=self._to_float(item.get("f3")),
                    time_label=time_label,
                    source="东方财富",
                    currency="HKD",
                    asof_date=timestamp.date().isoformat() if timestamp else "",
                )
        except Exception:
            return

    def _fetch_sina(self, codes: list[str], out: dict[str, Quote]) -> None:
        if not codes:
            return
        labels = ",".join("rt_" + c if c.startswith("hk") else c for c in codes)
        try:
            resp = self.session.get(
                "https://hq.sinajs.cn/list=" + labels,
                headers={"Referer": "https://finance.sina.com.cn", "User-Agent": "Mozilla/5.0"},
                timeout=4,
            )
            for line in self._decode_sina_response(resp.content).splitlines():
                if '="' not in line:
                    continue
                code = line.split('="', 1)[0].split("_")[-1]
                if code.startswith("rt_"):
                    code = code[3:]
                parts = line.split('="', 1)[1].rstrip('";').split(",")
                if code.startswith("hk"):
                    quote = self._parse_sina_hk(code, parts)
                else:
                    quote = self._parse_sina_cn(code, parts)
                if quote and quote.price > 0:
                    out[quote.code] = quote
        except Exception:
            return

    def _parse_sina_hk(self, code: str, parts: list[str]) -> Quote | None:
        if len(parts) < 19:
            return None
        name = parts[1] or parts[0] or code
        price = self._to_float(parts[6]) or self._to_float(parts[3])
        prev = self._to_float(parts[3])
        change = self._to_float(parts[7])
        change_pct = self._to_float(parts[8])
        if change == 0 and price and prev:
            change = price - prev
        if change_pct == 0 and price and prev:
            change_pct = (price / prev - 1) * 100
        return Quote(code, name, price, change, change_pct, parts[18] or "-", "新浪HK", "HKD",
                     self._normalize_quote_date(parts[17]))

    def _parse_sina_cn(self, code: str, parts: list[str]) -> Quote | None:
        if len(parts) < 32:
            return None
        name = parts[0] or code
        price = self._to_float(parts[3]) or self._to_float(parts[2])
        prev = self._to_float(parts[2])
        change = price - prev if price and prev else 0.0
        change_pct = (price / prev - 1) * 100 if price and prev else 0.0
        return Quote(code, name, price, change, change_pct, parts[31] or "-", "新浪", "CNY",
                     self._normalize_quote_date(parts[30]))

    @staticmethod
    def _decode_sina_response(content: bytes) -> str:
        # Endpoints/proxies can return UTF-8 despite older GBK assumptions.
        # Strict decoding avoids silently accepting corrupted stock names.
        try:
            return content.decode("utf-8-sig", errors="strict")
        except UnicodeDecodeError:
            return content.decode("gb18030", errors="strict")

    @staticmethod
    def _normalize_quote_date(value: Any) -> str:
        try:
            return dt.datetime.strptime(str(value).strip().replace("/", "-"), "%Y-%m-%d").date().isoformat()
        except (ValueError, TypeError):
            return ""

    @staticmethod
    def _to_float(value: Any) -> float:
        try:
            if value in (None, "", "-"):
                return 0.0
            return float(value)
        except Exception:
            return 0.0
