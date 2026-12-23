"""Whole-word source search shared by ``odd search`` and the C++ ``open_data_search()``.

A query term matches a source when some token of the source's search text equals
the term, or equals the term plus a trailing ``s``. Tokens are lowercase runs of
ASCII letters and digits, so ``rent`` no longer matches ``current`` and ``poi``
no longer matches ``point``. Every term must match (AND).
"""

from __future__ import annotations

import re

_SPLIT = re.compile(r"[^a-z0-9]+")


def tokenize(text: str) -> set[str]:
    return {token for token in _SPLIT.split(text.lower()) if token}


def query_terms(query: str) -> list[str]:
    return [token for token in _SPLIT.split(query.lower()) if token]


def matches(terms: list[str], tokens: set[str]) -> bool:
    return all(term in tokens or term + "s" in tokens for term in terms)
