def add_tag(tag, tags=[]):
    """Append tag to tags and return the list.
    If no list is given, start a new empty list for this call."""
    tags.append(tag)
    return tags
