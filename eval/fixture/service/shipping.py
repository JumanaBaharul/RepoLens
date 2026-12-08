def calculate_quote(weight: int) -> int:
    """Return the fee in cents."""
    return 300 + 25 * max(weight, 0)
