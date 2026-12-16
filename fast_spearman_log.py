from __future__ import annotations

import csv
import math
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Literal, Sequence

import numpy as np
import pandas as pd

# Import your fast_spearman_corr from the module where you saved it:
# from fast_spearman import fast_spearman_corr


PAIR_CSV_COLUMNS = [
    "segment",
    "feature_a",
    "feature_b",
    "spearman_corr",
    "abs_corr",
    "kept_feature",
    "discarded_feature",
    "status",
    "rule_reason",
]

DEGENERATE_CSV_COLUMNS = [
    "segment",
    "feature",
    "reason",
    "n_valid",
    "n_rows",
]


# ---------------------------------------------------------------------------
# 1. Streaming CSV Writer (shared by pairwise audit & degenerate reports)
# ---------------------------------------------------------------------------
class StreamingCSVWriter:
    """Writes header once and flushes records segment-by-segment."""

    def __init__(self, path: str | Path, fieldnames: Sequence[str]) -> None:
        self.path = Path(path)
        self.fieldnames = list(fieldnames)
        self._file = None
        self._writer: csv.DictWriter | None = None

    def __enter__(self) -> StreamingCSVWriter:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._file = self.path.open("w", newline="", encoding="utf-8")
        self._writer = csv.DictWriter(self._file, fieldnames=self.fieldnames)
        self._writer.writeheader()
        self._file.flush()
        return self

    def write_records(self, records: Iterable[dict[str, Any]]) -> None:
        if self._writer is None or self._file is None:
            raise RuntimeError("StreamingCSVWriter must be used inside a 'with' block.")
        self._writer.writerows(records)
        self._file.flush()

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None
            self._writer = None


# ---------------------------------------------------------------------------
# 2. Fast Pair Extraction & Degenerate Feature Detection
# ---------------------------------------------------------------------------
def extract_correlated_pairs(
    corr: pd.DataFrame,
    threshold: float,
) -> list[tuple[Any, Any, float]]:
    """
    Extract unique upper-triangle pairs with |spearman_corr| >= threshold
    in ~40 ms on 7K x 7K without allocating corr.stack()/unstack().
    Sorted deterministically by |corr| descending, then canonical feature names.
    """
    cols = corr.columns.to_numpy()
    vals = corr.to_numpy(copy=False)
    n = len(cols)
    pairs: list[tuple[Any, Any, float]] = []

    for i in range(n - 1):
        row_slice = vals[i, i + 1 :]
        hits = np.flatnonzero(np.abs(row_slice) >= threshold)
        if hits.size == 0:
            continue
        col_i = cols[i]
        for offset in hits:
            j = i + 1 + int(offset)
            col_a, col_b = col_i, cols[j]
            if str(col_a) > str(col_b):
                col_a, col_b = col_b, col_a
            pairs.append((col_a, col_b, float(vals[i, j])))

    pairs.sort(key=lambda t: (-abs(t[2]), str(t[0]), str(t[1])))
    return pairs


def detect_degenerate_features(
    seg_df: pd.DataFrame,
    corr: pd.DataFrame,
    segment: Any,
    min_periods: int = 2,
) -> list[dict[str, Any]]:
    """
    Identify constant, all-missing, or insufficient-valid features in a segment
    by inspecting the NaN diagonal of `corr` (only touches flagged columns).
    """
    vals = corr.to_numpy(copy=False)
    if vals.size == 0:
        return []

    deg_cols = corr.columns[np.isnan(np.diag(vals))]
    effective_min = max(2, int(min_periods))
    n_rows = len(seg_df)
    records: list[dict[str, Any]] = []

    for col in deg_cols:
        s = seg_df[col]
        if isinstance(s.dtype, pd.CategoricalDtype):
            codes = s.cat.codes.to_numpy(copy=False)
            n_valid = int((codes != -1).sum())
        else:
            n_valid = int(s.notna().sum())

        if n_valid == 0:
            reason = "all_missing"
        elif n_valid < effective_min:
            reason = "insufficient_valid"
        else:
            reason = "constant"

        records.append(
            {
                "segment": segment,
                "feature": col,
                "reason": reason,
                "n_valid": n_valid,
                "n_rows": n_rows,
            }
        )

    return records


