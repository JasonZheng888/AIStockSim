"""Causal standard-feature-sequence segment diagnostics (lessons 67 and 78).

Only locked strokes enter this module. A segment needs an overlap of its first
three strokes and an opposite-stroke feature fractal. Inclusion is reduced
sequentially. A gap between the first and middle feature requires the opposite
fractal of a second, reverse feature sequence; neither gap filling nor a gap-free
second fractal is required. New extremes before that confirmation invalidate the
candidate boundary. Initial containment without a known direction stays a
conservative warm-up. A retained physical boundary can also be confirmed when a
strictly completed opposite segment starts there and crosses the original start
(lesson 78); that proof cannot merge features across the proposed boundary.
This is not a claim to cover every unusual segment case.
These diagnostics neither establish recursive movement levels nor place trades.
"""

from __future__ import annotations

from collections import deque
from copy import deepcopy


def _feature(stroke: dict) -> dict:
    up = stroke["direction"] == "up"
    return {
        "low": stroke["low"], "high": stroke["high"],
        "low_pivot": stroke["index"] if up else stroke["index"] + 1,
        "high_pivot": stroke["index"] + 1 if up else stroke["index"],
        "source_strokes": [stroke["index"]], "bootstrap": False,
    }


def _reduce(features: list[dict], item: dict) -> None:
    if not features:
        features.append(item)
        return
    last = features[-1]
    included = (last["high"] >= item["high"] and last["low"] <= item["low"]) or (item["high"] >= last["high"] and item["low"] <= last["low"])
    if not included:
        features.append(item)
        return
    if len(features) == 1:
        # No previous non-contained pair: retain an envelope as warm-up and
        # exclude it from any decisive fractal, rather than invent a direction.
        high_new, low_new = item["high"] > last["high"], item["low"] < last["low"]
        last["bootstrap"] = True
    else:
        rising = last["high"] > features[-2]["high"]
        high_new = item["high"] > last["high"] if rising else item["high"] < last["high"]
        low_new = item["low"] > last["low"] if rising else item["low"] < last["low"]
    if high_new:
        last["high"], last["high_pivot"] = item["high"], item["high_pivot"]
    if low_new:
        last["low"], last["low_pivot"] = item["low"], item["low_pivot"]
    last["source_strokes"].extend(item["source_strokes"])


def _initial_overlap(strokes: list[dict]) -> bool:
    return len(strokes) == 3 and max(item["low"] for item in strokes) < min(item["high"] for item in strokes)


def _fractal(features: list[dict], direction: str) -> tuple | None:
    if len(features) < 3:
        return None
    left, middle, right = features[-3:]
    if any(item["bootstrap"] for item in (left, middle, right)):
        return None
    if direction == "up":
        found = middle["high"] > max(left["high"], right["high"]) and middle["low"] > max(left["low"], right["low"])
    else:
        found = middle["high"] < min(left["high"], right["high"]) and middle["low"] < min(left["low"], right["low"])
    return (left, middle, right) if found else None


def _evidence(triple, start, direction, seen, known_date):
    left, middle, right = triple
    upward = direction == "up"
    end = middle["high_pivot" if upward else "low_pivot"]
    return {
        "direction": direction, "start_stroke": start, "end_pivot": end,
        "pivot_date": seen[end]["start_date"], "confirmed_date": known_date,
        "feature_sources": [list(item["source_strokes"]) for item in triple],
        "feature_ranges": [[item["low"], item["high"]] for item in triple],
    }


