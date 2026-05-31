"""Keyword detector — only messages containing one of these trigger the bot."""
from __future__ import annotations
import re

# Edit this list freely. Word-boundary matched, case-insensitive.
KEYWORDS = [
    # pricing / cost language
    "price", "prices", "pricing", "pricelist", "price list",
    "rate", "rates",
    "cost", "costs",
    "quote", "quotes",
    "fee", "fees",
    "how much", "what do you charge", "how much do you charge",
    # booking / availability
    "book", "booking",
    "availability", "available",
    "hire",
    # shoot / service language
    "shoot", "shoots", "shooting", "shoot day",
    "package", "packages",
    "offer", "offers", "offering",
    "service", "services",
    # inbound interest phrases
    "interested in", "would love to work", "love to work with",
    "want to work with", "looking for a photographer", "looking for someone",
    "can you shoot", "do you shoot", "do you do",
    "what's involved", "what does it involve", "what would this involve",
]

_RE = re.compile(
    r"\b(" + "|".join(re.escape(k) for k in KEYWORDS) + r")\b",
    re.IGNORECASE,
)


def matches_keyword(text: str) -> bool:
    return bool(_RE.search(text))
