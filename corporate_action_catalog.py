"""Known implementation notices, not an exhaustive market action database.

The historical catalog was independently reviewed through 2026-09-30.
Two already-announced 2026-10-12 distributions are included separately.
Only raw execution data may receive these actions. Unknown symbols and dates
beyond the review horizon retain an explicit completeness warning.
"""
from copy import deepcopy

REVIEWED_THROUGH = "2026-09-30"
NAMES = {'sh603986': '兆易创新',
 'sh688270': 'ST臻镭',
 'hk01810': '小米集团-W',
 'sh688110': '东芯股份',
 'sz300308': '中际旭创',
 'sh688256': '寒武纪'}
KNOWN_ACTIONS = {'sh603986': [{'ex_date': '2025-07-03',
               'record_date': '2025-07-02',
               'pay_date': '2025-07-03',
               'bonus_ratio': 0,
               'cash_per_share': 0.34,
               'reference_bonus_ratio': 0,
               'reference_cash_per_share': 0.3397,
               'source_url': 'https://static.cninfo.com.cn/finalpage/2025-06-27/1223997800.PDF'},
              {'ex_date': '2026-05-26',
               'record_date': '2026-05-25',
               'pay_date': '2026-05-26',
               'bonus_ratio': 0,
               'cash_per_share': 0.75,
               'reference_bonus_ratio': 0,
               'reference_cash_per_share': 0.75,
               'source_url': 'https://static.cninfo.com.cn/finalpage/2026-05-20/1225316589.PDF'}],
 'sh688270': [{'ex_date': '2026-06-17',
               'record_date': '2026-06-16',
               'pay_date': None,
               'bonus_ratio': 0.4,
               'cash_per_share': 0,
               'reference_bonus_ratio': 0.3993,
               'reference_cash_per_share': 0,
               'source_url': 'https://static.sse.com.cn/disclosure/listedinfo/announcement/c/new/2026-06-11/688270_20260611_LH5C.pdf',
               'shares_listed_date': '2026-06-17'}],
 'sh688110': [{'record_date': '2026-10-09',
               'ex_date': '2026-10-12',
               'pay_date': '2026-10-12',
               'shares_listed_date': '2026-10-12',
               'bonus_ratio': 0.49,
               'cash_per_share': 0.6,
               'reference_bonus_ratio': 0.49,
               'reference_cash_per_share': 0.5966,
               'source_url': 'https://static.sse.com.cn/disclosure/listedinfo/announcement/c/new/2026-09-29/688110_20260929_06I9.pdf',
               'reference_policy': 'Published final ex-reference formula: (previous_close - 0.5966) / (1 + '
                                   '0.49); Tencent 2026-10-12 preopen previous-reference 69.65 agrees for '
                                   'original 104.38. Actual holder receives 0.49 shares and 0.60 cash.'}],
 'sz300308': [{'ex_date': '2025-06-19',
               'record_date': '2025-06-18',
               'pay_date': '2025-06-19',
               'bonus_ratio': 0,
               'cash_per_share': 0.5,
               'reference_bonus_ratio': 0,
               'reference_cash_per_share': 0.5,
               'source_url': 'https://static.cninfo.com.cn/finalpage/2025-06-12/1223848087.PDF'},
              {'ex_date': '2025-10-13',
               'record_date': '2025-10-10',
               'pay_date': '2025-10-13',
               'bonus_ratio': 0,
               'cash_per_share': 0.4,
               'reference_bonus_ratio': 0,
               'reference_cash_per_share': 0.4,
               'source_url': 'https://static.cninfo.com.cn/finalpage/2025-09-26/1224687466.PDF'},
              {'ex_date': '2026-04-30',
               'record_date': '2026-04-29',
               'pay_date': '2026-04-30',
               'bonus_ratio': 0,
               'cash_per_share': 1,
               'reference_bonus_ratio': 0,
               'reference_cash_per_share': 1,
               'source_url': 'https://static.cninfo.com.cn/finalpage/2026-04-22/1225145429.PDF'},
              {'record_date': '2026-10-09',
               'ex_date': '2026-10-12',
               'pay_date': '2026-10-12',
               'bonus_ratio': 0,
               'cash_per_share': 1.2,
               'reference_bonus_ratio': 0,
               'reference_cash_per_share': 1.1939172,
               'source_url': 'https://static.cninfo.com.cn/finalpage/2026-09-28/1225584867.PDF'}],
 'sh688256': [{'ex_date': '2026-05-08',
               'record_date': '2026-05-07',
               'pay_date': '2026-05-08',
               'bonus_ratio': 0.49,
               'cash_per_share': 1.5,
               'reference_bonus_ratio': 0.49,
               'reference_cash_per_share': 1.5,
               'source_url': 'https://static.cninfo.com.cn/finalpage/2026-04-29/1225239047.PDF',
               'shares_listed_date': '2026-05-08'}]}


def actions_for_data(code, adjustment, last_date, explicit=None):
    """Return actions and limitations, rejecting double-adjusted execution."""
    raw = adjustment in ("none", "raw", "unadjusted")
    if explicit is not None:
        if explicit and not raw:
            raise ValueError("分红送转账本必须使用明确标为不复权的原价行情，不能叠加到前复权价格。")
        return deepcopy(explicit), ["使用显式提供的公司行动；完整性由该输入清单负责。"]
    if not raw:
        return [], ["当前行情为前复权或口径未核实：只作价格技术回测，未另加股份及现金分派；不是精确总回报模拟。"]
    if code not in KNOWN_ACTIONS:
        return [], ["该股票没有经核验的公司行动清单，分红送转账本完整性未确认。"]
    warnings = []
    if str(last_date)[:10] > REVIEWED_THROUGH:
        warnings.append("历史公司行动审查截至2026-09-30，另已纳入公告中的2026-10-12分派；后续期间完整性仍需核验。")
    return deepcopy(KNOWN_ACTIONS[code]), warnings
