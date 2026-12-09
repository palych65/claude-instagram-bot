"""Keyword detector: a first message containing one of these starts the bot at once.

A first message with none of them isn't ignored: app.py has the fast model read it once the
sender pauses (TRIAGE), so an enquiry worded some other way is still answered. The keywords
are the cheap, instant path. Wider is safe: agent.py still judges each message and only
flags spam and pitches.

The list below suits a product photographer / content creator (the business this bot was
first built for). Edit it freely for your own business. Word-boundary matched,
case-insensitive.
"""
from __future__ import annotations

import re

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
    # how clients actually describe the work (messages like "a reliable, creative
    # photographer for a long-term collaboration" or "discuss creating some product
    # photography assets" were missed by the list above)
    "photographer", "photography", "photoshoot", "photo shoot",
    "product photos", "product shots", "product images", "product video", "product videos",
    "assets", "ugc", "content creator", "campaign", "project",
    "collab", "collaborate", "collaboration", "work together",
    "discuss", "get in touch", "means of contact", "best way to contact", "best way to reach",
    "enquiry", "enquiring", "inquiry", "inquiring",
]

_RE = re.compile(
    r"\b(" + "|".join(re.escape(k) for k in KEYWORDS) + r")\b",
    re.IGNORECASE,
)


def matches_keyword(text: str) -> bool:
    return bool(_RE.search(text or ""))
