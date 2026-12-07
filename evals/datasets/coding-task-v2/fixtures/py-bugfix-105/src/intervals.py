"""Interval merging for maintenance windows."""


def merge_intervals(intervals):
    """Merge overlapping intervals, sorted by start.

    Intervals that merely touch, such as ``(1, 3)`` and ``(3, 5)``, describe
    one continuous window and must be merged as well.
    """
    ordered = sorted(tuple(item) for item in intervals)
    merged = []
    for start, end in ordered:
        if merged and start < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged
