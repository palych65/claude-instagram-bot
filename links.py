"""Website pages the bot can share when relevant.

Set SITE in .env (your website root) and edit PAGES to match your real pages.
The bot is told about these and shares the most relevant one in conversation.
"""
import os

SITE = os.environ.get("SITE", "https://www.example.com").rstrip("/")

# name -> URL. Rename / add / remove to match your own site.
PAGES = {
    "home": SITE,
    "portfolio": f"{SITE}/portfolio",
    "services": f"{SITE}/services",
    "pricing": f"{SITE}/pricing",
    "contact": f"{SITE}/contact",
    # Add topic pages so the bot can match an enquiry to the right page, e.g.:
    # "jewellery": f"{SITE}/jewellery",
    # "fragrance": f"{SITE}/fragrance",
}

# Rendered into the agent prompt so it shares the right link in context.
LINKS_BLOCK = "\n".join(f"- {name}: {url}" for name, url in PAGES.items())
