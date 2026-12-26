"""Block 4: Enrich. Picks the best contact email for each qualified lead.

Providers: site_emails (free: emails found on their own website + any email given at intake).
Fallback `guess` (needs a mailbox checker key, see verify): when the site shows no email but we know the owner's
name, try the usual formats at their own domain and keep one only if the checker confirms that exact mailbox.
Input: qualified  Output: enriched | no_contact
"""
from __future__ import annotations

import re

from .. import statuses as S
from ..log import lead_line
from ..render import first_name
from .verify import PROVIDERS as MAILBOX_CHECKS
from .verify import CheckerError, mailbox_checker

GENERIC = ("info", "contact", "admin", "office", "support", "sales", "hello", "help", "team", "service",
           "customerservice", "inquiries", "enquiries", "marketing", "noreply", "no-reply", "mail", "billing")


def email_type(email: str) -> str:
    local = email.split("@")[0].lower()
    return "generic" if any(local == g or local.startswith(g + ".") for g in GENERIC) else "person"


def candidates(lead: dict) -> list[tuple[str, str]]:
    """Every email we know for this company, best first: (email, source)."""
    seen: dict[str, str] = {}
    if lead.get("email"):
        seen[lead["email"].lower()] = "intake"
    for e in (lead.get("data") or {}).get("extra_emails", []):
        seen.setdefault(e.lower(), "intake")
    for e in (lead.get("signals") or {}).get("site_emails", []):
        seen.setdefault(e.lower(), "website")
    for e in (lead.get("data") or {}).get("bio_emails", []):
        seen.setdefault(e.lower(), "social")
    domain = (lead.get("domain") or "").lower()
    first = (lead.get("contact_name") or "").split(" ")[0].lower()

    def score(item: tuple[str, str]) -> int:
        e, src = item
        s = 0
        if domain and e.endswith("@" + domain):
            s += 4
        if email_type(e) == "person":
            s += 3
        if first and first in e.split("@")[0]:
            s += 3
        if src == "intake":
            s += 1
        if re.search(r"\d{3,}", e.split("@")[0]):
            s -= 2
        return s

    return sorted(seen.items(), key=score, reverse=True)


def best_email(lead: dict) -> tuple[str | None, str | None]:
    cands = candidates(lead)
    return cands[0] if cands else (None, None)


COPY = ["segment", "business_name", "website", "domain", "phone", "address", "city", "state", "category",
        "rating", "reviews", "fit_score", "fit_reason", "buys_via", "signals", "research_text", "research_pages",
        "prompt_version"]


def add_contacts(ctx, lead: dict, primary: str, max_contacts: int) -> int:
    """Other people at the same company become their own leads (own email, thread and sequence).
    Only named person addresses count, never a second info@. Same domain, or given by you at intake."""
    made = 0
    domain = (lead.get("domain") or "").lower()
    for email, src in candidates(lead):
        if made >= max_contacts - 1:
            break
        if email == primary or email_type(email) != "person":
            continue
        if src == "website" and domain and not email.endswith("@" + domain):
            continue
        if ctx.repo.is_suppressed(email=email) or ctx.repo.find_duplicate(None, email, None):
            continue
        if ctx.dry_run:
            lead_line("enrich", lead, "would add another contact")
            made += 1
            continue
        values = {k: lead.get(k) for k in COPY}
        values.update(status=S.ENRICHED, email=email, email_type="person", email_source=src,
                      source="contact", source_ref=str(lead["id"]),
                      data={"parent_lead_id": str(lead["id"]), "contact": True})
        new_id = ctx.repo.insert_lead(values)
        ctx.repo.event(new_id, ctx.run_id, "enrich", "contact_added", to_status=S.ENRICHED,
                       detail={"email": email, "company": lead.get("business_name"), "parent": str(lead["id"])})
        made += 1
    return made


BIO_PROFILES = {"instagram": "https://www.instagram.com/{h}/", "tiktok": "https://www.tiktok.com/@{h}"}


def bio_emails(web, socials: dict) -> list[str]:
    """Emails in public Instagram / TikTok bios (no login, like kiryano/Scout). Public pages often hide the
    bio from logged-out visitors, so this finds something only now and then; failures are ignored."""
    from .research import extract_emails
    found: list[str] = []
    for platform, url in (socials or {}).items():
        if platform not in BIO_PROFILES:
            continue
        handle = url.rstrip("/").split("/")[-1].lstrip("@")
        if not handle:
            continue
        got = web.fetch(BIO_PROFILES[platform].format(h=handle))
        if got:
            for e in extract_emails(got[1]):
                if e not in found and not e.endswith(("instagram.com", "tiktok.com", "facebook.com")):
                    found.append(e)
    return found


