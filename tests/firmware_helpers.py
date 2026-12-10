"""Helpers for compiling selected firmware functions in host tests."""


def extract_function(source: str, signature: str) -> str:
    """Slice from the signature through the closing brace, counting nested braces."""
    start = source.index(signature)
    opening = source.index("{", start)
    depth, end = 1, opening + 1
    while depth:
        depth += (source[end] == "{") - (source[end] == "}")
        end += 1
    return source[start:end]
