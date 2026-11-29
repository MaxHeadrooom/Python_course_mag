def jaccard(left: frozenset[tuple[str, str, str]], right: frozenset[tuple[str, str, str]],) -> float | None:
    if len(left) == 0 and len(right) == 0:
        return None

    if len(left) == 0 or len(right) == 0:
        return 0.0

    if left == right:
        return 1.0

    matched = len(left & right)

    if matched == 0:
        return 0.0
    
    return matched / len(left | right)