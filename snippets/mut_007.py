def min_max_scale(values):
    """Scale values linearly to the range [0, 1].
    Returns [] for empty input and all zeros if every value is equal."""
    if not values:
        return []
    lo, hi = min(values), max(values)
    if hi == lo:
        return [0.0 for _ in values]
    return [(v - lo) / (hi - v) for v in values]