def formats(lead: dict) -> list[str]:
    """Usual small-agency addresses for a full name at the company's own domain, most common first."""
    first, words = first_name(lead).lower(), re.findall(r"[a-z]+", (lead.get("contact_name") or "").lower())
    domain = (lead.get("domain") or "").lower()
    if not first or len(words) < 2 or len(words[-1]) < 2 or words[-1] == first or not domain or domain in SHARED_HOSTS:
        return []
    last = words[-1]
    return [f"{first}@{domain}", f"{first[0]}{last}@{domain}", f"{first}.{last}@{domain}"]


# Listing pages and site builders: the domain is not the agency's, so an address there would reach someone else.
SHARED_HOSTS = {"facebook.com", "instagram.com", "linkedin.com", "linktr.ee", "wixsite.com", "weebly.com",
                "sites.google.com", "google.com", "yelp.com", "business.site", "godaddysites.com", "squarespace.com"}


def guess_email(ctx, lead: dict) -> str | None:
    """A guessed address that a real mailbox check confirmed, or None. Catch-all domains accept anything, so a
    guess there proves nothing and is not used."""
    checker = mailbox_checker(ctx.block_cfg("verify").get("provider", "auto"))
    if not checker or ctx.dry_run:
        return None
    if ctx.repo.is_suppressed(domain=lead.get("domain")):
        return None
    for email in formats(lead):
        if ctx.repo.is_suppressed(email=email) or ctx.repo.find_duplicate(None, email, None):
            continue
        try:
            result = MAILBOX_CHECKS[checker](ctx, {**lead, "email": email})
        except CheckerError:
            return None
        if result == "valid":
            return email
        if result == "catch_all":
            return None
    return None


PROVIDERS = {"site_emails": best_email}   # add scout / apollo / prospeo here (each returns (email, source))


def run(ctx, cfg: dict) -> dict:
    counts = {"enriched": 0, "no_contact": 0}
    chain = [cfg.get("provider", "site_emails")] + list(cfg.get("fallback", []) or [])
    batch = ctx.repo.leads([S.QUALIFIED], limit=int(cfg.get("batch", 60)))
    if "guess" in chain and mailbox_checker(ctx.block_cfg("verify").get("provider", "auto")):
        # Agencies parked earlier without an email get one try, now that a checker can confirm a guess.
        batch += [l for l in ctx.repo.leads([S.NO_CONTACT], limit=20, where="contact_name is not null and "
                                            "coalesce(data->>'guess_tried', '') = ''") if formats(l)]
    for lead in batch:
        socials = (lead.get("data") or {}).get("socials") or {}
        if cfg.get("social_bio", True) and socials and not candidates(lead):
            try:
                found = bio_emails(ctx.client("web"), socials)
            except Exception:
                found = []
            if found:
                lead["data"] = {**(lead.get("data") or {}), "bio_emails": found}
        email, src = None, None
        for name in chain:
            if name in PROVIDERS:
                email, src = PROVIDERS[name](lead)
                if email:
                    break
        if email and ctx.repo.is_suppressed(email=email):
            email = None
        check, tried = None, False
        if not email and "guess" in chain and not candidates(lead):   # never guess around an address that opted out
            tried = bool(formats(lead)) and mailbox_checker(ctx.block_cfg("verify").get("provider", "auto")) is not None
            email = guess_email(ctx, lead)
            if email:
                src, check = "guess", "valid"
                counts["guessed"] = counts.get("guessed", 0) + 1
        if not email:
            ctx.move(lead, "enrich", "no_email_found", S.NO_CONTACT, provider="site_emails",
                     changes={"data": {**(lead.get("data") or {}), "guess_tried": True}} if tried else None,
                     detail={"phone": lead.get("phone")})
            counts["no_contact"] += 1
            continue
        data = dict(lead.get("data") or {})
        extra = 0
        if not data.get("contact") and not data.get("contacts_added"):
            extra = add_contacts(ctx, lead, email, int(cfg.get("max_contacts", 3)))
            data["contacts_added"] = True
        ctx.move(lead, "enrich", "email_found", S.ENRICHED, provider="site_emails",
                 changes={"email": email, "email_type": email_type(email), "email_source": src, "data": data,
                          **({"email_check": check} if check else {}),
                          **ctx.ok(lead)},
                 detail={"email": email, "source": src, "more_contacts": extra})
        counts["enriched"] += 1
        counts["contacts_added"] = counts.get("contacts_added", 0) + extra
    return counts
