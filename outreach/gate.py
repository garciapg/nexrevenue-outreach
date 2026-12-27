"""The last check before an email leaves, or a draft is made. Plain rules, no model, on the exact text to be sent.

QA checks a lead when it is written; the gate checks the finished email for every step, right before delivery, so a
bad template edit, a changed address or a late opt-out cannot slip through in between.
"""
from __future__ import annotations

import re

from .blocks.qa import ADDRESS, BAD_FE, BANNED
from .blocks.verify import SENDABLE

EMAIL = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[A-Za-z]{2,}$")
LINK = re.compile(r"(?:https?://|www\.)\S+|\b[a-z0-9-]+\.(?:com|net|org|io|co|ai|app)\b(?:/\S*)?", re.I)
MAX_WORDS = 125


def issues(lead: dict, subject: str, body: str, full_text: str, step: int, approved: list[str] | None = None) -> list[str]:
    """`body` is the message alone; `full_text` also has the signature and footer. `approved` are the exact promises
    Pablo signed off (owner.approved_claims): any other wording of a guarantee is still blocked."""
    out = []
    if not EMAIL.match(lead.get("email") or ""):
        out.append("email address is not valid")
    if lead.get("email_check") and lead["email_check"] not in SENDABLE:
        out.append(f"address check says {lead['email_check']}")
    if not body.strip() or not (subject or "").strip():
        out.append("empty subject or body")
    if re.search(r"\{\{|\}\}|\[(?:name|company|first name|x)\]", f"{subject}\n{full_text}", re.I):
        out.append("unfilled template variable")
    rest = f"{subject}\n{body}"
    for claim in approved or []:
        rest = rest.replace(claim, "")
    if BANNED.search(rest):
        out.append("banned phrase: " + BANNED.search(rest).group(0).lower())
    if BAD_FE.search(f"{subject}\n{body}"):
        out.append("write FEX, not fe")
    if len(body.split()) > MAX_WORDS:
        out.append(f"over {MAX_WORDS} words")
    if len(LINK.findall(body)) > 1:
        out.append("more than one link")
    if "—" in body or "–" in body:
        out.append("dash in the email")
    if not ADDRESS.search(full_text):
        out.append("missing business address")
    if 'Reply "no"' not in full_text:
        out.append("missing opt-out line")
    if step == 1 and re.match(r"\s*(re|fwd?):", subject or "", re.I):
        out.append("first email pretends to be a reply")
    return out
