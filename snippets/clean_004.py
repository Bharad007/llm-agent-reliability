from collections import Counter


def word_count(text):
    """Count occurrences of each word, case-insensitively, splitting on whitespace."""
    return dict(Counter(text.lower().split()))