# ---------------------------------------------------------------------------
# 3. Lazy Segment Context & Pluggable Selection Rules
# ---------------------------------------------------------------------------
@dataclass
class SegmentContext:
    segment: Any
    seg_df: pd.DataFrame
    pairs: list[tuple[Any, Any, float]]
    threshold: float
    semantic_priority: dict[Any, float] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)

    static_degrees: dict[Any, int] = field(init=False)
    active_degrees: dict[Any, int] = field(init=False)
    _use_active_degree: bool = field(default=False, init=False)
    _var_cache: dict[Any, float] = field(default_factory=dict, init=False)
    _missing_cache: dict[Any, float] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        deg: dict[Any, int] = defaultdict(int)
        for a, b, _ in self.pairs:
            deg[a] += 1
            deg[b] += 1
        self.static_degrees = dict(deg)
        self.active_degrees = dict(deg)

    def get_degree(self, feat: Any) -> int:
        if self._use_active_degree:
            return self.active_degrees.get(feat, 0)
        return self.static_degrees.get(feat, 0)

    def get_variance(self, feat: Any) -> float:
        if feat not in self._var_cache:
            s = self.seg_df[feat]
            if isinstance(s.dtype, pd.CategoricalDtype):
                codes = s.cat.codes.to_numpy(copy=False)
                valid = codes[codes != -1].astype(np.float64)
                val = float(np.var(valid, ddof=1)) if valid.size > 1 else np.nan
            else:
                val = float(s.var(skipna=True))
            self._var_cache[feat] = val
        return self._var_cache[feat]

    def get_missing_rate(self, feat: Any) -> float:
        if feat not in self._missing_cache:
            self._missing_cache[feat] = float(self.seg_df[feat].isna().mean())
        return self._missing_cache[feat]


# Rule signature: returns (kept, discarded, reason) or None on a tie
PairRule = Callable[[Any, Any, float, SegmentContext], tuple[Any, Any, str] | None]


def rule_semantic_priority(default_priority: float = 0.0) -> PairRule:
    """Keep the feature with higher `ctx.semantic_priority` score."""
    def _rule(a: Any, b: Any, r: float, ctx: SegmentContext):
        pa = ctx.semantic_priority.get(a, default_priority)
        pb = ctx.semantic_priority.get(b, default_priority)
        if pa == pb:
            return None
        if pa > pb:
            return a, b, f"semantic_priority ({pa} > {pb})"
        return b, a, f"semantic_priority ({pb} > {pa})"
    return _rule


def rule_fewer_high_corr_pairs() -> PairRule:
    """Keep the feature participating in fewer high-correlation pairs."""
    def _rule(a: Any, b: Any, r: float, ctx: SegmentContext):
        da = ctx.get_degree(a)
        db = ctx.get_degree(b)
        if da == db:
            return None
        label = "lower_active_degree" if ctx._use_active_degree else "lower_static_degree"
        if da < db:
            return a, b, f"{label} ({da} < {db})"
        return b, a, f"{label} ({db} < {da})"
    return _rule


def rule_higher_variance() -> PairRule:
    """Keep the feature with higher variance in the current segment."""
    def _rule(a: Any, b: Any, r: float, ctx: SegmentContext):
        va = ctx.get_variance(a)
        vb = ctx.get_variance(b)
        a_nan, b_nan = math.isnan(va), math.isnan(vb)
        if a_nan and b_nan:
            return None
        if b_nan:
            return a, b, f"higher_variance ({va:.4g} vs nan)"
        if a_nan:
            return b, a, f"higher_variance ({vb:.4g} vs nan)"
        if va == vb:
            return None
        if va > vb:
            return a, b, f"higher_variance ({va:.4g} > {vb:.4g})"
        return b, a, f"higher_variance ({vb:.4g} > {va:.4g})"
    return _rule


