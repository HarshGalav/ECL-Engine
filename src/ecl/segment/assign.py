"""Assign every loan to exactly one segment and merge thin segments (build prompt §9.2)."""

from __future__ import annotations

from dataclasses import dataclass

import polars as pl

from ecl.config.models import Segmentation
from ecl.errors import DataQualityError
from ecl.logging import get_logger
from ecl.segment.filters import parse_filter

log = get_logger(__name__)


@dataclass(frozen=True)
class SegmentMerge:
    segment: str
    merged_into: str
    defaults: int
    reason: str


def assign_segments(loans: pl.DataFrame, seg: Segmentation) -> pl.DataFrame:
    """Return ``loans`` with a ``segment`` column (the matching rule's name).

    Raises if a loan matches more than one rule, or matches none and there is no fallback.
    """
    cols = frozenset(loans.columns)
    flags = loans.select(
        pl.col("loan_id"),
        *[parse_filter(r.filter, cols).fill_null(False).alias(r.name) for r in seg.segments],
    )
    names = [r.name for r in seg.segments]
    n_match = flags.select(pl.sum_horizontal(names).alias("n"))["n"]
    overlap = flags.filter(n_match > 1)
    if overlap.height:
        raise DataQualityError(
            f"{overlap.height} loan(s) match more than one segment rule, e.g. "
            f"{overlap['loan_id'].head(5).to_list()}. Make the filters mutually exclusive."
        )
    unmatched = flags.filter(n_match == 0)
    if unmatched.height and seg.fallback_segment is None:
        raise DataQualityError(
            f"{unmatched.height} loan(s) match no segment rule, e.g. "
            f"{unmatched['loan_id'].head(5).to_list()}. Add a rule or set fallback_segment."
        )
    segment = pl.lit(seg.fallback_segment, dtype=pl.String)
    for name in reversed(names):
        segment = pl.when(pl.col(name)).then(pl.lit(name)).otherwise(segment)
    out = flags.select("loan_id", segment.alias("segment"))
    if unmatched.height:
        log.info("segment.fallback_used", loans=unmatched.height, segment=seg.fallback_segment)
    return loans.join(out, on="loan_id", how="left")


def merge_thin_segments(
    default_counts: dict[str, int], seg: Segmentation
) -> tuple[dict[str, str], list[SegmentMerge]]:
    """Map each segment to its modelling segment, merging those below the threshold.

    A segment with fewer than ``min_defaults_per_segment`` defaults merges into its
    configured ``parent`` (repeatedly, so chains resolve). A thin segment without a
    parent stays as is and is logged; the PD estimator pools its thin matrix rows.
    """
    parent = {r.name: r.parent for r in seg.segments}
    all_names = list(parent) + ([seg.fallback_segment] if seg.fallback_segment else [])
    target = {n: n for n in all_names}
    counts = {n: default_counts.get(n, 0) for n in all_names}
    merges: list[SegmentMerge] = []
    changed = True
    while changed:
        changed = False
        for name in all_names:
            if target[name] != name:
                continue
            p = parent.get(name)
            if counts[name] < seg.min_defaults_per_segment and p is not None:
                root = p
                while target[root] != root:
                    root = target[root]
                if root == name:
                    continue
                merges.append(
                    SegmentMerge(
                        name,
                        root,
                        counts[name],
                        f"{counts[name]} defaults < min_defaults_per_segment "
                        f"({seg.min_defaults_per_segment})",
                    )
                )
                counts[root] += counts[name]
                for k, v in target.items():
                    if v == name:
                        target[k] = root
                changed = True
    for m in merges:
        log.warning("segment.merged", segment=m.segment, into=m.merged_into, defaults=m.defaults)
    for name in all_names:
        if target[name] == name and counts[name] < seg.min_defaults_per_segment:
            log.warning("segment.thin_no_parent", segment=name, defaults=counts[name])
    return target, merges
