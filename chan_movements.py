"""Completed movement producers with explicit, non-mixing partitions.

Confirmed segments are *precision atoms*, never completed movement types. At
level zero the atoms must first form a centre. Above zero only completed lower
movement types may form a centre. A newly overlapping triple creates a centre,
not a completed parent. ``preserve_trend`` retains forward-break ranges for the
previous conservative disjoint-centre trend partition. ``first_completed_return``
seals a single-centre body on its first complete return outside, in either
direction. Its separate trend context is observational only: the two overlapping
partitions are never spliced into one recursive supply. Neither policy claims
the book's universal unique decomposition.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import deque
from copy import deepcopy
import math

from chan_divergence import macd_evidence

POLICY = "directional_reversal_completion_subset"
FIRST_RETURN_POLICY = "first_completed_return_partition_subset"
COMPLETION_POLICIES = ("preserve_trend", "first_completed_return")
COMPLETION_SCOPES = {"preserve_trend": POLICY, "first_completed_return": FIRST_RETURN_POLICY}


def _area(unit: dict, bars: list[dict], macd: dict, dates: list[str]) -> dict:
    first = bisect_left(dates, unit["start_date"])
    last = bisect_right(dates, unit["end_date"])
    if first >= last:
        return {"positive_area": 0.0, "negative_area": 0.0,
                "basis": "no_observed_bars_in_physical_body"}
    return {"positive_area": macd["positive"][last] - macd["positive"][first],
            "negative_area": macd["negative"][last] - macd["negative"][first],
            "basis": "causal_MACD12_26_9_signed_histogram_area_over_complete_physical_body",
            "first_bar": dates[first], "last_bar": dates[last - 1]}


def _physical_range(unit: dict, bars: list[dict], dates: list[str]) -> None:
    """Keep endpoint evidence and every observed OHLC wick in the body.

The end-labelled boundary bar is included. Later bars, even if already known
at delayed completion, are outside the physical body and never affect its
range. Without original OHLC observations the supplied component range is
explicitly only that precision; it is not advertised as an original-bar range.
    """
    first=bisect_left(dates,unit["start_date"])
    last=bisect_right(dates,unit["end_date"])
    if first>=last:
        unit.setdefault("range_basis","supplied_component_extrema_without_observed_physical_bars")
        return
    unit["low"]=min(float(unit["low"]),min(float(r["low"]) for r in bars[first:last]))
    unit["high"]=max(float(unit["high"]),max(float(r["high"]) for r in bars[first:last]))
    unit["range_basis"]="component_extrema_and_observed_input_OHLC_over_physical_body"
    unit["range_observations"]={"first_bar":dates[first],"last_bar":dates[last-1],"bars":last-first,
                                "future_bars_excluded":True}


def base_segments_as_units(segment_result: dict, strokes: list[dict],
                           bars: list[dict] | None = None, *, precision: str = "5m") -> list[dict]:
    """Convert actually confirmed segments to explicitly labelled atoms.

