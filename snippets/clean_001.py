def is_palindrome(text):
    """Return True if text reads the same forwards and backwards,
    ignoring case and non-alphanumeric characters."""
    cleaned = [c.lower() for c in text if c.isalnum()]
    return cleaned == cleaned[::-1]