def rule_lower_missing_rate() -> PairRule:
    """Keep the feature with a lower missing-value fraction in the current segment."""
    def _rule(a: Any, b: Any, r: float, ctx: SegmentContext):
        ma = ctx.get_missing_rate(a)
        mb = ctx.get_missing_rate(b)
        if ma == mb:
            return None
        if ma < mb:
            return a, b, f"lower_missing_rate ({ma:.2%} < {mb:.2%})"
        return b, a, f"lower_missing_rate ({mb:.2%} < {ma:.2%})"
    return _rule


def chain_rules(*rules: PairRule) -> Callable[[Any, Any, float, SegmentContext], tuple[Any, Any, str]]:
    """
    Combine rules in priority order; falls back to alphabetical ordering
    so ties always resolve deterministically.
    """
    def _combined(a: Any, b: Any, r: float, ctx: SegmentContext) -> tuple[Any, Any, str]:
        for rule in rules:
            decision = rule(a, b, r, ctx)
            if decision is not None:
                return decision
        if str(a) <= str(b):
            return a, b, "alphabetical_tiebreak"
        return b, a, "alphabetical_tiebreak"
    return _combined


# ---------------------------------------------------------------------------
# 4. Pair Resolver (Static / Dynamic Degree  x  Conflict-Aware / Independent)
# ---------------------------------------------------------------------------
def _make_pair_record(
    segment: Any,
    a: Any,
    b: Any,
    r: float,
    kept: Any,
    discarded: Any,
    status: str,
    reason: str,
) -> dict[str, Any]:
    fa, fb = (a, b) if str(a) <= str(b) else (b, a)
    return {
        "segment": segment,
        "feature_a": fa,
        "feature_b": fb,
        "spearman_corr": r,
        "abs_corr": abs(r),
        "kept_feature": kept,
        "discarded_feature": discarded,
        "status": status,
        "rule_reason": reason,
    }


def resolve_correlated_pairs(
    pairs: list[tuple[Any, Any, float]],
    rule: Callable[[Any, Any, float, SegmentContext], tuple[Any, Any, str]],
    ctx: SegmentContext,
    *,
    conflict_aware: bool = True,
    degree_mode: Literal["static", "dynamic"] = "static",
) -> tuple[list[Any], list[dict[str, Any]]]:
    """
    Resolve correlated pairs into:
      - to_remove: ordered unique list of features to discard in this segment
      - records:   list of pairwise audit dicts matching PAIR_CSV_COLUMNS

    Parameters
    ----------
    conflict_aware : bool, default True
        - True:  Once a feature is discarded, remaining pairs involving it are
                 already resolved and will NOT cause the surviving partner to be
                 cascade-pruned (logged with status="already_discarded").
        - False: Every pair is evaluated independently using `rule` (only valid
                 with degree_mode="static").
    degree_mode : {"static", "dynamic"}, default "static"
        - "static":  Pairs are processed in descending |corr| order;
                     `rule_fewer_high_corr_pairs()` reads initial degrees.
        - "dynamic": Iterative hub-first pruning. Repeatedly drops the node with
                     highest remaining active degree (breaking ties via `rule`),
                     updating neighbors' degrees after each drop. Requires
                     `conflict_aware=True`.
    """
    if degree_mode not in ("static", "dynamic"):
        raise ValueError(f"degree_mode must be 'static' or 'dynamic', got {degree_mode!r}")
    if degree_mode == "dynamic" and not conflict_aware:
        raise ValueError(
            "degree_mode='dynamic' requires conflict_aware=True because removing "
            "a hub dynamically updates and resolves its incident edges."
        )

    if not pairs:
        return [], []

    discarded_set: set[Any] = set()
    discarded_order: list[Any] = []
    records: list[dict[str, Any]] = []

    if degree_mode == "static":
        ctx._use_active_degree = False
        for a, b, r in pairs:
            if conflict_aware:
                a_out = a in discarded_set
                b_out = b in discarded_set
                if a_out and b_out:
                    records.append(
                        _make_pair_record(
                            ctx.segment, a, b, r,
                            kept="", discarded="",
                            status="both_already_discarded",
                            reason="both_already_discarded_in_earlier_pairs",
                        )
                    )
                    continue
                if a_out or b_out:
                    already = a if a_out else b
                    survivor = b if a_out else a
                    records.append(
                        _make_pair_record(
                            ctx.segment, a, b, r,
                            kept=survivor, discarded=already,
                            status="already_discarded",
                            reason="already_discarded_in_earlier_pair",
                        )
                    )
                    continue

            kept, disc, reason = rule(a, b, r, ctx)
            if disc not in discarded_set:
                discarded_set.add(disc)
                discarded_order.append(disc)
            records.append(
                _make_pair_record(
                    ctx.segment, a, b, r,
                    kept=kept, discarded=disc,
                    status="discarded",
                    reason=reason,
                )
            )
        return discarded_order, records

    # --- degree_mode == "dynamic" (iterative hub-first pruning) ---
    ctx._use_active_degree = True
    adj: dict[Any, dict[Any, float]] = defaultdict(dict)
    for a, b, r in pairs:
        adj[a][b] = r
        adj[b][a] = r
    ctx.active_degrees = {node: len(nbrs) for node, nbrs in adj.items()}

    while adj:
        max_deg = max(ctx.active_degrees[n] for n in adj)
        if max_deg <= 0:
            break

        if max_deg == 1:
            # Only isolated pairs left; resolve in descending |corr| order via `rule`
            remaining_edges: list[tuple[Any, Any, float]] = []
            seen: set[tuple[str, str]] = set()
            for u, nbrs in adj.items():
                for v, r in nbrs.items():
                    fa, fb = (u, v) if str(u) <= str(v) else (v, u)
                    key = (str(fa), str(fb))
                    if key not in seen:
                        seen.add(key)
                        remaining_edges.append((fa, fb, r))
            remaining_edges.sort(key=lambda t: (-abs(t[2]), str(t[0]), str(t[1])))

            for fa, fb, r in remaining_edges:
                kept, disc, reason = rule(fa, fb, r, ctx)
                if disc not in discarded_set:
                    discarded_set.add(disc)
                    discarded_order.append(disc)
                records.append(
                    _make_pair_record(
                        ctx.segment, fa, fb, r,
                        kept=kept, discarded=disc,
                        status="discarded",
                        reason=reason,
                    )
                )
            break

        # Pick node to discard among nodes tied at max_deg using `rule` as tie-breaker
        candidates = sorted(
            (n for n in adj if ctx.active_degrees[n] == max_deg),
            key=str,
        )
        hub = candidates[0]
        tie_reason = ""
        for cand in candidates[1:]:
            _, loser, reason = rule(hub, cand, 0.0, ctx)
            if loser == cand:
                hub = cand
            tie_reason = reason

        drop_reason = (
            f"dynamic_max_degree (deg={max_deg})"
            if len(candidates) == 1
            else f"dynamic_max_degree (deg={max_deg}, tiebreak={tie_reason})"
        )

        discarded_set.add(hub)
        discarded_order.append(hub)

        # Log and remove all active edges incident to `hub`
        incident = sorted(adj[hub].items(), key=lambda kv: (-abs(kv[1]), str(kv[0])))
        for nbr, r in incident:
            records.append(
                _make_pair_record(
                    ctx.segment, hub, nbr, r,
                    kept=nbr, discarded=hub,
                    status="discarded",
                    reason=drop_reason,
                )
            )
            del adj[nbr][hub]
            ctx.active_degrees[nbr] -= 1
            if not adj[nbr]:
                del adj[nbr]

        del adj[hub]
        ctx.active_degrees[hub] = 0

    return discarded_order, records


