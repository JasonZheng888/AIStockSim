"""Opt-in causal recursive research model backed by completed producers.

The lowest computational level is built from actually confirmed segments at
the supplied bar precision. Trading starts at L1, whose centre constituents
and A/C comparisons are completed L0 movement types. Minute periods are not
recursive levels. The conservative completion partition is explicit; this is
not advertised as the complete unique decomposition of Chan theory.
"""
from __future__ import annotations

from bisect import bisect_right
from copy import deepcopy

from chan_movements import (POLICY, COMPLETION_POLICIES, COMPLETION_SCOPES,
                            analyze_completed_movements, base_segments_as_units)
from chan_strategy import analyze_chan, _validated

MODEL = "recursive_completed_subset"
FIRST_RETURN_MODEL = "recursive_first_return_subset"
STRATEGY_NAME = "递归完成走势研究（保守子集）"
FIRST_RETURN_STRATEGY_NAME = "递归完成走势研究（首回试分解子集）"


def recursive_signals(level_result: dict, lower_types: list[dict], bars: list[dict],
                      *, mode: str = "first_second_third") -> dict:
    """Signals from real completed first lower returns, never pen proxies.

This public research entry also supports externally verified completed-type
fixtures. Actual live inputs are produced by ``analyze_recursive_chan``.
    """
    if mode not in ("third_buy", "second_third", "first_second_third"):
        raise ValueError("Unknown recursive strategy mode")
    if level_result.get("higher_input_allowed") is False or level_result.get("signal_source") is False:
        raise ValueError("Observational trend context cannot produce executable signals")
    level = level_result["level"]
    completion_policy = level_result.get("completion_policy", "preserve_trend")
    if completion_policy not in COMPLETION_POLICIES:
        raise ValueError("Unknown movement completion policy")
    completion_scope = level_result.get("scope", COMPLETION_SCOPES[completion_policy])
    model = FIRST_RETURN_MODEL if completion_policy == "first_completed_return" else MODEL
    if level < 1:
        return {"signal_history": [], "candidate_history": [], "confirmation_history": [],
                "pending_candidates": [], "structural_anchor_history": [],
                "reason": "precision atoms are not completed lower movement types; trading is disabled at L0"}
    if any(not u.get("completed") or u.get("kind") not in ("trend", "consolidation")
           or u.get("level") != level - 1 or not u.get("centers") for u in lower_types):
        raise ValueError("Recursive trade signals require actual completed lower movement types")
    price_by_time = {b["date"]: b for b in bars}
    dates = [b["date"] for b in bars]
    events, candidates, transitions, structural_anchors = [], [], [], []
    anchor_state = {}

    def event(kind, unit, known, evidence, *, anchor=None):
        if known not in price_by_time:
            raise ValueError("A signal proof must have an actual observed confirmation bar")
        buy = kind.endswith("buy")
        stop = float(unit["low"]) if buy else None
        identity_prefix = f"recursive:{completion_policy}:L{level}:{kind}:" if completion_policy == "first_completed_return" else f"recursive:L{level}:{kind}:"
        identity = identity_prefix + unit["id"] + ":" + known
        row = {"status": "confirmed", "signal": "buy" if buy else "sell", "kind": kind,
               "signal_id": identity, "pattern": f"recursive_L{level}_{kind}",
               "confirmed_date": known, "pivot_date": unit["end_date"],
               "physical_end_date": unit["end_date"], "stop_price": stop,
               "reference_price": float(price_by_time[known]["close"]),
               "model": model, "level": level, "lower_level": level - 1,
               "completed_lower_type_id": unit["id"], "evidence": deepcopy(evidence),
               "completion_scope": completion_scope,
               "protection_scope": "completed_lower_movement_full_low" if buy else None,
               "reason": f"L{level} {'买' if buy else '卖'}点；使用真正完成的L{level - 1}走势及其实际确认时间。"}
        if completion_policy == "first_completed_return":
            row["completion_policy"] = completion_policy
        if anchor is not None:
            row["first_point_anchor"] = anchor["signal_id"]
            old = anchor["evidence"]["C"]
            row["second_point_strength"] = ("weak_below_first" if unit["low"] < old["low"] else "holding_above_first") if buy else (
                "weak_above_first" if unit["high"] > old["high"] else "holding_below_first")
            row["reason"] += " 弱二买可低于一买；此处没有把旧一买低点当作二买定义门槛。" if buy else ""
        if buy:
            row["candidate_confirmed_date"] = known
            candidates.append({**deepcopy(row), "status": "candidate_from_completed_structure"})
            # A completed type can be known late. A price already observed
            # below its protection after its physical endpoint cannot be
            # revived simply because the confirmation quote rebounded.
            left = bisect_right(dates, unit["end_date"])
            right = bisect_right(dates, known)
            failed = next((b for b in bars[left:right] if b["low"] <= stop), None)
            if failed is not None or row["reference_price"] <= stop:
                transitions.append({"status": "candidate_invalidated", "confirmed_date": known,
                                    "signal_id": identity, "kind": kind,
                                    "reason": "completed structure protection already invalid after physical endpoint",
                                    "first_invalid_observation": failed["date"] if failed else known,
                                    "stop_price": stop})
                return row, False
            transitions.append({"status": "candidate_confirmed", "confirmed_date": known,
                                "signal_id": identity, "kind": kind,
                                "completion_evidence": deepcopy(evidence)})
        enabled = not buy or kind == "third_buy" or (kind == "second_buy" and mode in ("second_third", "first_second_third")) or (kind == "first_buy" and mode == "first_second_third")
        if enabled:
            events.append(row)
        return row, True

    # First points exist structurally even when a user chooses a mode that
    # trades only later points. The anchor is not a position/holding rule.
    sources = []
    for record in level_result["divergence_history"]:
        proof = record["evidence"]
        if not proof.get("completed_comparable_types"):
            continue
        if proof["classification"] == "trend":
            kind = "first_buy" if proof["direction"] == "down" else "first_sell"
            sources.append((record["confirmed_date"], 0, "first", kind, proof))
        elif proof["direction"] == "up":
            sources.append((record["confirmed_date"], 0, "range", "range_divergence_sell", proof))
    for unit in lower_types:
        sources.append((unit["confirmed_date"], 1, "lower", "", unit))
    for record in level_result["retest_history"]:
        if record["successful"]:
            sources.append((record["confirmed_date"], 2, "third", record["kind"], record))
    sources.sort(key=lambda e: (e[0], e[1], e[4].get("index", -1)))
    for known, _, source, kind, proof in sources:
        if source in ("first", "range"):
            row, accepted = event(kind, proof["C"], known, proof)
            if source == "first":
                structural_anchors.append(deepcopy(row))
                side = "buy" if kind == "first_buy" else "sell"
                anchor_state[side] = {"anchor": row, "C_index": proof["C"]["index"],
                                      "rebound": None, "state": "awaiting_completed_opposite_rebound"}
        elif source == "third":
            event(kind, proof["return_type"], known,
                  {"rule": "first_completed_lower_return_outside_fixed_center", **deepcopy(proof)})
        else:
            unit = proof
            for side, state in list(anchor_state.items()):
                anchor = state["anchor"]
                c = anchor["evidence"]["C"]
                if unit["index"] <= state["C_index"] or unit["start_date"] < c["end_date"]:
                    continue
                rebound_direction = "up" if side == "buy" else "down"
                if state["rebound"] is None:
                    if unit["direction"] == rebound_direction:
                        state["rebound"] = deepcopy(unit)
                        state["state"] = "awaiting_first_completed_lower_retest"
                    else:
                        # The proposed turn has continued in its old direction;
                        # the next directionally opposite first point must be
                        # observed afresh, not selected from future alternatives.
                        del anchor_state[side]
                elif unit["direction"] != rebound_direction:
                    second_kind = "second_buy" if side == "buy" else "second_sell"
                    evidence = {"rule": "first_completed_lower_retest_after_first_point_rebound",
                                "first_point": deepcopy(anchor), "rebound": deepcopy(state["rebound"]),
                                "return_type": deepcopy(unit), "first_return_consumed": True,
                                "weak_lower_low_allowed": side == "buy"}
                    event(second_kind, unit, max(known, anchor["confirmed_date"], state["rebound"]["confirmed_date"]), evidence, anchor=anchor)
                    del anchor_state[side]
    events.sort(key=lambda e: (e["confirmed_date"], e["signal_id"]))
    candidates.sort(key=lambda e: (e["confirmed_date"], e["signal_id"]))
    transitions.sort(key=lambda e: (e["confirmed_date"], e["signal_id"]))
    pending = [{"kind": "second_buy" if side == "buy" else "second_sell", "state": state["state"],
                "first_point_anchor": state["anchor"]["signal_id"], "confirmed_date": state["anchor"]["confirmed_date"],
                "rebound": deepcopy(state["rebound"]), "requires_completed_lower_type": True}
               for side, state in anchor_state.items()]
    return {"signal_history": events, "candidate_history": candidates,
            "confirmation_history": transitions, "pending_candidates": pending,
            "structural_anchor_history": structural_anchors}


