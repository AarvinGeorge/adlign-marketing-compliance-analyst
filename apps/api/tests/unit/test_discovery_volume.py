"""
meta:
  purpose: Discovery ranks a bounded sample of sitemap URLs. The sample size
           must SCALE WITH the page cap instead of always being the ceiling:
           a 3-page check used to cost the same ~20 LLM calls as a 60-page one.
           Also pins the quality property that makes a smaller sample safe:
           diversify() keeps every site section represented.
  deps: pytest; adlign.services.ingestion.discovery.
"""

from adlign.services.ingestion.discovery import (
    _BATCH, _MAX_RANKED, diversify, ranked_volume,
)


def calls(volume: int) -> int:
    """LLM calls implied by a ranked volume."""
    return (volume + _BATCH - 1) // _BATCH


def test_small_cap_ranks_far_less_than_the_ceiling():
    assert ranked_volume(3) < _MAX_RANKED
    assert calls(ranked_volume(3)) <= 2


def test_volume_scales_with_cap():
    assert ranked_volume(3) < ranked_volume(10) < ranked_volume(30)


def test_floor_keeps_a_usable_candidate_pool():
    # even cap=1 must rank enough to choose well
    assert ranked_volume(1) >= 120


def test_never_exceeds_the_existing_ceiling():
    assert ranked_volume(10_000) == _MAX_RANKED


def test_pool_is_much_larger_than_what_is_selected():
    # ranking must leave real choice, not just return everything it ranked
    for cap in (3, 10, 20):
        assert ranked_volume(cap) >= cap * 10


def test_diversify_keeps_every_section_represented_when_sampling_small():
    """The quality property: a smaller sample stays spread across the site
    instead of collapsing onto whichever section sorts first."""
    urls = (
        [f"https://x.com/blog/{i}" for i in range(500)]
        + [f"https://x.com/pricing/{i}" for i in range(20)]
        + [f"https://x.com/legal/{i}" for i in range(20)]
    )
    picked = diversify(urls, 60)
    sections = {u.split("/")[3] for u in picked}
    assert sections == {"blog", "pricing", "legal"}