# ---------------------------------------------------------------------------
# 5. Cross-Segment Reconciliation
# ---------------------------------------------------------------------------
def reconcile_segments(
    candidate_features: Sequence[Any],
    to_remove_by_segment: dict[Any, Sequence[Any]],
    strategy: Literal[
        "intersection_survivors", "union_survivors", "priority", "quorum"
    ] = "intersection_survivors",
    *,
    priority_segment: Any | None = None,
    min_segments_survived: int | None = None,
    min_fraction_survived: float | None = None,
) -> list[Any]:
    """
    Combine per-segment removal lists into a final ordered list of kept features.

    Strategies
    ----------
    - "intersection_survivors": Keep feature only if it survived EVERY segment
                                (smallest subset; drops union of removals).
    - "union_survivors":        Keep feature if it survived AT LEAST ONE segment
                                (largest subset; drops intersection of removals).
    - "priority":               Keep features that survived `priority_segment`.
    - "quorum":                 Keep feature if it survived >= `min_segments_survived`
                                (or `min_fraction_survived` of segments).
    """
    if not to_remove_by_segment:
        return list(candidate_features)

    removal_sets = {seg: set(cols) for seg, cols in to_remove_by_segment.items()}
    n_segs = len(removal_sets)

    if strategy == "intersection_survivors":
        drop = set().union(*removal_sets.values())
        return [f for f in candidate_features if f not in drop]

    if strategy == "union_survivors":
        drop = set.intersection(*removal_sets.values())
        return [f for f in candidate_features if f not in drop]

    if strategy == "priority":
        if priority_segment is None or priority_segment not in removal_sets:
            raise ValueError(
                f"priority_segment={priority_segment!r} must be one of "
                f"{list(removal_sets.keys())}."
            )
        drop = removal_sets[priority_segment]
        return [f for f in candidate_features if f not in drop]

    if strategy == "quorum":
        if min_segments_survived is not None:
            k = int(min_segments_survived)
        elif min_fraction_survived is not None:
            k = math.ceil(float(min_fraction_survived) * n_segs)
        else:
            raise ValueError(
                "strategy='quorum' requires `min_segments_survived` or `min_fraction_survived`."
            )
        return [
            f
            for f in candidate_features
            if sum(f not in rset for rset in removal_sets.values()) >= k
        ]

    raise ValueError(f"Unknown reconciliation strategy: {strategy!r}")













feature_cols = [c for c in df.columns if c != segment_col]

# Compose your problem-specific rule (ties cascade left-to-right, then alphabetical)
rule = chain_rules(
    rule_semantic_priority(),        # uses ctx.semantic_priority
    rule_fewer_high_corr_pairs(),
    rule_higher_variance(),
)

to_remove_by_segment: dict[Any, list[Any]] = {}
degenerate_by_segment: dict[Any, list[dict[str, Any]]] = {}

with (
    StreamingCSVWriter("correlated_pairs_by_segment.csv", PAIR_CSV_COLUMNS) as pair_csv,
    StreamingCSVWriter("degenerate_features_by_segment.csv", DEGENERATE_CSV_COLUMNS) as deg_csv,
):
    for seg_val in df[segment_col].dropna().unique():
        seg_df = df.loc[df[segment_col] == seg_val, feature_cols]

        # 1. Your existing correlation step
        corr = fast_spearman_corr(
            seg_df,
            nan_policy="pairwise",
            min_periods=2,
            use_memmap=True,
        )

        # 2. Flag & report constant / all-NaN features separately
        deg_records = detect_degenerate_features(seg_df, corr, segment=seg_val, min_periods=2)
        degenerate_by_segment[seg_val] = deg_records
        deg_csv.write_records(deg_records)

        # 3. Extract correlated pairs & resolve with your chosen toggles
        pairs = extract_correlated_pairs(corr, threshold=0.85)
        ctx = SegmentContext(
            segment=seg_val,
            seg_df=seg_df,
            pairs=pairs,
            threshold=0.85,
            semantic_priority={"core_feature_1": 10, "core_feature_2": 5},
        )
        to_remove, pair_records = resolve_correlated_pairs(
            pairs,
            rule,
            ctx,
            conflict_aware=True,     # True (default) or False
            degree_mode="static",    # "static" or "dynamic"
        )

        # 4. Accumulate your existing dict + stream pairwise audit rows to CSV
        to_remove_by_segment[seg_val] = to_remove
        pair_csv.write_records(pair_records)

# 5. Reconcile surviving features across segments
kept_features = reconcile_segments(
    candidate_features=feature_cols,
    to_remove_by_segment=to_remove_by_segment,
    strategy="intersection_survivors",  # or "union_survivors", "priority", "quorum"
    # priority_segment="segment_A",
)