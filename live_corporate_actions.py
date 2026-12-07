"""Atomic known-distribution updates for the local simulated account.

This is not a broker feed or a comprehensive corporate-action registry. It
handles the catalog's adjacent-session, same-day payments/share listings.
If an old position has already been sold after an unprocessed ex-date, its
record-date entitlement must be reconstructed separately; we never guess.
"""
from copy import deepcopy
from datetime import date
import math

from corporate_action_catalog import KNOWN_ACTIONS


def _number(value, label, *, nonnegative=False):
    if isinstance(value, bool):
        raise ValueError(f"{label}不是有效数值，分派权益未自动改写。")
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError(f"{label}不是有效数值，分派权益未自动改写。") from error
    if not math.isfinite(value) or (nonnegative and value < 0):
        raise ValueError(f"{label}不是有效有限数值，分派权益未自动改写。")
    return value


def _day(value, label):
    try:
        if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
            raise ValueError
    except (TypeError, ValueError) as error:
        raise ValueError(f"{label}缺失或不是YYYY-MM-DD日期，登记日权益需核验。") from error
    return value


def _quantity(value, label):
    if isinstance(value, bool):
        raise ValueError(f"{label}须为正整数股数。")
    numeric = _number(value, label)
    if numeric <= 0 or numeric != int(numeric):
        raise ValueError(f"{label}须为正整数股数。")
    return int(numeric)


def _shares(value):
    value = _number(value, "送转股份")
    integer = round(value)
    if not math.isclose(value, integer, rel_tol=0, abs_tol=1e-7):
        raise ValueError("零碎送转股份或委托分配需单独核验，未自动四舍五入。")
    return integer


def apply_known_distributions(store, code, asof):
    """Update a copy then save once; return newly applied ex-dates.

Call before price protection/order matching with a date-verified raw quote.
No historical trade or actual entry timestamp is rewritten. Dividend cash is
before personal income tax. Unknown actual purchase costs remain unknown.
Malformed acquisition dates never imply a record-date entitlement. All failures
are explicit ValueErrors and preserve the in-memory account; persistence uses
the store's normal atomic save contract. Source precision follows the catalog.
"""
    try:
        return _apply_known_distributions(store, code, asof)
    except ValueError:
        raise
    except Exception as error:
        raise ValueError(f"分派权益数据无效，账户未自动改写：{error}") from error


