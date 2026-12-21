from __future__ import annotations

import polars as pl
import pytest

from ecl.config.models import Segmentation, SegmentRule
from ecl.errors import ConfigError, DataQualityError
from ecl.segment.assign import assign_segments, merge_thin_segments
from ecl.segment.filters import parse_filter

COLS = frozenset({"product", "secured_flag", "dpd", "state"})
DF = pl.DataFrame(
    {
        "loan_id": ["a", "b", "c", "d"],
        "product": ["vehicle", "personal", "gold", "home"],
        "secured_flag": [True, False, True, True],
        "dpd": [0, 10, 40, 100],
        "state": ["KA", "MH", "KA", "TN"],
    }
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("product == 'vehicle' and secured_flag", ["a"]),
        ("not secured_flag", ["b"]),
        ("product in ['gold', 'home'] or dpd >= 10", ["b", "c", "d"]),
        ("30 < dpd", ["c", "d"]),
        ("state not in ('KA',) and (dpd > 50)", ["d"]),
        ("dpd != -1", ["a", "b", "c", "d"]),
    ],
)
def test_filters(text: str, expected: list[str]) -> None:
    assert DF.filter(parse_filter(text, COLS))["loan_id"].to_list() == expected


@pytest.mark.parametrize(
    ("text", "msg"),
    [
        ("__import__('os').system('x')", "not allowed"),
        ("product.upper() == 'X'", "expected a string"),
        ("dpd + 1 > 2", "expected a string"),
        ("unknown == 1", "unknown column"),
        ("1 < dpd < 5", "chained"),
        ("product ==", "not a valid expression"),
        ("1 == 1", "at least one column"),
        ("product in other", "list"),
    ],
)
def test_filters_rejected(text: str, msg: str) -> None:
    with pytest.raises(ConfigError, match=msg):
        parse_filter(text, COLS)


def _seg(*rules: SegmentRule, fallback: str | None = "other", min_d: int = 30) -> Segmentation:
    return Segmentation(
        segments=list(rules), fallback_segment=fallback, min_defaults_per_segment=min_d
    )


def test_assign_with_fallback() -> None:
    seg = _seg(
        SegmentRule(name="veh", filter="product == 'vehicle'"),
        SegmentRule(name="unsec", filter="not secured_flag"),
    )
    out = assign_segments(DF, seg)
    assert dict(zip(out["loan_id"], out["segment"], strict=True)) == {
        "a": "veh",
        "b": "unsec",
        "c": "other",
        "d": "other",
    }


def test_assign_overlap_and_unmatched() -> None:
    with pytest.raises(DataQualityError, match="more than one"):
        assign_segments(
            DF,
            _seg(
                SegmentRule(name="s1", filter="secured_flag"),
                SegmentRule(name="s2", filter="product == 'gold'"),
            ),
        )
    with pytest.raises(DataQualityError, match="match no segment"):
        assign_segments(DF, _seg(SegmentRule(name="s1", filter="secured_flag"), fallback=None))


def test_merge_chain() -> None:
    seg = _seg(
        SegmentRule(name="a", filter="dpd > 0", parent="b"),
        SegmentRule(name="b", filter="dpd > 1", parent="other"),
        SegmentRule(name="c", filter="dpd > 2"),
    )
    target, merges = merge_thin_segments({"a": 5, "b": 10, "c": 100, "other": 40}, seg)
    assert target == {"a": "other", "b": "other", "c": "c", "other": "other"}
    assert {m.segment for m in merges} == {"a", "b"}


def test_no_merge_when_thick() -> None:
    seg = _seg(SegmentRule(name="a", filter="dpd > 0", parent="other"))
    target, merges = merge_thin_segments({"a": 50}, seg)
    assert target["a"] == "a" and not merges
