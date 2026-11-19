def chunk(items, size):
    """Split items into consecutive chunks of the given size;
    the last chunk may be shorter. Raises ValueError if size is not positive."""
    if size <= 0:
        raise ValueError("size must be positive")
    return [items[i:i + size] for i in range(0, len(items), size)]
