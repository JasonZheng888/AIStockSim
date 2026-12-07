"""File-backed, transaction-safe market data and non-secret event storage.

Each public operation opens and closes its own SQLite connection. No application
imports, user-account discovery, credentials, remote access or trading occurs.
JSON migration reads only the caller-selected market cache. Portfolio JSON stays
outside this database. Incoming datasets are completely validated before writes.
"""

from __future__ import annotations

from contextlib import contextmanager
import csv
from datetime import date, datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import tempfile


_OPTIONAL_NUMBERS = ("amount", "amplitude", "change_pct", "change", "turnover")
_CSV_FIELDS = ("code", "date", "open", "high", "low", "close", "volume", *_OPTIONAL_NUMBERS, "source", "adjustment")
_ADJUSTMENTS = {"qfq": "qfq", "forward_adjusted": "qfq", "hfq": "hfq", "backward_adjusted": "hfq", "none": "none", "unadjusted": "none", "raw": "none", "unknown": "unknown"}
_EVENT_PREFIXES = ("engine.", "market.", "order.", "trade.", "position.", "account.", "strategy.", "storage.", "data.", "system.", "gateway.")
_EVENT_NAMES = {"quote", "bar", "order", "trade", "position", "account", "signal", "log", "error", "etimer", "equote", "etick", "ebar", "eorder", "etrade", "eposition", "eaccount", "elog", "esignal"}
_PRIVATE_KEY = re.compile(r"api.?key|secret|password|passwd|token|authorization|cookie|credential|private.?key", re.I)
_INLINE_SECRET = re.compile(r"(?i)(api[_-]?key|access[_-]?token|password|authorization|secret)(\s*[=:]\s*)([^\s,;&]+)")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _code(value: str) -> str:
    code = str(value).strip().lower()
    if not re.fullmatch(r"(?:sh|sz|bj)\d{6}|hk\d{5}", code):
        raise ValueError("证券代码须含市场前缀，如 sh600000、sz000001、hk01810")
    return code


def _interval(value: str) -> str:
    if value not in ("1d", "1w", "1M", "1m", "5m", "15m", "30m", "60m"):
        raise ValueError("不支持的K线周期")
    return value


def _adjustment(value: str) -> str:
    try:
        return _ADJUSTMENTS[str(value).strip().lower()]
    except KeyError as exc:
        raise ValueError("复权口径必须是 qfq、hfq、none 或 unknown") from exc


def _timestamp(value: object, interval: str) -> str:
    text = str(value)
    try:
        if interval in ("1d", "1w", "1M"):
            parsed = date.fromisoformat(text)
            if parsed.isoformat() != text:
                raise ValueError
            return text
        parsed_time = datetime.fromisoformat(text)
        if parsed_time.tzinfo is None or "T" not in text:
            raise ValueError
        return parsed_time.astimezone(timezone.utc).isoformat()
    except (ValueError, TypeError) as exc:
        raise ValueError("日线日期须为 YYYY-MM-DD；分钟线须为含时区的 ISO 时间") from exc


def _number(value: object, name: str, *, positive: bool = False, nonnegative: bool = False) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name} 不能是布尔值")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} 必须是数字") from exc
    if not math.isfinite(number) or (positive and number <= 0) or (nonnegative and number < 0):
        raise ValueError(f"{name} 数值无效")
    return number


