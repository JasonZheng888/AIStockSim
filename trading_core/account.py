"""Cash, frozen orders and securities lots, independent of the desktop widgets.

The application supplies settings, the clock and persistence through runtime
and save; the ledger never imports the GUI or makes network requests.
"""
from __future__ import annotations
import math
from uuid import uuid4
from typing import Any
from .models import Quote
from .securities import (MAX_PENDING_PER_CODE, normalize_code, default_board_lot,
    buy_quantity_rule, sell_quantity_rule, is_tradable_security, parse_order_quantity,
    is_sellable_on)


class PortfolioLedger:
    @property
    def refresh_seconds(self) -> int:
        try:
            seconds = int(self.data.get("refresh_seconds") or 3)
        except Exception:
            seconds = 3
        if seconds not in self.runtime.REFRESH_INTERVAL_OPTIONS:
            seconds = 3
        return seconds

    def set_refresh_seconds(self, seconds: int) -> None:
        if seconds not in self.runtime.REFRESH_INTERVAL_OPTIONS:
            seconds = 3
        self.data["refresh_seconds"] = seconds
        self.save()

    def risk_config(self) -> dict[str, Any]:
        # The user retained exactly this fixed order-count limit. Old settings
        # must not resurrect removed price, loss, time or exposure restrictions.
        cfg = {"max_pending_per_code": MAX_PENDING_PER_CODE}
        self.data["risk"] = cfg
        return cfg

    def set_risk_config(self, cfg: dict[str, Any]) -> None:
        self.risk_config()
        self.save()

    def strategy_config(self) -> dict[str, Any]:
        defaults = self._default()["strategy_settings"]
        cfg = self.data.setdefault("strategy_settings", {})
        if not isinstance(cfg, dict):
            cfg = defaults.copy()
            self.data["strategy_settings"] = cfg
        raw_ids = cfg.get("enabled_ids")
        if not isinstance(raw_ids, list):
            raw_ids = defaults["enabled_ids"].copy()
        normalized: list[str] = []
        for item in raw_ids:
            strategy_id = str(item or "")
            if strategy_id in self.runtime.STRATEGY_LIBRARY_BY_ID and strategy_id not in normalized:
                normalized.append(strategy_id)
        cfg["enabled_ids"] = normalized
        # User-requested migration: unrelated legacy strategies start unchecked.
        if cfg.get("local_structure_version") != 2:
            cfg["local_structure_version"] = 2
            cfg["enabled_ids"] = ["chan_daily"]
            cfg["active_pack"] = "chan_daily"
            cfg.setdefault("local_mode", "first_second_third")
            cfg.setdefault("local_auto_submit", False)
        cfg.setdefault("local_mode", "first_second_third")
        cfg.setdefault("active_pack", defaults["active_pack"])
        return cfg

    def enabled_strategy_ids(self) -> list[str]:
        return list(self.strategy_config().get("enabled_ids") or [])

    def is_strategy_enabled(self, strategy_id: str) -> bool:
        return strategy_id in set(self.enabled_strategy_ids())

    def set_strategy_enabled(self, strategy_id: str, enabled: bool) -> None:
        if strategy_id not in self.runtime.STRATEGY_LIBRARY_BY_ID:
            return
        ids = self.enabled_strategy_ids()
        if enabled and strategy_id not in ids:
            ids.append(strategy_id)
        if not enabled:
            ids = [item for item in ids if item != strategy_id]
        cfg = self.strategy_config()
        cfg["enabled_ids"] = ids
        self.save()

    def set_enabled_strategies(self, strategy_ids: list[str]) -> None:
        normalized: list[str] = []
        for strategy_id in strategy_ids:
            if strategy_id in self.runtime.STRATEGY_LIBRARY_BY_ID and strategy_id not in normalized:
                normalized.append(strategy_id)
        cfg = self.strategy_config()
        cfg["enabled_ids"] = normalized
        self.save()

    def reset_strategy_config(self) -> None:
        self.data["strategy_settings"] = self._default()["strategy_settings"]
        self.save()

    def append_ai_log(self, entry: dict[str, Any], limit: int = 500) -> None:
        logs = self.data.setdefault("ai_logs", [])
        if not isinstance(logs, list):
            logs = []
            self.data["ai_logs"] = logs
        item = {
            "id": self.runtime.now_str() + f"-{len(logs):04d}",
            "time": self.runtime.now_str(),
            **entry,
        }
        logs.append(item)
        self.data["ai_logs"] = logs[-limit:]
        self.save()

    def clear_ai_logs(self) -> None:
        self.data["ai_logs"] = []
        self.save()

    def append_agent_report(self, report: dict[str, Any], limit: int = 200) -> None:
        reports = self.data.setdefault("agent_reports", [])
        if not isinstance(reports, list):
            reports = []
            self.data["agent_reports"] = reports
        reports.append(report)
        self.data["agent_reports"] = reports[-limit:]
        self.save()

    def latest_agent_report(self) -> dict[str, Any] | None:
        reports = self.data.get("agent_reports") or []
        if not isinstance(reports, list) or not reports:
            return None
        latest = reports[-1]
        return latest if isinstance(latest, dict) else None

    def append_agent_chat(self, role: str, content: str, limit: int = 200) -> None:
        chat = self.data.setdefault("agent_chat", [])
        if not isinstance(chat, list):
            chat = []
            self.data["agent_chat"] = chat
        chat.append({"time": self.runtime.now_str(), "role": role, "content": content})
        self.data["agent_chat"] = chat[-limit:]
        self.save()

    def clear_agent_chat(self) -> None:
        self.data["agent_chat"] = []
        self.save()

    def ai_pipeline_config(self) -> dict[str, Any]:
        defaults = self._default()["ai_pipeline"]
        cfg = self.data.setdefault("ai_pipeline", {})
        if not isinstance(cfg, dict):
            cfg = defaults.copy()
            self.data["ai_pipeline"] = cfg
        try:
            cfg["max_retries"] = max(0, min(5, int(cfg.get("max_retries", defaults["max_retries"]))))
        except Exception:
            cfg["max_retries"] = defaults["max_retries"]
        agents = cfg.get("agents")
        if not isinstance(agents, list) or not agents:
            cfg["agents"] = [agent.copy() for agent in self.runtime.DEFAULT_AI_PIPELINE]
        else:
            normalized = []
            for agent in agents:
                if not isinstance(agent, dict):
                    continue
                normalized.append(
                    {
                        "enabled": bool(agent.get("enabled", True)),
                        "role": str(agent.get("role") or "AI 代理"),
                        "inputs": str(agent.get("inputs") or agent.get("input") or ""),
                        "outputs": str(agent.get("outputs") or agent.get("output") or ""),
                    }
                )
            seen_roles = {str(agent.get("role") or "") for agent in normalized}
            for agent in self.runtime.DEFAULT_AI_PIPELINE:
                role = str(agent.get("role") or "")
                if role and role not in seen_roles:
                    normalized.append(agent.copy())
                    seen_roles.add(role)
            cfg["agents"] = normalized or [agent.copy() for agent in self.runtime.DEFAULT_AI_PIPELINE]
        return cfg

    def set_ai_pipeline_config(self, cfg: dict[str, Any]) -> None:
        self.data["ai_pipeline"] = cfg
        self.ai_pipeline_config()
        self.save()

    def reset_ai_pipeline_config(self) -> None:
        self.data["ai_pipeline"] = self._default()["ai_pipeline"]
        self.save()

    @property
    def cash(self) -> float:
        return float(self.data.get("cash", 0.0))

    def set_cash(self, value: float) -> None:
        self.data["cash"] = round(float(value), 2)

    @property
    def watchlist(self) -> list[str]:
        return list(self.data.get("watchlist") or [])

    def add_watch(self, code: str) -> bool:
        norm = normalize_code(code)
        if not norm:
            return False
        items = self.watchlist
        if norm not in items:
            items.append(norm)
            self.data["watchlist"] = items
            self.save()
        return True

    def remove_watch(self, code: str) -> None:
        self.data["watchlist"] = [c for c in self.watchlist if c != code]
        self.save()

    def move_watch(self, code: str, delta: int) -> int | None:
        norm = normalize_code(code)
        if not norm:
            return None
        items = self.watchlist
        if norm not in items:
            return None
        old_index = items.index(norm)
        new_index = max(0, min(len(items) - 1, old_index + int(delta)))
        if new_index == old_index:
            return old_index
        item = items.pop(old_index)
        items.insert(new_index, item)
        self.data["watchlist"] = items
        self.save()
        return new_index

    def board_lot(self, code: str) -> int:
        if not code.startswith("hk"):
            return 100
        lots = self.data.setdefault("board_lots", {})
        try:
            value = int(lots.get(code) or 0)
        except Exception:
            value = 0
        if value <= 0:
            value = default_board_lot(code)
            lots[code] = value
            self.save()
        return value

    def order_rule(self, code: str) -> tuple[int, int, str]:
        return buy_quantity_rule(code, self.board_lot(code))

    def validate_buy_quantity(self, code: str, qty: int) -> None:
        if not is_tradable_security(code):
            raise ValueError(f"{code} 为指数或无效代码，仅供观察，不能模拟交易")
        min_qty, step, label = self.order_rule(code)
        if qty < min_qty:
            raise ValueError(f"{label}；当前数量低于最低买入数量 {min_qty} 股")
        if step > 1 and qty % step != 0:
            raise ValueError(f"{label}；当前数量必须是 {step} 的整数倍")

    def validate_trade_quantity(self, code: str, qty: int) -> None:
        min_qty, step, label = self.order_rule(code)
        if qty < min_qty:
            raise ValueError(f"{label}；当前数量低于最低交易数量 {min_qty} 股")
        if step > 1 and qty % step != 0:
            raise ValueError(f"{label}；当前数量必须是 {step} 的整数倍")

    def validate_sell_quantity(self, code: str, qty: int, available_qty: int) -> None:
        if not is_tradable_security(code):
            raise ValueError(f"{code} 为指数或无效代码，仅供观察，不能模拟交易")
        min_qty, step, label = sell_quantity_rule(code, self.board_lot(code), int(available_qty))
        if qty < min_qty:
            raise ValueError(f"{label}；当前卖出数量低于最低卖出数量 {min_qty} 股")
        if step > 1 and qty % step != 0:
            raise ValueError(f"{label}；当前卖出数量必须是 {step} 的整数倍")
        if int(available_qty) < 200 and code.startswith("sh688") and qty != int(available_qty):
            raise ValueError(f"{label}；不足 200 股余额不能拆分卖出")

    def reserved_cash(self) -> float:
        total = 0.0
        for order in self.active_pending_orders():
            if str(order.get("action") or "").upper() != "BUY":
                continue
            total += float(order.get("limit_price") or 0) * int(order.get("qty") or 0)
        return round(total, 2)

    def available_cash(self) -> float:
        return max(0.0, round(self.cash - self.reserved_cash(), 2))

    def reserved_sell_qty(self, code: str) -> int:
        total = 0
        for order in self.active_pending_orders():
            if str(order.get("action") or "").upper() != "SELL":
                continue
            if str(order.get("code") or "") == code:
                total += int(order.get("qty") or 0)
        return total

    def ensure_lot_ids(self, *, save: bool = True) -> None:
        """Add stable identifiers without replacing legacy cost/date fields."""
        seen, changed = set(), False
        for lot in self.data.get("lots", []):
            identity = lot.get("lot_id")
            if not isinstance(identity, str) or not identity.strip() or identity in seen:
                identity = str(uuid4())
                lot["lot_id"] = identity
                changed = True
            seen.add(identity)
        if changed and save:
            self.save()

    @staticmethod
    def _target_lot_ids(value):
        if value is None:
            return None
        if (not isinstance(value, list) or not value
                or any(not isinstance(item, str) or not item.strip() for item in value)
                or len(set(value)) != len(value)):
            raise ValueError("目标持仓批次必须为非空且不重复的 lot_id 列表")
        return list(value)

    def _own_sell_order(self, code: str, own_order=None):
        identity = own_order.get("id") if isinstance(own_order, dict) else own_order
        return next((order for order in self.active_pending_orders()
                     if identity and order.get("id") == identity
                     and order.get("code") == code and order.get("action") == "SELL"), None)

    def _sell_capacities(self, code: str, *, local_only=False, lot_ids=None, own_order=None):
        target = self._target_lot_ids(lot_ids)
        target_set = set(target) if target is not None else None
        local_only = local_only or target is not None
        own = self._own_sell_order(code, own_order)
        lots = [lot for lot in self.data.get("lots", [])
                if lot.get("code") == code and int(lot.get("qty") or 0) > 0
                and is_sellable_on(code, lot.get("buy_date", ""), self.runtime.today_str())]
        candidates = [lot for lot in lots if (not local_only or lot.get("local_signal_id"))
                      and (target_set is None or lot.get("lot_id") in target_set)]
        free = {id(lot): int(lot["qty"]) for lot in lots}
        others = [order for order in self.active_pending_orders()
                  if order.get("code") == code and order.get("action") == "SELL" and order is not own]
        # New orders have exact reservations. Consume them before considering
        # old, unallocated orders so a legacy generic order cannot steal them.
        for order in others:
            allocation = order.get("lot_allocations")
            if isinstance(allocation, dict):
                for lot in lots:
                    free[id(lot)] = max(0, free[id(lot)] - int(allocation.get(lot.get("lot_id"), 0)))
        candidate_ids = {id(lot) for lot in candidates}
        priority = candidates + [lot for lot in lots if id(lot) not in candidate_ids]
        for order in others:
            if isinstance(order.get("lot_allocations"), dict):
                continue
            remaining = int(order.get("qty") or 0)
            old_targets = order.get("target_lot_ids")
            for lot in priority:
                if (order.get("local_signal_id") or old_targets is not None) and not lot.get("local_signal_id"):
                    continue
                if old_targets is not None and lot.get("lot_id") not in old_targets:
                    continue
                used = min(remaining, free[id(lot)])
                free[id(lot)] -= used
                remaining -= used
                if not remaining:
                    break
        # Also keep the original aggregate freeze if a legacy reservation has
        # lost its identified lot or refers to currently unsellable stock.
        aggregate = max(0, sum(int(lot["qty"]) for lot in lots) - sum(int(o.get("qty") or 0) for o in others))
        result = []
        for lot in candidates:
            available = min(free[id(lot)], aggregate)
            result.append((lot, available))
            aggregate -= available
        return result

    def available_sell_qty(self, code: str, *, local_only: bool = False, lot_ids=None, own_order=None) -> int:
        return sum(qty for _, qty in self._sell_capacities(code, local_only=local_only,
                                                        lot_ids=lot_ids, own_order=own_order))

    def _plan_sale(self, code, qty, *, local_only=False, lot_ids=None, own_order=None, exact_allocation=None):
        capacities = self._sell_capacities(code, local_only=local_only, lot_ids=lot_ids, own_order=own_order)
        if exact_allocation is not None:
            capacities = [(lot, min(available, int(exact_allocation.get(lot.get("lot_id"), 0))))
                          for lot, available in capacities]
        available_qty = sum(available for _, available in capacities)
        self.validate_sell_quantity(code, qty, available_qty)
        if qty > available_qty:
            raise ValueError("可卖数量不足；目标批次可能已冻结或 A 股当日买入尚不可卖出")
        remaining, plan = qty, []
        for lot, available in capacities:
            used = min(remaining, available)
            if used:
                plan.append((lot, used))
                remaining -= used
            if not remaining:
                break
        return plan

    def reset(self, initial_cash: float) -> None:
        self.data["cash"] = round(float(initial_cash), 2)
        self.data["initial_cash"] = round(float(initial_cash), 2)
        self.data["lots"] = []
        self.data["trades"] = []
        self.data["pending_orders"] = []
        self.data["position_history"] = []
        self.data["account_history"] = []
        self.save()

    def add_pending_order(self, action: str, quote: Quote, qty: int, limit_price: float, operator: str, reason: str = "", *, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        action_name = action.upper()
        qty = parse_order_quantity(qty)
        limit_price = float(limit_price)
        active_count = sum(str(order.get("code") or "") == quote.code for order in self.active_pending_orders())
        if active_count >= MAX_PENDING_PER_CODE:
            raise ValueError(f"{quote.code} 已有 {active_count} 条活动委托，同代码最多 {MAX_PENDING_PER_CODE} 条")
        if action_name not in ("BUY", "SELL") or qty <= 0 or not math.isfinite(limit_price) or limit_price <= 0:
            raise ValueError("委托方向、数量或限价无效")
        targets, sale_plan = None, None
        if action_name == "BUY":
            self.validate_buy_quantity(quote.code, qty)
            required = round(limit_price * qty, 2)
            available = self.available_cash()
            if required > available + 1e-6:
                raise ValueError(f"可用资金不足；该买入委托需冻结 {self.runtime.money(required, quote.currency)}，当前剩余可用资金 {self.runtime.money(available)}")
        elif action_name == "SELL":
            targets = self._target_lot_ids(metadata.get("target_lot_ids") if metadata else None)
            if targets is not None:
                valid_ids = {lot.get("lot_id") for lot in self.data.get("lots", [])
                             if lot.get("code") == quote.code and lot.get("local_signal_id") and int(lot.get("qty") or 0) > 0}
                if not set(targets).issubset(valid_ids):
                    raise ValueError("目标持仓批次不存在或不属于该证券的本地策略持仓")
            sale_plan = self._plan_sale(quote.code, qty, lot_ids=targets,
                                        local_only=bool(metadata and metadata.get("local_signal_id")))
        order = {
            "id": self.runtime.now_str() + f"-{len(self.data.get('pending_orders') or []):04d}",
            "created_at": self.runtime.now_str(),
            "operator": operator,
            "action": action_name,
            "code": quote.code,
            "name": quote.name,
            "qty": qty,
            "limit_price": round(limit_price, 4),
            "last_price": round(float(quote.price), 4),
            "currency": quote.currency,
            "status": "ACTIVE",
            "reason": reason,
        }
        for key in ("local_signal_id", "local_auto_event_id", "structure_stop", "signal_date",
                    "signal_confirmed_at", "local_model", "local_submission_kind", "local_entry_policy",
                    "protection_scope", "signal_origin_date", "local_expires_at",
                    "local_buy_ttl_sessions", "local_exit_reprice_sessions", "local_interval", "local_execution_interval",
                    "local_buy_ttl_bars", "local_exit_reprice_bars"):
            if metadata and key in metadata:
                order[key] = metadata[key]
        if sale_plan is not None:
            self.ensure_lot_ids(save=False)
            order["lot_allocations"] = {lot["lot_id"]: amount for lot, amount in sale_plan}
            if targets is not None:
                order["target_lot_ids"] = targets
        self.data.setdefault("pending_orders", []).append(order)
        self.save()
        return order

    def active_pending_orders(self) -> list[dict[str, Any]]:
        return [o for o in self.data.get("pending_orders") or [] if o.get("status") == "ACTIVE"]

    def resolve_active_pending_order(self, order_id: str = "", code: str = "", action: str = "") -> tuple[dict[str, Any] | None, str | None]:
        order_id = str(order_id or "").strip()
        code = normalize_code(str(code or "")) or ""
        action = str(action or "").strip().upper()
        matches = self.active_pending_orders()
        if order_id:
            matches = [order for order in matches if str(order.get("id") or "") == order_id]
        if code:
            matches = [order for order in matches if str(order.get("code") or "") == code]
        if action:
            matches = [order for order in matches if str(order.get("action") or "").upper() == action]
        if not matches:
            return None, "No matching active pending order."
        if len(matches) > 1:
            return None, "Multiple active pending orders matched; please provide order_id."
        return matches[0], None

    def cancel_matching_pending_order(self, order_id: str = "", code: str = "", action: str = "", reason: str = "") -> dict[str, Any]:
        order, error = self.resolve_active_pending_order(order_id, code, action)
        if error or order is None:
            raise ValueError(error or "No matching active pending order.")
        order["status"] = "CANCELLED"
        order["cancelled_at"] = self.runtime.now_str()
        if reason:
            order["cancel_reason"] = reason
        self.save()
        return order

    def update_pending_order(
        self,
        order_id: str = "",
        code: str = "",
        action: str = "",
        qty: int | None = None,
        limit_price: float | None = None,
        quote: Quote | None = None,
        reason: str = "",
    ) -> dict[str, Any]:
        order, error = self.resolve_active_pending_order(order_id, code, action)
        if error or order is None:
            raise ValueError(error or "No matching active pending order.")
        action_name = str(order.get("action") or "").upper()
        target_code = str(order.get("code") or "")
        new_qty = parse_order_quantity(qty if qty is not None else order.get("qty"))
        new_limit_price = float(limit_price if limit_price is not None else float(order.get("limit_price") or 0))
        if new_qty <= 0 or not math.isfinite(new_limit_price) or new_limit_price <= 0:
            raise ValueError("Updated qty and limit_price must be greater than 0.")
        if action_name == "BUY":
            self.validate_buy_quantity(target_code, new_qty)
            current_reserved = float(order.get("limit_price") or 0) * int(order.get("qty") or 0)
            available = round(self.cash - self.reserved_cash() + current_reserved, 2)
            required = round(new_limit_price * new_qty, 2)
            if required > available + 1e-6:
                raise ValueError(f"Available cash is not enough for updated buy order; required {required:.2f}, available {available:.2f}.")
        elif action_name == "SELL":
            sale_plan = self._plan_sale(target_code, new_qty,
                                        local_only=bool(order.get("local_signal_id")),
                                        lot_ids=order.get("target_lot_ids"), own_order=order,
                                        exact_allocation=order.get("lot_allocations") if new_qty == int(order["qty"]) else None)
        else:
            raise ValueError("Unsupported pending order action.")
        if action_name == "SELL":
            self.ensure_lot_ids(save=False)
            order["lot_allocations"] = {lot["lot_id"]: amount for lot, amount in sale_plan}
        order["qty"] = new_qty
        order["limit_price"] = round(new_limit_price, 4)
        if quote:
            order["last_price"] = round(float(quote.price), 4)
            order["name"] = quote.name
            order["currency"] = quote.currency
        order["updated_at"] = self.runtime.now_str()
        if reason:
            order["update_reason"] = reason
        self.save()
        return order

    def cancel_pending_order(self, order_id: str) -> bool:
        for order in self.data.get("pending_orders") or []:
            if order.get("id") == order_id and order.get("status") == "ACTIVE":
                order["status"] = "CANCELLED"
                order["cancelled_at"] = self.runtime.now_str()
                self.save()
                return True
        return False

    def buy(self, quote: Quote, qty: int, operator: str = "用户", reason: str = "", *, pending_order_id: str = "") -> dict[str, Any]:
        qty = parse_order_quantity(qty)
        self.validate_buy_quantity(quote.code, qty)
        if not math.isfinite(quote.price) or quote.price <= 0:
            raise ValueError("成交价格无效")
        own_order = next((order for order in self.active_pending_orders()
                          if pending_order_id and order.get("id") == pending_order_id
                          and order.get("code") == quote.code and order.get("action") == "BUY"), None)
        own_reserved = float(own_order["limit_price"]) * int(own_order["qty"]) if own_order else 0.0
        cost = quote.price * qty
        if cost > self.cash - self.reserved_cash() + own_reserved + 1e-6:
            raise ValueError("可用资金不足")
        self.set_cash(self.cash - cost)
        self.data.setdefault("lots", []).append(
            {
                "lot_id": str(uuid4()),
                "code": quote.code,
                "name": quote.name,
                "qty": int(qty),
                "buy_price": quote.price,
                "actual_price": quote.price,
                "breakeven_price": quote.price,
                "buy_date": self.runtime.today_str(),
                "buy_time": self.runtime.now_str(),
                "currency": quote.currency,
            }
        )
        trade = {
            "time": self.runtime.now_str(),
            "operator": operator,
            "action": "BUY",
            "code": quote.code,
            "name": quote.name,
            "qty": int(qty),
            "price": quote.price,
            "amount": cost,
            "profit": 0.0,
            "reason": reason,
        }
        self.data.setdefault("trades", []).append(trade)
        if own_order:
            lot = self.data["lots"][-1]
            for key in ("local_signal_id", "structure_stop", "protection_scope", "signal_origin_date", "local_interval"):
                if key in own_order:
                    lot[key] = own_order[key]
            own_order.update(status="FILLED", filled_at=self.runtime.now_str(), filled_price=round(quote.price, 4))
            own_order.pop("wait_reason", None)
        self.save()
        return trade

    def sell(self, quote: Quote, qty: int, operator: str = "用户", reason: str = "", *, local_only: bool = False, pending_order_id: str = "") -> dict[str, Any]:
        qty = parse_order_quantity(qty)
        if not math.isfinite(quote.price) or quote.price <= 0:
            raise ValueError("成交价格无效")
        own_order = self._own_sell_order(quote.code, pending_order_id)
        if pending_order_id and own_order is None:
            raise ValueError("未找到对应的活动卖出委托")
        if own_order and qty != int(own_order["qty"]):
            raise ValueError("成交数量须与委托数量一致，请先改单")
        plan = self._plan_sale(quote.code, qty,
                               local_only=local_only or bool(own_order and own_order.get("local_signal_id")),
                               lot_ids=own_order.get("target_lot_ids") if own_order else None,
                               own_order=own_order,
                               exact_allocation=own_order.get("lot_allocations") if own_order else None)
        proceeds = 0.0
        profit = 0.0
        allocations: list[tuple[dict[str, Any], int]] = []
        for lot, use_qty in plan:
            allocations.append((lot, int(lot["qty"]) - use_qty))
            proceeds += quote.price * use_qty
            breakeven = lot.get("breakeven_price")
            breakeven_price = float((lot.get("buy_price") or 0) if breakeven in (None, "") else breakeven)
            profit += (quote.price - breakeven_price) * use_qty
        # Complete validation/calculation before changing any lot or cash balance.
        for lot, remaining_qty in allocations:
            lot["qty"] = remaining_qty
        self.data["lots"] = [lot for lot in self.data.get("lots", []) if int(lot.get("qty") or 0) > 0]
        self.set_cash(self.cash + proceeds)
        trade = {
            "time": self.runtime.now_str(),
            "operator": operator,
            "action": "SELL",
            "code": quote.code,
            "name": quote.name,
            "qty": int(qty),
            "price": quote.price,
            "amount": proceeds,
            "profit": profit,
            "reason": reason,
        }
        self.data.setdefault("trades", []).append(trade)
        if own_order:
            own_order.update(status="FILLED", filled_at=self.runtime.now_str(), filled_price=round(quote.price, 4))
            own_order.pop("wait_reason", None)
        self.save()
        return trade

    def positions(self) -> dict[str, dict[str, Any]]:
        pos: dict[str, dict[str, Any]] = {}
        realized_by_code: dict[str, float] = {}
        for trade in self.data.get("trades") or []:
            if trade.get("action") == "SELL":
                code = str(trade.get("code") or "")
                realized_by_code[code] = realized_by_code.get(code, 0.0) + float(trade.get("profit") or 0)
        for lot in self.data.get("lots", []):
            code = lot.get("code")
            qty = int(lot.get("qty") or 0)
            if not code or qty <= 0:
                continue
            item = pos.setdefault(
                code,
                {
                    "code": code,
                    "name": lot.get("name") or code,
                    "qty": 0,
                    "available": 0,
                    "cost_amount": 0.0,
                    "actual_cost_amount": 0.0,
                    "actual_cost_complete": True,
                    "currency": lot.get("currency") or "CNY",
                },
            )
            item["qty"] += qty
            breakeven = lot.get("breakeven_price")
            breakeven_price = float((lot.get("buy_price") or 0) if breakeven in (None, "") else breakeven)
            item["cost_amount"] += breakeven_price * qty
            actual_price = lot.get("actual_price")
            if actual_price in (None, ""):
                item["actual_cost_complete"] = False
            else:
                item["actual_cost_amount"] += float(actual_price) * qty
            if code.startswith("hk") or str(lot.get("buy_date", self.runtime.today_str())) < self.runtime.today_str():
                item["available"] += qty
        for item in pos.values():
            qty = int(item["qty"])
            base_cost_amount = float(item["cost_amount"])
            realized = realized_by_code.get(str(item["code"]), 0.0)
            breakeven_cost_amount = base_cost_amount - realized
            item["base_cost_amount"] = base_cost_amount
            item["realized_profit"] = realized
            item["breakeven_cost_amount"] = breakeven_cost_amount
            item["avg_cost"] = base_cost_amount / qty if qty else 0.0
            item["breakeven_cost"] = breakeven_cost_amount / qty if qty else 0.0
            item["cost_amount"] = breakeven_cost_amount
            if item.get("actual_cost_complete"):
                item["actual_avg_cost"] = item["actual_cost_amount"] / qty if qty else 0.0
            else:
                item["actual_avg_cost"] = None
        return pos

    def record_position_history(self, rows: list[dict[str, Any]]) -> None:
        history = list(self.data.get("position_history") or [])
        by_key = {(str(item.get("date")), str(item.get("code"))): item for item in history}
        changed = False
        for row in rows:
            key = (str(row.get("date")), str(row.get("code")))
            old = by_key.get(key)
            if old != row:
                by_key[key] = row
                changed = True
        if changed:
            merged = sorted(by_key.values(), key=lambda x: (str(x.get("date")), str(x.get("code"))))
            self.data["position_history"] = merged[-1000:]
            self.save()

    def record_account_history(self, row: dict[str, Any], limit: int = 1500) -> None:
        history = self.data.get("account_history") or []
        if not isinstance(history, list):
            history = []
        normalized = row.copy()
        normalized["date"] = str(normalized.get("date") or self.runtime.today_str())
        normalized["time"] = str(normalized.get("time") or self.runtime.now_str())[:16]
        by_key = {(str(item.get("date")), str(item.get("time"))): item for item in history if isinstance(item, dict)}
        key = (normalized["date"], normalized["time"])
        if by_key.get(key) == normalized:
            return
        by_key[key] = normalized
        merged = sorted(by_key.values(), key=lambda x: (str(x.get("date")), str(x.get("time"))))
        self.data["account_history"] = merged[-limit:]
        self.save()