def analyze_segments(strokes: list[dict], *, _allow_recovery: bool = True) -> dict:
    """Deterministic as-observed segment journal; newest pen is never input.

``locked_date`` is when a subsequent opposite pen first locked this pen, not
the endpoint date. Every segment records this later information timestamp.
    """
    locked = [stroke for stroke in strokes if not stroke["provisional"]]
    segments: list[dict] = []
    features: list[dict] = []
    start = None
    direction = None
    pending = None
    gap_candidate = None
    reverse_features: list[dict] = []
    history: list[dict] = []
    seen: list[dict] = []
    boundary_candidate = None

    def confirm(evidence, known_date, *, reverse=None, kind=None):
        nonlocal start, direction, features, pending, gap_candidate, reverse_features, boundary_candidate
        end = evidence["end_pivot"]
        segment = {
            **deepcopy(evidence), "confirmed_date": known_date,
            "kind": kind or ("standard_feature_gap_reverse_confirmed" if reverse else "standard_feature_no_gap_subset"),
            "status": "confirmed_as_observed",
            "start_date": seen[start]["start_date"], "end_date": seen[end]["start_date"],
            "start_price": seen[start]["start_price"], "end_price": seen[end]["start_price"],
            "source_strokes": list(range(start, end)),
            "reason": evidence.get("reason") or ("原特征序列有缺口，反向标准特征序列出现相反分型；不要求补原缺口。" if reverse
                                                else "锁定笔的标准特征序列分型，第一、二元素重叠。"),
        }
        if reverse:
            segment.update(reverse_feature_sources=[list(item["source_strokes"]) for item in reverse],
                           reverse_feature_ranges=[[item["low"], item["high"]] for item in reverse])
            lower, upper = evidence["gap_interval"]
            segment["gap_closed_as_of_confirmation"] = (
                min(item["low"] for item in seen[end:]) <= lower if direction == "up"
                else max(item["high"] for item in seen[end:]) >= upper)
        segments.append(segment)
        history.append({"status": "segment_confirmed", "confirmed_date": known_date,
                        "start_stroke": start, "end_pivot": end, "kind": segment["kind"]})
        start, direction = end, "down" if direction == "up" else "up"
        features, reverse_features = [], []
        pending, gap_candidate, boundary_candidate = None, None, None

    def recover_boundary(known_date):
        """Confirm only a continuous, independently proven reversal.

        Do not infer a segment from three pens, choose a later convenient pivot,
        or ask the shadow to use this rule itself. The old body's first legal
        endpoint remains the boundary until its *whole* directional range is
        broken. Internal extrema are not substituted for physical endpoints.
        """
        nonlocal boundary_candidate
        if start is None or gap_candidate is not None or len(seen) < start + 3:
            return False
        if not _initial_overlap(seen[start:start + 3]):
            return False
        upward = direction == "up"
        original_start = seen[start]["start_price"]
        # Replaying an already-known tail after a previous completion must also
        # rebuild these observations in physical order, never from its future
        # highest/lowest point. Journals use the actual owner information time.
        first_end = boundary_candidate["end_pivot"] + 2 if boundary_candidate else start + 3
        for end in range(first_end, len(seen) + 1, 2):
            endpoint = seen[end - 1]["end_price"]
            if (endpoint <= original_start if upward else endpoint >= original_start):
                continue
            if boundary_candidate:
                limit = boundary_candidate["body_high" if upward else "body_low"]
                if not (endpoint > limit if upward else endpoint < limit):
                    continue
                history.append({"status": "boundary_candidate_invalidated", "confirmed_date": known_date,
                                "start_stroke": start, "end_pivot": boundary_candidate["end_pivot"],
                                "observed_stroke": end - 1, "reason": "original_direction_breaks_body_full_range"})
            body = seen[start:end]
            boundary_candidate = {"start_stroke": start, "end_pivot": end,
                                  "body_low": min(pen["low"] for pen in body),
                                  "body_high": max(pen["high"] for pen in body),
                                  "candidate_confirmed_date": known_date}
            history.append({"status": "boundary_candidate", "confirmed_date": known_date,
                            **deepcopy(boundary_candidate)})
        if boundary_candidate is None:
            return False
        end = boundary_candidate["end_pivot"]
        tail = seen[end:]
        if len(tail) < 6:
            return False
        # A completed opposite endpoint must cross the original start. Waiting
        # for an independent standard-feature proof is stronger than a pen
        # crossing alone, and avoids choosing a boundary on gap filling.
        if not (min(pen["low"] for pen in tail) < original_start if upward
                else max(pen["high"] for pen in tail) > original_start):
            return False
        local = [{**pen, "index": index} for index, pen in enumerate(tail)]
        shadow = analyze_segments(local, _allow_recovery=False)
        if not shadow["segments"] or shadow["segments"][0]["start_stroke"] != 0:
            return False
        opposite = deepcopy(shadow["segments"][0])
        if opposite["direction"] == direction:
            return False
        if not (opposite["end_price"] < original_start if upward else opposite["end_price"] > original_start):
            return False
        for key in ("start_stroke", "end_pivot"):
            opposite[key] += end
        for key in ("source_strokes",):
            opposite[key] = [index + end for index in opposite[key]]
        for key in ("feature_sources", "reverse_feature_sources"):
            if key in opposite:
                opposite[key] = [[index + end for index in group] for group in opposite[key]]
        evidence = {**deepcopy(boundary_candidate), "direction": direction,
                    "pivot_date": seen[end]["start_date"], "confirmed_date": known_date,
                    "feature_sources": [], "feature_ranges": [],
                    "initial_three_sources": list(range(start, start + 3)),
                    "initial_three_ranges": [[pen["low"], pen["high"]] for pen in seen[start:start + 3]],
                    "opposite_segment_proof": deepcopy(opposite),
                    "reason": "第78课反向完整线段破坏原段：保留连续物理边界，反向段按第67课独立确认且穿越原起点；不跨候选边界归并特征。"}
        confirm(evidence, known_date, kind="completed_opposite_segment_break_subset")
        # B and C become known together. The shadow's own earlier timestamp is
        # retained in the proof, but neither journal entry is backdated to it.
        confirm(opposite, known_date, kind=opposite["kind"])
        return True

    for stroke in locked:
        seen.append(stroke)
        if start is None:
            if len(seen) < 3:
                continue
            first_three = seen[-3:]
            if not _initial_overlap(first_three):
                continue
            start = first_three[0]["index"]
            direction = first_three[0]["direction"]
            features = [_feature(first_three[1])]
            if _allow_recovery:
                recover_boundary(stroke["locked_date"])
            continue
        # A gap may finish the original segment only after the reverse segment
        # already has its own decisive fractal. Replay that now-known tail after
        # each boundary reset, so an already-complete next segment is not lost.
        # Its information date is still this observation, never a past endpoint.
        work = deque([stroke])
        known_date = stroke["locked_date"]
        while True:
            if not work:
                if _allow_recovery and recover_boundary(known_date):
                    work.extend(seen[start:])
                    continue
                break
            item = work.popleft()
            upward = direction == "up"
            if item["direction"] != direction:
                _reduce(features, _feature(item))
            if gap_candidate is not None:
                new_extreme = item["high"] > seen[gap_candidate["end_pivot"]]["start_price"] if upward else item["low"] < seen[gap_candidate["end_pivot"]]["start_price"]
                if new_extreme:
                    history.append({"status": "gap_candidate_invalidated", "confirmed_date": known_date,
                                    "start_stroke": start, "end_pivot": gap_candidate["end_pivot"],
                                    "reason": "new_extreme_before_reverse_confirmation",
                                    "observed_stroke": item["index"]})
                    pending, gap_candidate, reverse_features = None, None, []
                    # An extension alone is not a new feature fractal.
                    if item["direction"] == direction:
                        continue
                else:
                    if item["direction"] == direction:
                        _reduce(reverse_features, _feature(item))
                    reverse = _fractal(reverse_features, "down" if upward else "up")
                    if reverse is None:
                        pending["reverse_feature_sources"] = [list(element["source_strokes"]) for element in reverse_features]
                        pending["reverse_feature_ranges"] = [[element["low"], element["high"]] for element in reverse_features]
                        continue
                    confirm(gap_candidate, known_date, reverse=reverse)
                    work.extendleft(reversed(seen[start:item["index"] + 1]))
                    continue
            if item["direction"] == direction:
                continue
            triple = _fractal(features, direction)
            if triple is None:
                continue
            left, middle, right = triple
            evidence = _evidence(triple, start, direction, seen, known_date)
            end = evidence["end_pivot"]
            if end - start < 3 or (end - start) % 2 != 1:
                continue
            end_price, start_price = seen[end]["start_price"], seen[start]["start_price"]
            if (end_price <= start_price if upward else end_price >= start_price):
                # Lesson 78: a segment's top must exceed its bottom. In a
                # truncated warm-up, the first real turn may predate the first
                # evaluable feature fractal; do not invent a wrong-way segment.
                pending = {**evidence, "status": "pending_direction_geometry",
                           "reason": "候选端点价差与线段方向不符；等待合法边界及独立反向完整线段证据，不拼接反向价差线段。"}
                continue
            if not _initial_overlap(seen[start:start + 3]):
                pending = {**evidence, "status": "pending_initial_overlap",
                           "reason": "候选线段前三笔无正宽度交集，边界待定；不强行拼接为已完成线段。"}
                continue
            gap = left["high"] < middle["low"] if upward else left["low"] > middle["high"]
            if gap:
                evidence.update(candidate_confirmed_date=known_date,
                                gap_interval=([left["high"], middle["low"]] if upward
                                              else [middle["high"], left["low"]]))
                gap_candidate = deepcopy(evidence)
                pending = {**deepcopy(evidence), "status": "pending_gap_confirmation",
                           "reason": "等待反向标准特征序列的相反分型；不要求封闭原缺口。"}
                history.append({"status": "gap_candidate", **deepcopy(evidence)})
                reverse_features = []
                reverse = None
                # The left reverse feature may precede the original candidate's
                # information date. Seed only already observed locked strokes.
                for prior in seen[end:item["index"] + 1]:
                    if prior["direction"] == direction:
                        _reduce(reverse_features, _feature(prior))
                        reverse = _fractal(reverse_features, "down" if upward else "up")
                        if reverse is not None:
                            break
                if reverse is None:
                    pending["reverse_feature_sources"] = [list(element["source_strokes"]) for element in reverse_features]
                    pending["reverse_feature_ranges"] = [[element["low"], element["high"]] for element in reverse_features]
                    continue
                confirm(gap_candidate, known_date, reverse=reverse)
            else:
                confirm(evidence, known_date)
            work.extendleft(reversed(seen[start:item["index"] + 1]))
    if pending is None:
        pending = {"status": "forming", "start_stroke": start, "direction": direction, "reason": "等待锁定笔及标准特征序列分型确认；未完成线段不参与交易。"}
    if boundary_candidate is not None:
        pending["boundary_candidate"] = deepcopy(boundary_candidate)
    return {"segments": segments, "pending": pending, "history": history,
            "scope": "standard_feature_sequences_with_gap_confirmation; continuous_completed_opposite_segment_break_subset; conservative_containment_bootstrap; no_recursive_levels"}