def _validate(code: str, rows: list[dict], interval: str, adjustment: str) -> tuple[list[dict], str]:
    if not isinstance(rows, list) or not rows:
        raise ValueError("K线数据不能为空；删除请使用 delete_bars")
    clean, sources, previous = [], set(), ""
    for raw in rows:
        if not isinstance(raw, dict):
            raise ValueError("每条K线必须是字段对象")
        if raw.get("code") and _code(raw["code"]) != code:
            raise ValueError("数据中混有其他证券代码")
        if raw.get("adjustment") and _adjustment(raw["adjustment"]) != adjustment:
            raise ValueError("数据行复权口径与整批声明不一致")
        day = _timestamp(raw.get("date", ""), interval)
        if day <= previous:
            raise ValueError("K线日期须唯一且严格递增")
        row = {"code": code, "date": day}
        for key in ("open", "high", "low", "close"):
            row[key] = _number(raw.get(key), key, positive=True)
        if not row["low"] <= min(row["open"], row["close"]) <= max(row["open"], row["close"]) <= row["high"]:
            raise ValueError(f"{day} 的 OHLC 高低范围不一致")
        row["volume"] = _number(raw.get("volume"), "volume", nonnegative=True)
        for key in _OPTIONAL_NUMBERS:
            row[key] = _number(raw.get(key, 0) or 0, key, nonnegative=key in ("amount", "amplitude", "turnover"))
        raw_source = raw.get("source") or "unknown"
        if not isinstance(raw_source, str):
            raise ValueError("行情来源必须是文本标记")
        source = raw_source.strip()
        if not source or len(source) > 256:
            raise ValueError("行情来源标记无效")
        row["source"] = source
        sources.add(source)
        clean.append(row)
        previous = day
    if len(sources) != 1:
        raise ValueError("同一数据集不能混合不同来源；请整段替换并明确来源")
    return clean, sources.pop()


def _safe_payload(value: object, depth: int = 0) -> object:
    if depth > 12:
        return "[nested data omitted]"
    if isinstance(value, dict):
        return {str(key): _safe_payload(item, depth + 1) for key, item in value.items()
                if not _PRIVATE_KEY.search(str(key)) and str(key).lower() not in ("ai", "ai_config", "config", "settings", "headers", "environment", "env")}
    if isinstance(value, (list, tuple)):
        return [_safe_payload(item, depth + 1) for item in value[:1000]]
    if isinstance(value, str):
        text = re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+", "Bearer [redacted]", value)
        text = _INLINE_SECRET.sub(r"\1\2[redacted]", text)
        return re.sub(r"\bsk-[A-Za-z0-9_-]{8,}", "[redacted]", text)[:20000]
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    raise ValueError("事件内容只允许有限 JSON 基础类型；不要传入配置或对象实例")


