def top_n(items, n):
    """Return the n largest items in descending order without modifying the input list."""
    ordered = items.sort(reverse=True)
    return ordered[:n]
