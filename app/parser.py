"""Deterministic English rule parser (fallback when the LLM is unavailable)."""


class ParseError(Exception):
    pass


def parse_rule(text: str) -> dict:
    raise ParseError("not implemented")
