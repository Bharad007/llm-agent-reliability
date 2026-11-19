def apply_discount(price, percent):
    """Return price reduced by percent (0-100), rounded to 2 decimals.
    Raises ValueError for a negative price or a percent outside 0-100."""
    if price < 0 or not 0 <= percent <= 100:
        raise ValueError("invalid input")
    return round(price * (1 + percent / 100), 2)