def _apply_known_distributions(store, code, asof):
    day = _day(asof, "行情日期")
    actions = [a for a in KNOWN_ACTIONS.get(code, []) if a['ex_date'] <= day]
    applied = store.data.get('corporate_actions_applied', {}).get(code, [])
    actions = [a for a in actions if a['ex_date'] not in applied]
    if not actions:
        return []
    data = deepcopy(store.data)
    total_cash, new_dates = 0., []
    for action in actions:
        ex, record = action['ex_date'], action['record_date']
        ratio = _number(action['bonus_ratio'], "送转比例", nonnegative=True)
        cash = _number(action['cash_per_share'], "每股现金分派", nonnegative=True)
        if cash and action.get('pay_date', ex) != ex:
            raise ValueError("延后派息需单独权益登记，未提前计入现金。")
        if ratio and action.get('shares_listed_date', ex) != ex:
            raise ValueError("延后上市股份需单独可卖量登记。")
        eligible = []
        for lot in data.get('lots', []):
            if lot.get('code') != code:
                continue
            if _number(lot.get('qty'), "持仓数量") == 0:
                # A retained closed historical lot has no record-date rights;
                # its absent acquisition metadata cannot block live holdings.
                continue
            _quantity(lot.get('qty'), "持仓数量")
            buy_day = _day(lot.get('buy_date'), "持仓买入日期")
            if buy_day <= record:
                eligible.append(lot)
        previous_sells = [t for t in data.get('trades', []) if t.get('code') == code and t.get('action') == 'SELL'
                          and str(t.get('time', ''))[:10] >= ex]
        historical_buys = [t for t in data.get('trades', []) if t.get('code') == code and t.get('action') == 'BUY'
                           and str(t.get('time', ''))[:10] <= record]
        if previous_sells and (eligible or historical_buys):
            raise ValueError("未处理分派后已有卖出记录，需核对登记日权益，未自动改写账户。")
        reference_cash = _number(action.get('reference_cash_per_share', cash), "除权参考现金", nonnegative=True)
        reference_ratio = _number(action.get('reference_bonus_ratio', ratio), "除权参考比例", nonnegative=True)
        def reference_price(price):
            value = _number(price, "原委托/保护价格", nonnegative=True)
            return (value-reference_cash)/(1+reference_ratio) if value > 0 else value
        changes, dividend = [], 0.
        for lot in eligible:
            old = _quantity(lot['qty'], "持仓数量")
            quantity = _shares(old*(1+ratio))
            paid = _number(old*cash, "现金分派金额", nonnegative=True)
            buy_price = _number(lot.get('buy_price'), "持仓买入成本", nonnegative=True)
            breakeven = lot.get('breakeven_price')
            if breakeven in (None, ''):
                breakeven = buy_price
            breakeven = _number(breakeven, "持仓回本成本")
            changes.append({'lot_id':lot.get('lot_id'), 'old_qty':old, 'new_qty':quantity, 'cash':paid})
            lot.setdefault('original_buy_price',buy_price)
            lot.setdefault('original_buy_quantity',old)
            lot.setdefault('original_entry_value',_number(old*buy_price, "原始买入金额", nonnegative=True))
            lot['buy_price'] = old*buy_price/quantity
            # Legacy/manual lots explicitly permit an absent/None/empty actual
            # cost. Scaling a display cost must not make that unknown fact known.
            if lot.get('actual_price') not in (None, ''):
                actual = _number(lot['actual_price'], "实际买入成本", nonnegative=True)
                lot['actual_price'] = old*actual/quantity
            lot['breakeven_price'] = (old*breakeven-paid)/quantity
            lot['qty'] = quantity
            lot['cash_dividends_received'] = _number(lot.get('cash_dividends_received',0), "既有现金分派", nonnegative=True)+paid
            if lot.get('structure_stop'):
                lot['structure_stop'] = reference_price(lot['structure_stop'])
            lot['corporate_price_basis_date'] = ex
            lot.setdefault('corporate_actions',[]).append(ex)
            dividend += paid
        orders = []
        for order in data.get('pending_orders', []):
            if order.get('code') != code or order.get('status') != 'ACTIVE':
                continue
            created_day = _day(str(order.get('created_at') or '')[:10], "委托创建日期")
            if created_day >= ex:
                continue
            old_order_quantity = _quantity(order.get('qty'), "委托数量")
            previous = {key:deepcopy(order.get(key)) for key in ('qty','limit_price','structure_stop','lot_allocations')}
            order['limit_price'] = reference_price(order['limit_price'])
            if order.get('structure_stop'):
                order['structure_stop'] = reference_price(order['structure_stop'])
            if order.get('action') == 'SELL':
                order['qty'] = _shares(old_order_quantity*(1+ratio))
                if order.get('lot_allocations'):
                    order['lot_allocations'] = {key:_shares(value*(1+ratio)) for key,value in order['lot_allocations'].items()}
                    if sum(order['lot_allocations'].values()) != order['qty']:
                        raise ValueError("送转后的卖单批次分配与委托股数不符，未自动改写。")
            order.setdefault('corporate_actions',[]).append(ex)
            orders.append({'order_id':order.get('id'),'before':previous,'after':{
                key:deepcopy(order.get(key)) for key in ('qty','limit_price','structure_stop','lot_allocations')}})
        total_cash = _number(total_cash+dividend, "累计现金分派", nonnegative=True)
        data.setdefault('corporate_action_events', []).append({'code':code,'ex_date':ex,'applied_asof':day,
            'cash_dividend_before_personal_tax':dividend,'lots':changes,'orders':orders,'source_url':action['source_url']})
        data.setdefault('corporate_actions_applied', {}).setdefault(code, []).append(ex)
        new_dates.append(ex)
    # All validations precede replacing the live dictionary. CNY notices only;
    # HK has no catalog distribution, so its independent cash is untouched.
    original_cash = _number(store.cash, "账户现金", nonnegative=True)
    new_cash = _number(original_cash+total_cash, "分派后现金", nonnegative=True)
    original_data = store.data
    try:
        store.data = data
        store.set_cash(new_cash)
        store.save()
    except Exception as error:
        store.data = original_data
        raise ValueError(f"分派权益保存失败，内存账户已恢复：{error}") from error
    return new_dates
