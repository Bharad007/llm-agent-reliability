def window_sums(values, k):
    """Return the sum of every window of k consecutive items, left to right.
    Returns an empty list if k is not positive or larger than len(values)."""
    if k <= 0 or k > len(values):
        return []
    return [sum(values[i:i + k]) for i in range(len(values) - k)]