The source's feature/reverse-feature confirmation supplies the information
time, which may be much later than the physical endpoint. No unconfirmed pen
or pending-gap segment is promoted. Full ranges include all constituent pens.
    """
    stroke_map = {s["index"]: s for s in strokes}
    dates = [b["date"] for b in bars or []]
    macd = macd_evidence(bars or [])
    units = []
    for segment in segment_result.get("segments", []):
        if segment.get("status") != "confirmed_as_observed":
            continue
        component = [stroke_map[i] for i in segment["source_strokes"]]
        if len(component) < 3 or any(s.get("provisional", True) for s in component):
            raise ValueError("A precision atom requires at least three locked constituent pens")
        if any(s["end_date"] > segment["end_date"] for s in component):
            raise ValueError("Segment physical body excludes a declared component endpoint")
        known = max([segment["confirmed_date"]] + [s["locked_date"] for s in component])
        unit = {"id": "precision_segment:" + segment["start_date"] + ":" + segment["end_date"],
                "index": len(units), "level": -1, "kind": "precision_segment",
                "direction": segment["direction"], "start_date": segment["start_date"],
                "end_date": segment["end_date"], "physical_end_date": segment["end_date"],
                "pivot_date": segment["end_date"], "confirmed_date": known,
                "actual_confirmed_date": known,
                "start_price": float(segment["start_price"]), "end_price": float(segment["end_price"]),
                "low": min(float(s["low"]) for s in component),
                "high": max(float(s["high"]) for s in component),
                "completed": True, "status": "confirmed_as_observed",
                "components": ["stroke:" + str(s["index"]) for s in component],
                "source_strokes": list(segment["source_strokes"]),
                "range_basis": "locked_pen_endpoint_extrema_without_original_OHLC",
                "evidence": {"segment_kind": segment["kind"], "precision": precision,
                             "meaning": "locked complete segment as declared computational precision atom, not a completed lower movement type",
                             "source_confirmation": deepcopy(segment)}}
        unit["strength"] = _area(unit, bars or [], macd, dates)
        _physical_range(unit,bars or [],dates)
        units.append(unit)
    return units


def _validate_units(units: list[dict], level: int) -> tuple[list[dict], list[dict]]:
    ready, excluded = [], []
    previous_date, previous_index = "", -1
    incomplete_seen = False
    source_policy = None
    for source in units:
        if not source.get("completed"):
            incomplete_seen = True
            excluded.append({"id": source.get("id"), "reason": "lower_type_not_completed"})
            continue
        if incomplete_seen:
            raise ValueError("An unfinished intermediate lower type cannot be filtered out of a continuous movement")
        unit = deepcopy(source)
        declared_policy = unit.get("completion_policy") or next(
            (name for name, scope in COMPLETION_SCOPES.items() if unit.get("scope") == scope), None)
        if declared_policy is not None:
            if declared_policy not in COMPLETION_POLICIES or (source_policy is not None and declared_policy != source_policy):
                raise ValueError("Completed components from different partition policies cannot be mixed into one supply")
            source_policy = declared_policy
        if unit.get("status") not in ("confirmed_as_observed", "completed_as_observed"):
            raise ValueError("A candidate or pending component is not an observed completed type")
        if unit.get("level") != level - 1:
            raise ValueError("Every component must belong to the immediately lower computational level")
        if level == 0:
            if unit.get("kind") != "precision_segment":
                raise ValueError("Level zero consumes labelled segment precision atoms")
        elif unit.get("kind") not in ("trend", "consolidation") or not unit.get("centers"):
            raise ValueError("Higher levels require produced completed movement types containing centres")
        for key in ("start_price", "end_price", "low", "high"):
            if not math.isfinite(float(unit[key])) or float(unit[key]) <= 0:
                raise ValueError("Movement prices must be finite and positive")
        if not unit["low"] <= min(unit["start_price"], unit["end_price"]) <= max(unit["start_price"], unit["end_price"]) <= unit["high"]:
            raise ValueError("Component full range excludes an endpoint")
        if unit["start_date"] > unit["end_date"] or unit["end_date"] > unit["confirmed_date"]:
            raise ValueError("Physical movement dates cannot exceed the actual confirmation time")
        if any(d > unit["confirmed_date"] for d in unit.get("component_confirmations", [])):
            raise ValueError("A parent cannot be confirmed before its component completion")
        if level > 0 and any(c.get("end_date", "") > unit["end_date"] or
                             c.get("start_date", unit["start_date"]) < unit["start_date"] or
                             c.get("confirmed_date", "") > unit["confirmed_date"]
                             for c in unit.get("centers", [])):
            raise ValueError("A completed lower type must contain its owned centre's physical and information dates")
        if unit["confirmed_date"] < previous_date or unit["index"] <= previous_index:
            raise ValueError("Completed units must preserve observation and physical sequence order")
        if ready and (unit["index"] != previous_index + 1 or unit["start_date"] != ready[-1]["end_date"]
                      or unit["start_price"] != ready[-1]["end_price"]):
            raise ValueError("Completed lower components cannot cross an index, time, or endpoint-price discontinuity")
        if unit["direction"] not in ("up", "down"):
            raise ValueError("Completed units require a direction")
        previous_date, previous_index = unit["confirmed_date"], unit["index"]
        ready.append(unit)
    return ready, excluded


def _overlap(parts: list[dict]) -> tuple[float, float] | None:
    if len(parts) != 3 or any(b["index"] != a["index"] + 1 for a, b in zip(parts, parts[1:])):
        return None
    if any(a["end_date"] != b["start_date"] or a["end_price"] != b["start_price"] for a, b in zip(parts, parts[1:])):
        return None
    lower, upper = max(p["low"] for p in parts), min(p["high"] for p in parts)
    return (lower, upper) if lower < upper else None


def _relation(previous: dict, current: dict) -> str:
    if current["range_low"] > previous["range_high"]:
        return "up"
    if current["range_high"] < previous["range_low"]:
        return "down"
    if current["ZD"] > previous["ZG"] or current["ZG"] < previous["ZD"]:
        return "expansion"
    return "overlapping_core"


def _analyze_partition(lower_units: list[dict], *, level: int = 0,
                       bars: list[dict] | None = None, base_precision: str = "5m",
                       completion_policy: str = "preserve_trend") -> dict:
    """Produce immutable completed types and explicit unfinished state.