def analyze_recursive_chan(bars: list[dict], mode: str = "first_second_third", *,
                           levels: int = 3, signal_level: int = 1, precision: str = "5m",
                           completion_policy: str = "first_completed_return") -> dict:
    """Opt-in recursion, defaulting to the explicit first-return partition.

    ``preserve_trend`` reproduces the previous partition and signal journal.
    The first-return observer is diagnostic only and is never a signal source.
    """
    early = completion_policy == "first_completed_return"
    scope = COMPLETION_SCOPES[completion_policy] if completion_policy in COMPLETION_POLICIES else POLICY
    result = {"strategy": FIRST_RETURN_STRATEGY_NAME if early else STRATEGY_NAME,
              "model": FIRST_RETURN_MODEL if early else MODEL, "mode": mode,
              "completion_policy": completion_policy,
              "confirmation": "completed_lower_type", "status": "insufficient_data",
              "signal": "wait", "signal_id": "", "pattern": "none", "confirmed_date": None,
              "pivot_date": None, "stop_price": None, "reference_price": None,
              "reason": "等待已锁线段形成并完成基础走势，再递归；未完成走势不形成上级中枢。",
              "signals": [], "signal_history": [], "candidate_history": [], "confirmation_history": [],
              "pending_candidates": [], "divergence_history": [], "center_history": [],
              "movement_history": [], "expansion_history": [], "levels": [],
              "structures": {"fractals": [], "strokes": [], "segments": [], "centers": [], "movements": []},
              "bar_count": 0, "warnings": [
                  ("首个完整回试在中枢外即封单中枢盘整；可能把多中枢趋势拆为多个盘整。另保留趋势观察，但不与本分解混供父级或派发信号。"
                   if early else
                   "递归保守研究子集，不是完整缠论唯一分解；顺势中枢破坏可结束盘整，本分解选择延后供给以保留趋势延续。"),
                  "线段只是指定K线精度的基础原子；未使用不存在的更细历史，递归级别不等于5/30/60分钟。",
                  "真实已完成下级回试仍会晚于极值；未完成回试不买，旧一买低点不作为弱二买定义门槛。"],
              "scope": scope, "base_precision": precision, "signal_level": signal_level}
    if completion_policy not in COMPLETION_POLICIES:
        result.update(status="data_error", reason="Unknown movement completion policy")
        return result
    if not isinstance(levels, int) or isinstance(levels, bool) or levels < 2 or levels > 8 or not 1 <= signal_level < levels:
        result.update(status="data_error", reason="Recursive research requires 2..8 computational levels and a signal level >=1 below levels")
        return result
    if mode not in ("third_buy", "second_third", "first_second_third"):
        result.update(status="data_error", reason="Unknown recursive strategy mode")
        return result
    try:
        raw = _validated(bars)
    except (ValueError, TypeError, AttributeError) as exc:
        result.update(status="data_error", reason=str(exc))
        return result
    if not raw:
        return result
    result.update(bar_count=len(raw), reference_price=raw[-1]["close"])
    # Reuse only the unchanged strict inclusion/fractal/pen/complete segment
    # bootstrap. Its pen-centre proxy trade signals are discarded completely.
    bootstrap = analyze_chan(raw, mode="third_buy", confirmation="legacy")
    result["standard_bar_count"] = bootstrap["standard_bar_count"]
    structures = bootstrap["structures"]
    atoms = base_segments_as_units({"segments": structures["segments"]}, structures["strokes"], raw, precision=precision)
    lower = atoms
    for level in range(levels):
        produced = analyze_completed_movements(lower, level=level, bars=raw, base_precision=precision,
                                               completion_policy=completion_policy)
        result["levels"].append(produced)
        if level == signal_level:
            result.update(recursive_signals(produced, lower, raw, mode=mode))
        lower = produced["completed"]
    result["center_history"] = sorted([e for level in result["levels"] for e in level["center_history"]], key=lambda e: (e["confirmed_date"], e["level"]))
    result["movement_history"] = sorted([e for level in result["levels"] for e in level["movement_history"]], key=lambda e: (e["confirmed_date"], e["level"]))
    result["expansion_history"] = sorted([e for level in result["levels"] for e in level["expansion_history"]], key=lambda e: (e["confirmed_date"], e["level"]))
    result["divergence_history"] = sorted([e for level in result["levels"] for e in level["divergence_history"]], key=lambda e: (e["confirmed_date"], e["level"]))
    result["structures"] = {"fractals": structures["fractals"], "strokes": structures["strokes"],
                            "segments": structures["segments"], "segment_pending": structures["segment_pending"],
                            "precision_atoms": atoms,
                            "centers": result["levels"][signal_level]["centers"],
                            "movements": [m for level in result["levels"] for m in level["completed"]]}
    result["signals"] = [e for e in result["signal_history"] if e["confirmed_date"] == raw[-1]["date"]]
    result["confirmation_summary"] = {"candidate_count": len(result["candidate_history"]),
                                      "pending": len(result["pending_candidates"]),
                                      "invalidated": sum(e["status"] == "candidate_invalidated" for e in result["confirmation_history"]),
                                      "confirmed": sum(e["status"] == "candidate_confirmed" for e in result["confirmation_history"])}
    if result["signals"]:
        result.update(result["signals"][-1])
    elif len(raw) >= 3:
        counts = [len(level["completed"]) for level in result["levels"]]
        result.update(status="observing" if result["levels"][signal_level]["centers"] else "forming_structure",
                      reason=f"基础已锁线段{len(atoms)}；各递归层已完成走势{counts}。当前没有新完成的L{signal_level - 1}首次回试买卖点；末端保留未完成。")
    return result