class MarketDatabase:
    """Market-only SQLite repository; methods return rows/counts, never orders."""

    def __init__(self, path: str | Path):
        if str(path) == ":memory:":
            raise ValueError("每调用独立连接，请提供文件数据库路径")
        self.path = Path(path).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as connection:
            if connection.execute("PRAGMA user_version").fetchone()[0] > 1:
                raise ValueError("数据库版本较新，不能用旧版覆盖")
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS datasets (
                    code TEXT NOT NULL, interval TEXT NOT NULL, source TEXT NOT NULL,
                    adjustment TEXT NOT NULL, updated_at TEXT NOT NULL,
                    PRIMARY KEY(code, interval));
                CREATE TABLE IF NOT EXISTS bars (
                    code TEXT NOT NULL, interval TEXT NOT NULL, date TEXT NOT NULL,
                    payload TEXT NOT NULL, PRIMARY KEY(code, interval, date),
                    FOREIGN KEY(code, interval) REFERENCES datasets(code, interval) ON DELETE CASCADE);
                CREATE TABLE IF NOT EXISTS imports (
                    path TEXT PRIMARY KEY, sha256 TEXT NOT NULL, imported_at TEXT NOT NULL,
                    symbols INTEGER NOT NULL, bars INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, event_type TEXT NOT NULL,
                    created_at TEXT NOT NULL, payload TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS events_by_type ON events(event_type, id);
                PRAGMA user_version=1;
            """)

    @contextmanager
    def _connection(self):
        connection = sqlite3.connect(self.path, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _save(connection, code, clean, interval, adjustment, source, replace):
        old = connection.execute("SELECT source, adjustment FROM datasets WHERE code=? AND interval=?", (code, interval)).fetchone()
        if old and not replace and (old["source"] != source or old["adjustment"] != adjustment):
            raise ValueError("不同来源或复权口径不得追加混写，请完整替换")
        if replace:
            connection.execute("DELETE FROM bars WHERE code=? AND interval=?", (code, interval))
        connection.execute("INSERT INTO datasets VALUES(?,?,?,?,?) ON CONFLICT(code,interval) DO UPDATE SET source=excluded.source,adjustment=excluded.adjustment,updated_at=excluded.updated_at", (code, interval, source, adjustment, _now()))
        connection.executemany("INSERT INTO bars VALUES(?,?,?,?) ON CONFLICT(code,interval,date) DO UPDATE SET payload=excluded.payload", [(code, interval, row["date"], json.dumps(row, ensure_ascii=False, allow_nan=False)) for row in clean])

    def save_bars(self, code, rows, interval="1d", adjustment="qfq", replace=True) -> int:
        code, interval, adjustment = _code(code), _interval(interval), _adjustment(adjustment)
        clean, source = _validate(code, rows, interval, adjustment)
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._save(connection, code, clean, interval, adjustment, source, replace)
        return len(clean)

    def load_bars(self, code, interval="1d") -> list[dict]:
        code, interval = _code(code), _interval(interval)
        with self._connection() as connection:
            return [json.loads(row[0]) for row in connection.execute("SELECT payload FROM bars WHERE code=? AND interval=? ORDER BY date", (code, interval))]

    def overview(self) -> list[dict]:
        with self._connection() as connection:
            return [dict(row) for row in connection.execute('SELECT d.code,d.interval,COUNT(b.date) AS count,MIN(b.date) AS first,MAX(b.date) AS last,d.source,d.adjustment,d.updated_at AS "update" FROM datasets d JOIN bars b USING(code,interval) GROUP BY d.code,d.interval ORDER BY d.code,d.interval')]

    def delete_bars(self, code, interval="1d") -> int:
        code, interval = _code(code), _interval(interval)
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            count = connection.execute("SELECT COUNT(*) FROM bars WHERE code=? AND interval=?", (code, interval)).fetchone()[0]
            connection.execute("DELETE FROM datasets WHERE code=? AND interval=?", (code, interval))
        return count

    def import_legacy_cache(self, path) -> dict:
        path = Path(path).expanduser().resolve()
        if not path.exists():
            return {"imported": False, "skipped": True, "symbols": 0, "bars": 0, "reason": "missing_file"}
        content = path.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        payload = json.loads(content.decode("utf-8-sig"))
        if not isinstance(payload, dict):
            raise ValueError("历史缓存必须是 JSON 对象")
        groups = []
        if "symbols" in payload or "stocks" in payload:
            symbols = payload.get("symbols", payload.get("stocks"))
            if not isinstance(symbols, dict):
                raise ValueError("历史缓存 symbols/stocks 必须是证券映射")
            known_export = payload.get("format") == "symbols[code].klines[]" and payload.get("source") == "东方财富日K"
            for code, item in symbols.items():
                if not isinstance(item, dict) or not isinstance(item.get("klines"), list):
                    raise ValueError("历史缓存中存在无效证券K线项")
                if not item["klines"]:
                    continue
                adjustment = item.get("adjustment") or payload.get("adjustment") or ("qfq" if known_export else "unknown")
                source = item.get("source") or payload.get("source") or "legacy_cache"
                groups.append((code, [{**row, "source": row.get("source") or source} if isinstance(row, dict) else row for row in item["klines"]], adjustment))
        elif isinstance(payload.get("metadata"), dict) and isinstance(payload.get("klines"), list):
            metadata = payload["metadata"]
            code = metadata.get("symbol") or metadata.get("code")
            source = metadata.get("provider") or metadata.get("source") or "legacy_cache"
            groups.append((code, [{**row, "source": row.get("source") or source} if isinstance(row, dict) else row for row in payload["klines"]], metadata.get("adjustment") or "unknown"))
        else:
            raise ValueError("仅迁移 symbols/stocks K线缓存或 metadata+klines；不导入账户/AI配置")
        prepared = []
        for code, rows, adjustment in groups:
            code, adjustment = _code(code), _adjustment(adjustment)
            clean, source = _validate(code, rows, "1d", adjustment)
            prepared.append((code, clean, adjustment, source))
        if len({item[0] for item in prepared}) != len(prepared):
            raise ValueError("历史缓存包含重复规范化证券代码")
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            old = connection.execute("SELECT sha256 FROM imports WHERE path=?", (str(path),)).fetchone()
            if old and old[0] == digest:
                return {"imported": False, "skipped": True, "symbols": 0, "bars": 0, "reason": "already_imported"}
            for code, clean, adjustment, source in prepared:
                self._save(connection, code, clean, "1d", adjustment, source, True)
            count = sum(len(item[1]) for item in prepared)
            connection.execute("INSERT INTO imports VALUES(?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET sha256=excluded.sha256,imported_at=excluded.imported_at,symbols=excluded.symbols,bars=excluded.bars", (str(path), digest, _now(), len(prepared), count))
        return {"imported": True, "skipped": False, "symbols": len(prepared), "bars": count, "reason": "imported"}

    def import_csv(self, path, code, interval="1d", *, adjustment="qfq") -> int:
        path = Path(path)
        adjustment = _adjustment(adjustment)
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            if not {"date", "open", "high", "low", "close", "volume"}.issubset(reader.fieldnames or []):
                raise ValueError("CSV缺少 date/open/high/low/close/volume 列")
            rows = list(reader)
        if not rows or any(_adjustment(row.get("adjustment") or adjustment) != adjustment for row in rows):
            raise ValueError("CSV复权口径与所选口径不一致或数据为空")
        for row in rows:
            row["source"] = row.get("source") or "CSV:" + path.name
        return self.save_bars(code, rows, interval, adjustment, replace=True)

    def export_csv(self, path, code, interval="1d") -> int:
        code, interval = _code(code), _interval(interval)
        # Keep metadata and rows in one consistent SQLite read transaction.
        with self._connection() as connection:
            connection.execute("BEGIN")
            dataset = connection.execute("SELECT adjustment FROM datasets WHERE code=? AND interval=?", (code, interval)).fetchone()
            rows = [json.loads(row[0]) for row in connection.execute("SELECT payload FROM bars WHERE code=? AND interval=? ORDER BY date", (code, interval))]
        path = Path(path).expanduser().resolve()
        if path in (self.path, Path(str(self.path) + "-wal"), Path(str(self.path) + "-shm")):
            raise ValueError("CSV导出不能覆盖正在使用的行情数据库")
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8-sig", newline="", dir=path.parent, prefix=".market-export-", suffix=".tmp", delete=False) as handle:
                temp = Path(handle.name)
                writer = csv.DictWriter(handle, fieldnames=_CSV_FIELDS)
                writer.writeheader()
                for row in rows:
                    writer.writerow({**row, "adjustment": dataset["adjustment"]})
            os.replace(temp, path)
        finally:
            if temp and temp.exists():
                temp.unlink()
        return len(rows)

    def append_event(self, event_type, data) -> int:
        event_type = str(event_type).strip()
        if len(event_type) > 128 or not (event_type.lower() in _EVENT_NAMES or event_type.lower().startswith(_EVENT_PREFIXES)):
            raise ValueError("只记录行情、策略、交易与引擎事件，不记录配置事件")
        payload = json.dumps(_safe_payload(data), ensure_ascii=False, allow_nan=False)
        with self._connection() as connection:
            cursor = connection.execute("INSERT INTO events(event_type,created_at,payload) VALUES(?,?,?)", (event_type, _now(), payload))
            return cursor.lastrowid

    def recent_events(self, limit=100, *, event_type=None) -> list[dict]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 0 <= limit <= 10000:
            raise ValueError("日志数量必须是 0–10000 的整数")
        with self._connection() as connection:
            if event_type is None:
                rows = connection.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))
            else:
                rows = connection.execute("SELECT * FROM events WHERE event_type=? ORDER BY id DESC LIMIT ?",
                                          (event_type, limit))
            return [{"id": row["id"], "event_type": row["event_type"], "time": row["created_at"],
                     "data": json.loads(row["payload"])} for row in rows]
