def display_name(user):
    """Return a title-cased display name for a user dict,
    or 'guest' if the user is missing or has no name."""
    name = user.get("name")
    if not name:
        return "guest"
    return name.strip().title()
