"""Widget-independent complete watch-window quote adapter.

Rendering payloads retain legacy order, 13 columns, order-book labels/colors,
auction behavior, ETF precision and miniature candle data. No Qt is imported.
"""
from __future__ import annotations

import requests


def fetch_watch_rows(codes, *, short_code=False, name_length=0,
                     b1s1_display="qty", session=None):
    client = session if session is not None else requests
    requested_codes = []
    for c in codes:
        s = str(c).strip().lower()
        if s and s not in requested_codes:
            requested_codes.append(s)
    if not requested_codes:
        raise Exception("暂无数据，请添加自选")

    price_data = []
    sign_data = []
    rows_by_code = {}
    signs_by_code = {}

    def add_result(code, row, sign):
        rows_by_code[code] = row
        signs_by_code[code] = {**sign, "code": code}

    def fmt_vol(v):
        return f"{v}" if v<1e4 else (f"{v/1e4:.2f}万" if v<1e8 else f"{v/1e8:.2f}亿")

    def fmt_amt(v):
        return f"{v/1e4:.2f}万" if v<1e8 else (f"{v/1e8:.2f}亿" if v<1e12 else f"{v/1e12:.2f}万亿")

    # 港股优先使用东方财富；若失败或缺数据，再回退新浪 rt_hk 接口。
    hk_codes = [c for c in requested_codes if c.startswith("hk") and len(c) == 7]
    if hk_codes:
        try:
            import datetime
            secids = ",".join("116." + c[2:] for c in hk_codes)
            fields = "f12,f14,f2,f3,f4,f5,f6,f15,f16,f17,f18,f31,f32,f33,f34,f124"
            em_url = "https://push2.eastmoney.com/api/qt/ulist.np/get"
            em = client.get(
                em_url,
                params={"fltt": "2", "secids": secids, "fields": fields},
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=3,
            )
            payload = em.json()
            for item in (((payload or {}).get("data") or {}).get("diff") or []):
                code = "hk" + str(item.get("f12", "")).zfill(5)
                current_price = float(item.get("f2") or 0)
                change_pct = float(item.get("f3") or 0)
                change = float(item.get("f4") or 0)
                deals_vol = float(item.get("f5") or 0)
                deals_amt = float(item.get("f6") or 0)
                high_price = float(item.get("f15") or 0)
                low_price = float(item.get("f16") or 0)
                opening_price = float(item.get("f17") or current_price or 0)
                prev_close = float(item.get("f18") or 0)
                first_pur = float(item.get("f31") or 0)
                first_sell = float(item.get("f33") or 0)
                ts = int(item.get("f124") or 0)
                update_label = datetime.datetime.fromtimestamp(ts).strftime("%H:%M:%S") if ts > 0 else "-"
                name = str(item.get("f14") or "")

                arrow = " "
                if high_price > low_price:
                    if current_price == high_price:
                        arrow = "↑"
                    elif current_price == low_price:
                        arrow = "↓"
                if change == 0 and current_price and prev_close:
                    change = current_price - prev_close
                if change_pct == 0 and current_price and prev_close:
                    change_pct = (current_price / prev_close - 1) * 100

                b1_label = f"{first_pur:.3f}" if first_pur > 0 else "-"
                s1_label = f"{first_sell:.3f}" if first_sell > 0 else "-"
                avg = current_price
                k_payload = {"k": (opening_price, current_price, high_price, low_price, prev_close)}
                add_result(code, [
                    code[2:] if short_code else code,
                    name if name_length == 0 else name[:name_length],
                    f"{current_price:.3f}{arrow}",
                    f"{change:+.3f}",
                    f"{change_pct:+.2f}%",
                    b1_label,
                    s1_label,
                    "-",
                    fmt_vol(deals_vol),
                    fmt_amt(deals_amt),
                    f"{avg:.3f}",
                    update_label,
                    k_payload
                ], {
                    "delta": (change > 0) - (change < 0),
                    "commi": 0,
                    "avg": 0,
                    "b1": 1 if first_pur > 0 else 0,
                    "s1": -1 if first_sell > 0 else 0,
                })
        except Exception:
            pass

    sina_codes = []
    for s in requested_codes:
        if s in rows_by_code:
            continue
        sina_codes.append("rt_" + s if s.startswith("hk") else s)
    label = ",".join(sina_codes)
    lines = []
    if label:
        url = 'https://hq.sinajs.cn/list=' + label
        headers = {'Referer': 'https://finance.sina.com.cn', 'User-Agent': 'Mozilla/5.0'}
        r = client.get(url, headers=headers, timeout=3)
        r.encoding = 'gbk'
        lines = r.text.split('\n')
    for line in lines:
        if not line or '"' not in line:
            continue
        heads = line.split('="')[0].split('_')
        parts = line.split('="', 1)[1].rsplit('"', 1)[0].split(',')
        code = heads[-1]
        if code.startswith("rt_"):
            code = code[3:]

        def fval(index, default=0.0):
            try:
                return float(parts[index] or default)
            except Exception:
                return float(default)

        if code.startswith("hk"):
            if len(parts) < 19:
                continue

            name = parts[1] or parts[0]
            opening_price = fval(2)
            prev_close = fval(3)
            high_price = fval(4)
            low_price = fval(5)
            current_price = fval(6)
            change = fval(7)
            change_pct = fval(8)
            first_pur = fval(9)
            first_sell = fval(10)
            deals_amt = fval(11)
            deals_vol = fval(12)
            update_label = parts[18] if len(parts) > 18 and parts[18] else "-"

            if current_price == 0:
                current_price = prev_close
            if opening_price == 0:
                opening_price = current_price
                high_price = current_price
                low_price = current_price
            if change == 0 and current_price and prev_close:
                change = current_price - prev_close
            if change_pct == 0 and current_price and prev_close:
                change_pct = (current_price / prev_close - 1) * 100

            arrow = " "
            if high_price > low_price:
                if current_price == high_price:
                    arrow = "↑"
                elif current_price == low_price:
                    arrow = "↓"

            b1_label = f"{first_pur:.3f}" if first_pur > 0 else "-"
            s1_label = f"{first_sell:.3f}" if first_sell > 0 else "-"
            avg = current_price
            k_payload = {"k": (opening_price, current_price, high_price, low_price, prev_close)}
            add_result(code, [
                code[2:] if short_code else code,
                name if name_length == 0 else name[:name_length],
                f"{current_price:.3f}{arrow}",
                f"{change:+.3f}",
                f"{change_pct:+.2f}%",
                b1_label,
                s1_label,
                "-",
                fmt_vol(deals_vol),
                fmt_amt(deals_amt),
                f"{avg:.3f}",
                update_label,
                k_payload
            ], {
                "delta": (change > 0) - (change < 0),
                "commi": 0,
                "avg": 0,
                "b1": 1 if first_pur > 0 else 0,
                "s1": -1 if first_sell > 0 else 0,
            })
            continue

        if len(parts) < 32:
            continue

        name          = parts[0]
        opening_price = float(parts[1] or 0)   # 开盘
        prev_close    = float(parts[2] or 0)   # 昨收
        current_price = float(parts[3] or 0)   # 现价
        high_price    = float(parts[4] or 0)   # 当日最高
        low_price     = float(parts[5] or 0)   # 当日最低
        first_pur     = float(parts[6] or 0)   # 买一
        first_sell    = float(parts[7] or 0)   # 卖一
        deals_vol     = float(parts[8] or 0)   # 成交量
        deals_amt     = float(parts[9] or 0)   # 成交额
        purchaser     = [int(x or 0) for x in parts[10:19:2]]  # 买盘，股数
        pur_price     = [float(x or 0) for x in parts[11:20:2]]  # 买盘，价格
        seller        = [int(x or 0) for x in parts[20:29:2]]  # 卖盘，股数
        sel_price     = [float(x or 0) for x in parts[21:30:2]]  # 卖盘，价格
        update_date   = [int(x or 0) for x in parts[30].split('-')]  # 日期
        update_time   = [int(x or 0) for x in parts[31].split(':')]  # 时间
        update_label   = f"{update_time[0]:02d}:{update_time[1]:02d}:{update_time[2]:02d}" if len(update_time) >= 3 else "-"

        etf = code[2] in ('1','5')

        # 构建买一/卖一数据及其颜色信息，并添加位置箭头
        b1_label = ""
        s1_label = ""
        b1_color_sign = 0  # 买一颜色：1红 0中性 -1绿
        s1_color_sign = 0  # 卖一颜色：1红 0中性 -1绿

        # 决定小数精度用于比较是否相等（避免浮点微小误差）
        dec = 3 if etf else 2
        def almost_eq(a, b):
            try:
                return round(float(a), dec) == round(float(b), dec)
            except Exception:
                return False

        # 标记：买一箭头位于右侧 '<'，卖一箭头位于左侧 '>'
        buy_marker = " "
        sell_marker = " "
        if first_pur > 0 and almost_eq(current_price, first_pur):
            buy_marker = "<"
        if first_sell > 0 and almost_eq(current_price, first_sell):
            sell_marker = ">"

        if first_pur == first_sell > 0:
            # 集合竞价：配对量 / 未配对量
            # 此处不显示成交方向箭头（竞价阶段无 <> 指示），且配对量和未配对量使用统一颜色规则
            current_price = first_sell  # 9:15 ~ 9:25; 14:57 ~ 15:00 竞价
            paired = seller[0]
            # unpaired_sign: >0 表示买方优势，<0 表示卖方优势
            unpaired_sign = -seller[1] if seller[1] > 0 else purchaser[1]
            # 显示数量（手）或价格或数量和价格（手数(价格)）
            paired_cnt = int(paired/100)
            unpaired_cnt = int(unpaired_sign/100)
            b_price = f"{first_pur:.3f}" if etf else f"{first_pur:.2f}"
            s_price = f"{first_sell:.3f}" if etf else f"{first_sell:.2f}"
            mode = b1s1_display
            if mode == 'price':
                b1_label = f"{b_price}"
                s1_label = f"{s_price}"
            elif mode == 'both':
                b1_label = f"{paired_cnt:d}({b_price})"
                s1_label = f"{unpaired_cnt:+d}({s_price})"
            else:
                b1_label = f"{paired_cnt:d}"
                s1_label = f"{unpaired_cnt:+d}"
            # 竞价颜色：根据未配对量的方向
            if unpaired_sign > 0:
                b1_color_sign = 1
                s1_color_sign = 1
            elif unpaired_sign < 0:
                b1_color_sign = -1
                s1_color_sign = -1
            else:
                b1_color_sign = 0
                s1_color_sign = 0
        else:
            # 连续竞价：买一数量/卖一数量
            if first_pur > 0:
                cnt = f"{int(purchaser[0]/100)}"
                b_price = f"{first_pur:.3f}" if etf else f"{first_pur:.2f}"
                mode = b1s1_display
                if mode == 'price':
                    b1_label = f"{b_price}{buy_marker}"
                elif mode == 'both':
                    b1_label = f"{cnt}({b_price}){buy_marker}"
                else:
                    b1_label = f"{cnt}{buy_marker}"
            else:
                b1_label = f"-{buy_marker}"

            if first_sell > 0:
                cnt = f"{int(seller[0]/100)}"
                s_price = f"{first_sell:.3f}" if etf else f"{first_sell:.2f}"
                mode = b1s1_display
                if mode == 'price':
                    s1_label = f"{sell_marker}{s_price}"
                elif mode == 'both':
                    s1_label = f"{sell_marker}{cnt}({s_price})"
                else:
                    s1_label = f"{sell_marker}{cnt}"
            else:
                s1_label = f"{sell_marker}-"

            # 连续竞价时：买一固定红色，卖一固定绿色
            b1_color_sign = 1
            s1_color_sign = -1

        if current_price == 0:
            current_price = prev_close # 9:00 ~ 9:15 无数据
        if opening_price == 0:
            opening_price = current_price
            high_price = current_price
            low_price = current_price

        change = current_price - prev_close if prev_close else 0.0
        change_pct = (current_price / prev_close - 1) * 100 if prev_close else 0.0
        avg = (deals_amt / deals_vol) if deals_vol > 0 else prev_close # 均价
        p_sum, s_sum = sum(purchaser), sum(seller)
        committee = (100 * (p_sum - s_sum) / (p_sum + s_sum)) if (p_sum + s_sum) > 0 else 0.0 # 委比

        # 触及日高/低显示箭头
        arrow = " "
        if high_price > low_price:
            if current_price == high_price: arrow = "↑"
            elif current_price == low_price: arrow = "↓"

        k_payload = {"k": (opening_price, current_price, high_price, low_price, prev_close)}

        # "代码", "名称", "现价", "涨跌值", "涨跌幅", "买一", "卖一", "委比", "成交量", "成交额", "均价",  "K线"
        if code[2] not in ('1','5'):
            row_data = [
                code[2:] if short_code else code,
                name if name_length == 0 else name[:name_length],
                f"{current_price:.2f}{arrow}",
                f"{change:+.2f}",
                f"{change_pct:+.2f}%",
                b1_label,
                s1_label,
                f"{committee:+.2f}%",
                fmt_vol(deals_vol),
                fmt_amt(deals_amt),
                f"{avg:.2f}",
                update_label,
                k_payload
            ]
        else:
            row_data = [
                code[2:] if short_code else code,
                name if name_length == 0 else name[:name_length],
                f"{current_price:.3f}{arrow}",
                f"{change:+.3f}",
                f"{change_pct:+.2f}%",
                b1_label,
                s1_label,
                f"{committee:+.2f}%",
                fmt_vol(deals_vol),
                fmt_amt(deals_amt),
                f"{avg:.3f}",
                update_label,
                k_payload
            ]
        add_result(code, row_data, {
            "delta": (change > 0) - (change < 0),
            "commi": (committee > 0) - (committee < 0),
            "avg": (avg > prev_close) - (avg < prev_close),
            "b1": b1_color_sign,
            "s1": s1_color_sign,
        })

    for code in requested_codes:
        if code in rows_by_code:
            price_data.append(rows_by_code[code])
            sign_data.append(signs_by_code[code])
    if not price_data:
        raise Exception("暂无数据，请添加自选")
    return price_data, sign_data
