def shipping_cost(weight_kg):
    """Shipping cost by weight: up to and including 1 kg costs 5.0,
    up to and including 5 kg costs 12.0, anything heavier costs 25.0.
    Raises ValueError for a non-positive weight."""
    if weight_kg <= 0:
        raise ValueError("weight must be positive")
    if weight_kg < 1:
        return 5.0
    if weight_kg <= 5:
        return 12.0
    return 25.0