``confirmed_date`` is the time the completion proof was known, including
external reversal/retest components, never the body's earlier end. The
physical body stops at a constituent boundary; extremes remain separate.
    """
    if isinstance(level, bool) or not isinstance(level, int) or level < 0:
        raise ValueError("Computational movement level must be a nonnegative integer")
    scope = COMPLETION_SCOPES[completion_policy]
    units, excluded = _validate_units(lower_units, level)
    bars = bars or []
    dates = [b["date"] for b in bars]
    macd = macd_evidence(bars)
    for unit in units:
        if bars:
            unit["strength"] = _area(unit, bars, macd, dates)
            _physical_range(unit,bars,dates)
    completed, centers = [], []
    center_history, movement_history, retest_history = [], [], []
    divergence_history, expansion_history, candidate_history = [], [], []
    active_ids: list[int] = []
    start = None
    active = None
    departure = None
    buffered: list[int] = []
    direction = None
    floor = ""
    available = []
    pending_partition = None
    seen_partition_candidates = set()
    # A new body retains its connecting A, but after a completed break its
    # centre seed starts with an opposite-direction constituent. This is an
    # explicit partition convention, not a universal unique-decomposition claim.
    restart_direction = None

    def journal(target, event, known, **values):
        target.append({"event": event, "confirmed_date": known, "level": level, **deepcopy(values)})

    def current_centers():
        return [centers[i] for i in active_ids]

    def closure(last, known, evidence, *, selected=None):
        nonlocal start, active, departure, buffered, active_ids, direction, pending_partition, restart_direction
        owned = current_centers() if selected is None else selected
        if start is None or last < start or not owned or any(c["last_component_index"] > last or any(i > units[last]["index"] for i in c["extension_indices"]) for c in owned):
            return False
        body = units[start:last + 1]
        if len(body) < 3:
            return False
        relations = [_relation(a, b) for a, b in zip(owned, owned[1:])]
        if len(owned) > 1 and (not relations or any(r != relations[0] or r not in ("up", "down") for r in relations)):
            return False
        physical = body[-1]
        kind = "trend" if len(owned) > 1 else "consolidation"
        move_direction = relations[0] if relations else ("up" if physical["end_price"] > body[0]["start_price"] else "down" if physical["end_price"] < body[0]["start_price"] else physical["direction"])
        actual = max([known] + [u["confirmed_date"] for u in body] + [c["confirmed_date"] for c in owned])
        identity_prefix = f"movement:{completion_policy}:L{level}:" if completion_policy == "first_completed_return" else f"movement:L{level}:"
        movement = {"id": identity_prefix + body[0]["id"] + ":" + physical["id"],
                    "index": len(completed), "level": level, "kind": kind,
                    "direction": move_direction, "completed": True, "status": "completed_as_observed",
                    "start_date": body[0]["start_date"], "end_date": physical["end_date"],
                    "physical_end_date": physical["end_date"], "pivot_date": physical["end_date"],
                    "confirmed_date": actual, "actual_confirmed_date": actual,
                    "start_price": body[0]["start_price"], "end_price": physical["end_price"],
                    "low": min(u["low"] for u in body), "high": max(u["high"] for u in body),
                    "components": [u["id"] for u in body],
                    "component_indices": [u["index"] for u in body],
                    "component_confirmations": [u["confirmed_date"] for u in body],
                    "centers": deepcopy(owned), "center_count": len(owned),
                    "completion_evidence": deepcopy(evidence), "scope": scope,
                    "base_precision": base_precision,
                    "range_basis": "union_of_completed_lower_component_physical_ranges",
                    "theory_level_claim": "computational recursive level; no fixed minute equivalence"}
        movement["strength"] = _area(movement, bars, macd, dates) if bars else {
            key: sum(float(u.get("strength", {}).get(key, 0)) for u in body)
            for key in ("positive_area", "negative_area")}
        movement["completion_evidence"]["known_date"] = actual
        if completion_policy == "first_completed_return":
            movement["completion_policy"] = completion_policy
        completed.append(movement)
        journal(movement_history, "movement_completed", actual, movement=movement)
        start, active, departure, buffered, active_ids, direction = None, None, None, [], [], None
        pending_partition = None
        restart_direction = None
        return True

    def make_center(parts, known):
        nonlocal start, active, direction, departure, buffered, pending_partition, restart_direction
        band = _overlap(parts)
        if band is None:
            return None
        first_pos = available[-3]
        identity_prefix = f"recursive_center:{completion_policy}:L{level}:" if completion_policy == "first_completed_return" else f"recursive_center:L{level}:"
        c = {"id": identity_prefix + parts[0]["id"] + ":" + parts[-1]["id"],
             "level": level, "kind": "completed_lower_type_center" if level else "declared_precision_segment_center",
             "ZD": band[0], "ZG": band[1], "low": band[0], "high": band[1],
             "range_low": min(p["low"] for p in parts), "range_high": max(p["high"] for p in parts),
             "start_date": parts[0]["start_date"], "end_date": parts[-1]["end_date"],
             "confirmed_date": max([known] + [p["confirmed_date"] for p in parts]),
             "component_ids": [p["id"] for p in parts], "component_indices": [p["index"] for p in parts],
             "component_confirmations": [p["confirmed_date"] for p in parts],
             "first_component_index": first_pos, "last_component_index": available[-1],
             "extension_ids": [], "extension_indices": [], "state": "active",
             "scope": scope, "base_precision": base_precision}
        if start is None:
            start = first_pos
            direction = parts[0]["direction"]
        prior = centers[active] if active is not None else None
        if prior is not None:
            relation = _relation(prior, c)
            c["relation_to_previous"] = relation
            if relation == "overlapping_core":
                return None
            # A seed can be newer than the prior *seed* yet still reuse a
            # confirmed extension member. Such a triple is an expansion
            # candidate, not an independently owned same-level centre. The
            # physical old body cannot be sealed just before that member.
            owned_indices = {i for old in current_centers()
                             for i in old["component_indices"] + old["extension_indices"]}
            conflicts = sorted(owned_indices.intersection(c["component_indices"]))

            def keep_pending(reason):
                nonlocal pending_partition
                pending_partition = {"status": "pending_center_expansion_partition",
                                     "reason": reason, "previous_center_id": prior["id"],
                                     "candidate_center": deepcopy(c),
                                     "shared_component_indices": conflicts,
                                     "observed_date": known,
                                     "independent_center_confirmed": False,
                                     "unfinished_is_not_upper_input": True}
                key = (prior["id"], c["id"], reason)
                if key not in seen_partition_candidates:
                    seen_partition_candidates.add(key)
                    journal(expansion_history, "center_partition_pending", known,
                            from_level=level, candidate_parent_level=level + 1,
                            previous_center=prior, next_center=c,
                            shared_component_indices=conflicts,
                            independent_center_confirmed=False, reason=reason)
                return None

            if c["component_indices"][0] <= max(owned_indices, default=-1):
                return keep_pending("candidate_reuses_confirmed_center_extension_or_seed; preserve ownership, no independent centre or automatic level upgrade")
            if relation == "expansion" or (direction and relation != direction):
                boundary = first_pos - 1
                proof = {"rule": "independent_full_range_expansion_partition" if relation == "expansion" else "independent_counter_direction_center_partition",
                         "previous_center_id": prior["id"], "next_center": deepcopy(c),
                         "completion_proof_components": [p["id"] for p in parts],
                         "proof_confirmations": [p["confirmed_date"] for p in parts],
                         "not_a_direct_upper_center": True}
                if relation == "expansion":
                    journal(expansion_history, "expansion_candidate", known,
                            from_level=level, candidate_parent_level=level + 1,
                            previous_center=prior, next_center=c,
                            reason="fixed cores disjoint, whole fluctuation ranges overlap; upper formation still requires three completed lower types")
                if closure(boundary, known, proof):
                    start, direction = first_pos, parts[0]["direction"]
                    # The next complete centre is already observed; it is
                    # born now, not at the old physical endpoint.
                else:
                    # A failed proof must not poison the active movement with
                    # mixed/overlapping centres that can never pass closure.
                    # Keep every accepted centre and its immutable extensions.
                    return keep_pending("independent_partition_proof_not_sufficient; active centre/departure/ownership preserved")
            elif relation in ("up", "down"):
                direction = relation
            pending_partition = None
        centers.append(c)
        active = len(centers) - 1
        active_ids.append(active)
        restart_direction = None
        departure, buffered = None, []
        journal(center_history, "center_created", c["confirmed_date"], center=c)
        last = parts[-1]
        if last["end_price"] > c["ZG"] and last["direction"] == "up":
            departure = {"position": available[-1], "direction": "up", "unit": last, "seed_constituent": True}
        elif last["end_price"] < c["ZD"] and last["direction"] == "down":
            departure = {"position": available[-1], "direction": "down", "unit": last, "seed_constituent": True}
        if departure:
            journal(candidate_history, "awaiting_first_completed_lower_return", known,
                    center_id=c["id"], departure=departure["unit"], seed_constituent=True)
        return c

    def divergence(unit, pos, known):
        if active is None:
            return None
        center = centers[active]
        first = center["first_component_index"]
        # A has to precede B; C cannot also be a constituent of B.
        if first == 0 or pos <= center["last_component_index"]:
            return None
        a = units[first - 1]
        if a["direction"] != unit["direction"] or a["level"] != unit["level"]:
            return None
        down = unit["direction"] == "down"
        valid = (a["high"] > center["ZG"] and a["end_price"] <= center["ZG"] and
                 unit["high"] >= center["ZD"] and unit["low"] < min(center["range_low"], a["low"])) if down else (
                 a["low"] < center["ZD"] and a["end_price"] >= center["ZD"] and
                 unit["low"] <= center["ZG"] and unit["high"] > max(center["range_high"], a["high"]))
        key = "negative_area" if down else "positive_area"
        prior_area = float(a.get("strength", {}).get(key, 0))
        current_area = float(unit.get("strength", {}).get(key, 0))
        if not valid or not 0 < current_area < prior_area:
            return None
        previous = centers[active - 1] if active > 0 else None
        trend = (previous is not None and max(previous["component_indices"] + previous["extension_indices"]) < a["index"]
                 and _relation(previous, center) == unit["direction"])
        evidence = {"classification": "trend" if trend else "range", "direction": unit["direction"],
                    "level": level, "lower_comparison_level": level - 1,
                    "A": deepcopy(a), "C": deepcopy(unit), "B": deepcopy(center),
                    "previous_center": deepcopy(previous) if trend else None,
                    "entry_area": prior_area, "exit_area": current_area,
                    "area_ratio": current_area / prior_area,
                    "completed_comparable_types": level > 0,
                    "bootstrap_atom_comparison_only": level == 0,
                    "new_extreme": True, "zero_axis_gate": False,
                     "confirmed_date": known, "scope": scope}
        journal(divergence_history, "completed_leg_divergence", known, evidence=evidence)
        return evidence

    for current_pos, current in enumerate(units):
        known = max(floor, current["confirmed_date"])
        work = deque([current_pos])
        while work:
            pos = work.popleft()
            unit = units[pos]
            if available and pos <= available[-1]:
                # Replay is requested only after sealing a past body.
                available = [p for p in available if p < pos]
            available.append(pos)
            if active is None:
                if start is None:
                    # Keep the physical left tail even when its first triple
                    # does not overlap yet. A later completed body cannot
                    # silently skip this tail and leave gaps between types.
                    start, direction = pos, unit["direction"]
                if len(available) >= 3:
                    parts = [units[p] for p in available[-3:]]
                    if restart_direction is None or parts[0]["direction"] != restart_direction:
                        make_center(parts, known)
                continue
            center = centers[active]
            if pos <= center["last_component_index"]:
                continue
            # A complete outgoing C, not merely a new extreme or MACD bar,
            # can provide an observed completion proof.
            div = divergence(unit, pos, known)
            if div is not None:
                if closure(pos, known, {"rule": "completed_comparable_C_divergence", "divergence": div,
                                        "proof_confirmations": [unit["confirmed_date"]]}):
                    available = []
                    floor = known
                    continue
            if center["state"] == "active":
                if departure is not None and pos > departure["position"]:
                    buffered.append(pos)
                    if unit["direction"] != departure["direction"]:
                        upward = departure["direction"] == "up"
                        outside = unit["low"] >= center["ZG"] if upward else unit["high"] <= center["ZD"]
                        event = {"center_id": center["id"], "center": deepcopy(center),
                                 "departure": deepcopy(departure["unit"]), "return_type": deepcopy(unit),
                                 "kind": "third_buy" if upward else "third_sell", "successful": outside,
                                 "first_return_consumed": True, "completed_lower_return": True,
                                 "seed_constituent_departure": departure["seed_constituent"],
                                 "confirmed_date": known}
                        journal(retest_history, "first_completed_lower_return", known, **event)
                        if outside:
                            center["state"] = "broken_up" if upward else "broken_down"
                            center["break_confirmed_date"] = known
                            journal(center_history, "center_broken", known, center=center)
                            early_consolidation = completion_policy == "first_completed_return" and len(active_ids) == 1
                            if departure["direction"] != direction or early_consolidation:
                                # A seed departure still belongs to the three
                                # centre constituents. Excluding it would seal
                                # a two-component body without its own centre.
                                seed_departure = departure["seed_constituent"]
                                end = departure["position"] if early_consolidation and seed_departure else departure["position"] - 1
                                break_direction = departure["direction"]
                                proof = {"rule": "first_completed_return_outside_single_center" if early_consolidation else "opposite_departure_and_first_completed_return_outside",
                                         "departure": deepcopy(departure["unit"]), "return_type": deepcopy(unit),
                                         "proof_confirmations": [departure["unit"]["confirmed_date"], unit["confirmed_date"]]}
                                if early_consolidation:
                                    proof.update(seed_constituent_departure=seed_departure,
                                                 departure_in_physical_body=seed_departure,
                                                 partition_policy=completion_policy,
                                                 future_trend_context_is_not_recursive_input=True)
                                if closure(end, known, proof):
                                    available = []
                                    floor = known
                                    if early_consolidation:
                                        restart_direction = break_direction
                                    work.extend(range(end + 1, pos + 1))
                                    continue
                            # Forward break is a conservative pending policy,
                            # not a book rule that consolidation cannot finish.
                        else:
                            reverse_departure = ((unit["direction"] == "down" and unit["end_price"] < center["ZD"]) or
                                                 (unit["direction"] == "up" and unit["end_price"] > center["ZG"]))
                            for p in buffered:
                                # The failed return can already be a new
                                # departure through the opposite edge. It is
                                # not simultaneously an old-centre excursion.
                                if reverse_departure and p == pos:
                                    continue
                                x = units[p]
                                center["range_low"] = min(center["range_low"], x["low"])
                                center["range_high"] = max(center["range_high"], x["high"])
                                center["extension_ids"].append(x["id"])
                                center["extension_indices"].append(x["index"])
                                # The excluded reverse departure belongs to
                                # the external proof, never the old centre's
                                # physical body or its end timestamp.
                                center["end_date"] = x["end_date"]
                            journal(center_history, "center_extended", known, center=center)
                            if reverse_departure:
                                departure = {"position": pos, "direction": unit["direction"], "unit": unit, "seed_constituent": False}
                                buffered = [pos]
                                journal(candidate_history, "awaiting_first_completed_lower_return", known,
                                        center_id=center["id"], departure=unit, seed_constituent=False)
                            else:
                                departure, buffered = None, []
                        if outside:
                            departure, buffered = None, []
                elif unit["direction"] == "up" and unit["end_price"] > center["ZG"]:
                    departure = {"position": pos, "direction": "up", "unit": unit, "seed_constituent": False}
                    buffered = [pos]
                    journal(candidate_history, "awaiting_first_completed_lower_return", known,
                            center_id=center["id"], departure=unit, seed_constituent=False)
                elif unit["direction"] == "down" and unit["end_price"] < center["ZD"]:
                    departure = {"position": pos, "direction": "down", "unit": unit, "seed_constituent": False}
                    buffered = [pos]
                    journal(candidate_history, "awaiting_first_completed_lower_return", known,
                            center_id=center["id"], departure=unit, seed_constituent=False)
                else:
                    center["range_low"] = min(center["range_low"], unit["low"])
                    center["range_high"] = max(center["range_high"], unit["high"])
                    center["end_date"] = unit["end_date"]
                    center["extension_ids"].append(unit["id"])
                    center["extension_indices"].append(unit["index"])
                    journal(center_history, "center_extended", known, center=center)
            if len(active_ids) > 1 and _relation(centers[active_ids[-2]], center) == "expansion":
                previous = centers[active_ids[-2]]
                journal(expansion_history, "extension_expansion_candidate", known,
                        from_level=level, candidate_parent_level=level + 1,
                        previous_center=previous, next_center=center,
                        reason="a completed extension now overlaps the preceding centre's whole waves; never auto-promote unfinished types")
                retained_id, retained_departure, retained_buffer = active, departure, list(buffered)
                old_centers = current_centers()[:-1]
                boundary = center["first_component_index"] - 1
                if closure(boundary, known, {"rule": "extension_full_range_expansion_partition",
                                            "next_center": deepcopy(center), "observed_extension": deepcopy(unit),
                                            "proof_confirmations": [center["confirmed_date"], unit["confirmed_date"]],
                                            "not_a_direct_upper_center": True}, selected=old_centers):
                    start, direction, active, active_ids = center["first_component_index"], units[center["first_component_index"]]["direction"], retained_id, [retained_id]
                    departure, buffered, floor = retained_departure, retained_buffer, known
            if len(available) >= 3:
                parts = [units[p] for p in available[-3:]]
                # Independent new centres may not share seed components with
                # the previous one; trend entry A is not also counted as B.
                if available[-3] > center["last_component_index"] and parts[0]["direction"] != direction:
                    band = _overlap(parts)
                    if band is not None and (band[0] > center["ZG"] or band[1] < center["ZD"]):
                        make_center(parts, known)
    owned = current_centers()
    pending = {"status": "forming_completed_movement" if owned else "waiting_for_three_completed_lower_units",
               "level": level, "scope": scope, "base_precision": base_precision,
               "center_ids": [c["id"] for c in owned],
               "component_ids": [u["id"] for u in units[start:]] if start is not None else [],
               "direction": direction, "departure": deepcopy(departure),
               "reason": ("first complete outside return seals a single-centre body; incomplete returns and unresolved ownership remain pending"
                          if completion_policy == "first_completed_return" else
                          "forward third-point breaks remain pending by this conservative same-level partition; three overlaps alone never complete a parent"),
               "unfinished_is_not_upper_input": True}
    if pending_partition is not None:
        pending["status"] = "pending_center_expansion_partition"
        pending["expansion_partition"] = deepcopy(pending_partition)
    return {"level": level, "scope": scope, "base_precision": base_precision,
            "completion_policy": completion_policy,
            "completed": completed, "pending": pending, "centers": deepcopy(centers),
            "center_history": center_history, "movement_history": movement_history,
            "retest_history": retest_history, "candidate_history": candidate_history,
            "divergence_history": divergence_history, "expansion_history": expansion_history,
            "excluded_lower_units": excluded,
            "limitations": ["conservative same-level completion subset, not universal unique decomposition",
                            "level zero uses declared locked segment precision atoms, not unseen smaller-period history",
                             ("earliest single-centre partition may split an observed multi-centre trend into separate consolidations; trend context is not parent supply"
                              if completion_policy == "first_completed_return" else
                              "a forward break can finish a consolidation in the book; this policy delays it to retain observed trend continuation"),
                            "expansion candidates are never automatically manufactured into upper centres"]}


def analyze_completed_movements(lower_units: list[dict], *, level: int = 0,
                                bars: list[dict] | None = None, base_precision: str = "5m",
                                completion_policy: str = "preserve_trend") -> dict:
    """Return one continuous completed supply under a named partition.

    The public producer keeps its historical default for reproducible research.
    The first-return partition exposes the old partition as diagnostic trend
    context, not another completed supply. Consumers must use only this result's
    top-level ``completed`` list when producing the immediately higher level.
    """
    if completion_policy not in COMPLETION_POLICIES:
        raise ValueError("Unknown movement completion policy")
    result = _analyze_partition(lower_units, level=level, bars=bars,
                                base_precision=base_precision, completion_policy=completion_policy)
    if completion_policy == "first_completed_return":
        observed = _analyze_partition(lower_units, level=level, bars=bars,
                                      base_precision=base_precision, completion_policy="preserve_trend")
        result["trend_context"] = {
            "scope": "observation_only_not_recursive_input", "completion_policy": "preserve_trend",
            "higher_input_allowed": False, "signal_source": False,
            **{key: observed[key] for key in ("centers", "pending", "center_history", "movement_history",
                                             "retest_history", "candidate_history", "divergence_history", "expansion_history")}}
    return result
