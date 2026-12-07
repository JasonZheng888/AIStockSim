"""Single-owner live matching, separated from widgets and network requests."""
import datetime as dt
import math
from .securities import parse_order_quantity
from .matching import (quote_limit_price, entry_invalidation_reason,
                       entry_history_invalidation_reason, signal_confirmation_error)


def match_pending_orders(store, quote_cache, risk_validator, runtime, *, history_by_code=None,
                         minute_history_by_code=None) -> int:
    executed = 0
    changed = False
    for order in store.data.get("pending_orders") or []:
        if order.get("status") != "ACTIVE":
            continue
        code = str(order.get("code") or "")
        action = str(order.get("action") or "").upper()
        local_id = str(order.get("local_signal_id") or "")
        interval = str(order.get("local_interval") or "1d")
        minute_order = bool(local_id and interval in ("5m", "30m", "60m"))
        from local_strategy_runtime import (completed_execution_rows, execution_bars_after,
                                            pending_lot_distributions, observation_timestamp)
        now = dt.datetime.now()
        execution_rows = completed_execution_rows((minute_history_by_code or {}).get(code, []), code, now) if minute_order else []
        applied_dates = (store.data.get("corporate_actions_applied") or {}).get(code, [])
        from corporate_action_catalog import KNOWN_ACTIONS
        # Every raw order needs the account's ex-date checkpoint, including
        # manual orders and new exits against old holdings. The main owner
        # applies verified entitlements before matching; a rejected adjustment
        # must not leave a manual path able to consume old quantities/prices.
        unapplied = any(a["ex_date"] <= now.date().isoformat() and a["ex_date"] not in applied_dates
                        for a in KNOWN_ACTIONS.get(code, []))
        if unapplied:
            order["wait_reason"] = "除权持仓/委托口径待核验；等待账户权益校正后使用原价撮合"
            changed = True
            continue
        validated_entry = bool(local_id and action == "BUY"
                               and order.get("local_entry_policy", "validated") == "validated")
        cancellation = None
        if validated_entry:
            if minute_order:
                try:
                    ttl = parse_order_quantity(order.get("local_buy_ttl_bars", 2))
                    base = order.get("created_at")
                    if observation_timestamp(base) is None:
                        raise ValueError("Missing actual order timestamp")
                    elapsed = execution_bars_after(execution_rows, code, base, now)
                    order["local_observed_execution_bars"] = len(elapsed)
                    if len(elapsed) >= ttl:
                        cancellation = "buy_order_expired"
                except (TypeError, ValueError):
                    order["wait_reason"] = "分钟买单缺少有效下单时间或5分钟委托时钟，等待修正"
                    changed = True
                    continue
            expiry = order.get("local_expires_at")
            if expiry:
                try:
                    deadline = dt.datetime.fromisoformat(str(expiry))
                    if deadline.tzinfo is not None:
                        deadline = deadline.astimezone().replace(tzinfo=None)
                    if dt.datetime.now() >= deadline:
                        cancellation = "buy_order_expired"
                except (ValueError, TypeError):
                    order["wait_reason"] = "策略买单有效期无效，等待修正"
                    changed = True
                    continue
            invalid_record = any(previous.get("local_signal_id") == local_id
                                 and previous.get("status") == "CANCELLED"
                                 and previous.get("cancel_reason") in ("buy_setup_invalidated", "buy_setup_invalidated_history")
                                 for previous in store.data.get("pending_orders", []))
            cancellation = ("buy_setup_invalidated_history" if invalid_record else cancellation)
            cancellation = entry_history_invalidation_reason(
                execution_rows if minute_order else (history_by_code or {}).get(code, []),
                str(order.get("signal_confirmed_at") or order.get("signal_date") or ""),
                order.get("structure_stop")) or cancellation
        if cancellation:
            order.update(status="CANCELLED", cancelled_at=runtime.now_str(), cancel_reason=cancellation,
                         wait_reason="策略买单已过有效期，已撤销" if cancellation == "buy_order_expired"
                         else "买点保护价曾失守，原策略买单已撤销")
            changed = True
            continue
        quote = quote_cache.get(code)
        if not quote:
            order["wait_reason"] = "缺少报价，等待刷新"
            changed = True
            continue
        if getattr(quote,"code",None)!=code:
            order["wait_reason"]="报价证券代码不匹配，等待正确行情"
            changed=True
            continue
        stale = runtime.quote_freshness_error(quote, dt.datetime.now())
        if stale:
            order["wait_reason"] = stale
            changed = True
            continue
        order["last_price"] = round(float(quote.price), 4)
        try:
            qty = parse_order_quantity(order.get("qty"))
            limit_price = float(order.get("limit_price") or 0)
        except (TypeError, ValueError, OverflowError):
            order.update(status="FAILED", failed_at=runtime.now_str(), error="委托数量或价格无效")
            changed = True
            continue
        if action not in ("BUY", "SELL") or not math.isfinite(limit_price) or limit_price <= 0:
            order.update(status="FAILED", failed_at=runtime.now_str(), error="委托方向或价格无效")
            changed = True
            continue
        if (local_id and action == "BUY" and order.get("local_entry_policy", "validated") == "validated"
                and entry_invalidation_reason(quote.price, order.get("structure_stop"))):
            order.update(status="CANCELLED", cancelled_at=runtime.now_str(),
                         cancel_reason="buy_setup_invalidated",
                         wait_reason="买点保护价已失守，原策略买单已撤销")
            changed = True
            continue
        protective = action == "SELL" and (local_id.startswith("stop:") or ":stop:" in local_id)
        if local_id and not protective:
            quote_stamp = observation_timestamp(str(getattr(quote,"asof_date","") or "") + " " + str(getattr(quote,"time_label","") or ""))
            confirmation_error = signal_confirmation_error(order.get("signal_confirmed_at") or order.get("signal_date"),
                min(now,quote_stamp) if minute_order and quote_stamp is not None else now.date(), interval=interval)
            if confirmation_error:
                order["wait_reason"] = confirmation_error
                changed = True
                continue
        if action == "SELL" and minute_order and order.get("local_exit_reprice_bars"):
            try:
                count = parse_order_quantity(order["local_exit_reprice_bars"])
                base = order.get("local_last_priced_at") or order.get("created_at")
                if observation_timestamp(base) is None:
                    raise ValueError("Missing repricing timestamp")
                elapsed = execution_bars_after(execution_rows, code, base, now)
                if len(elapsed) >= count:
                    order.setdefault("repricing_history", []).append({"at":runtime.now_str(),"execution_bar":elapsed[-1]["date"],
                        "previous_limit":limit_price,"new_limit":float(quote.price)})
                    limit_price = float(quote.price)
                    order.update(limit_price=limit_price,local_last_priced_at=runtime.now_str())
                    changed = True
            except (ValueError,TypeError):
                order["wait_reason"] = "分钟卖单重新报价时钟无效，等待修正"
                changed = True
                continue
        if action == "SELL" and local_id and order.get("local_exit_reprice_sessions"):
            from local_strategy_runtime import next_session
            previous_day = str(order.get("local_last_priced_date") or order.get("created_at") or "")[:10]
            if previous_day:
                try:
                    sessions = parse_order_quantity(order["local_exit_reprice_sessions"])
                    reprice_day = previous_day
                    for _ in range(sessions):
                        reprice_day = next_session(reprice_day, code, runtime.load_trading_calendar())
                    if str(quote.asof_date) >= reprice_day:
                        order.setdefault("repricing_history", []).append({"date": str(quote.asof_date),
                            "previous_limit": limit_price, "new_limit": float(quote.price)})
                        limit_price = float(quote.price)
                        order.update(limit_price=limit_price, local_last_priced_date=str(quote.asof_date))
                        changed = True
                except (ValueError, TypeError, AttributeError):
                    order["wait_reason"] = "卖单重新报价日期无效，等待修正"
                    changed = True
                    continue
        triggered = quote_limit_price(action, quote.price, limit_price) is not None
        if not triggered:
            order["wait_reason"] = "委托价格尚未触发"
            changed = True
            continue
        time_error = runtime.trading_time_error(code)
        if time_error:
            order["wait_reason"] = time_error
            changed = True
            continue
        try:
            risk_errors = risk_validator(action, quote, qty, quote.price, order, check_pending_limit=False)
            if risk_errors:
                order["status"] = "FAILED"
                order["failed_at"] = runtime.now_str()
                order["error"] = "风控拦截：" + "；".join(risk_errors)
                changed = True
                continue
            reason = f"限价委托触发，委托价 {limit_price:.3f}"
            if action == "BUY":
                store.buy(quote, qty, str(order.get("operator") or "用户"), reason,
                               pending_order_id=str(order.get("id") or ""))
            else:
                store.sell(quote, qty, str(order.get("operator") or "用户"), reason,
                                local_only=bool(order.get("local_signal_id")),
                                pending_order_id=str(order.get("id") or ""))
            order["status"] = "FILLED"
            order.pop("wait_reason", None)
            order["filled_at"] = runtime.now_str()
            order["filled_price"] = round(float(quote.price), 4)
            executed += 1
            changed = True
            if str(order.get("operator") or "").lower() in ("ai", "codex"):
                store.append_ai_log(
                    {
                        "source": "委托撮合",
                        "operator": str(order.get("operator") or ""),
                        "summary": f"{code} {action} {qty} 股触发成交，成交价 {quote.price:.3f}",
                        "submitted": 0,
                        "cancelled": 0,
                        "amended": 0,
                        "filled": 1,
                        "errors": [],
                        "orders": [order],
                    }
                )
        except ValueError as exc:
            order["wait_reason"] = str(exc)
            changed = True
        except Exception as exc:
            order["status"] = "FAILED"
            order["failed_at"] = runtime.now_str()
            order["error"] = str(exc)
            changed = True
    if changed:
        store.save()
    return executed
