"""Block 5: Verify. Checks each email can receive mail before anything is drafted.

Providers: auto (default: the best checker you have a key for) | reoon (REOON_KEY, 600 free checks a month) |
millionverifier (paid, MILLIONVERIFIER_KEY) | mx_only (free DNS check: the domain takes mail, the mailbox may not exist).
email_sleuth (free SMTP) runs only on your computer where port 25 is open: see docs/SOURCING.md.
Input: enriched  Output: verified | invalid
"""
from __future__ import annotations

import os

import requests

from .. import statuses as S


class CheckerError(RuntimeError):
    """A mailbox checker could not answer. Never carries the request URL: it holds the API key and logs are public."""


def _get(name: str, url: str, params: dict, timeout: int) -> dict:
    try:
        res = requests.get(url, params=params, timeout=timeout)
        body = res.json()
    except (requests.RequestException, ValueError) as e:
        raise CheckerError(f"{name}: {type(e).__name__}") from None
    if res.status_code >= 400 or not isinstance(body, dict):
        raise CheckerError(f"{name}: HTTP {res.status_code}")
    return body


def mx_only(ctx, lead: dict) -> str:
    domain = lead["email"].split("@")[1]
    return "mx_ok" if ctx.client("dns").mx(domain) else "invalid"


def millionverifier(ctx, lead: dict) -> str:
    res = _get("millionverifier", "https://api.millionverifier.com/api/v3/",
               {"api": os.environ["MILLIONVERIFIER_KEY"], "email": lead["email"], "timeout": 10}, 30)
    if not res.get("result") or res.get("result") == "error":
        raise CheckerError("millionverifier: no result (check credits)")
    return {"ok": "valid", "catch_all": "catch_all", "invalid": "invalid", "disposable": "invalid"}.get(
        res["result"], "unknown")


REOON = {"safe": "valid", "role_account": "valid", "catch_all": "catch_all", "invalid": "invalid", "disabled": "invalid",
         "disposable": "invalid", "spamtrap": "invalid", "inbox_full": "invalid", "unknown": "unknown"}


def reoon(ctx, lead: dict) -> str:
    res = _get("reoon", "https://emailverifier.reoon.com/api/v1/verify",
               {"email": lead["email"], "key": os.environ["REOON_KEY"], "mode": "power"}, 90)
    if res.get("status") not in REOON:
        raise CheckerError("reoon: no result (check the key and credits)")
    if res["status"] == "role_account" and res.get("is_deliverable") is False:
        return "invalid"
    return REOON[res["status"]]


PROVIDERS = {"mx_only": mx_only, "millionverifier": millionverifier, "reoon": reoon}
KEYS = {"reoon": "REOON_KEY", "millionverifier": "MILLIONVERIFIER_KEY"}
SENDABLE = {"valid", "mx_ok", "catch_all"}


def mailbox_checker(name: str) -> str | None:
    """The checker that can confirm one mailbox, or None when only the free domain check is available."""
    wanted = [name] if name in KEYS else (list(KEYS) if name == "auto" else [])
    return next((n for n in wanted if os.environ.get(KEYS[n])), None)


def run(ctx, cfg: dict) -> dict:
    checker = mailbox_checker(cfg.get("provider", "auto"))
    counts = {"verified": 0, "invalid": 0, "errors": 0}
    for lead in ctx.repo.leads([S.ENRICHED], limit=int(cfg.get("batch", 60))):
        name = checker or "mx_only"
        if lead.get("email_source") == "guess":       # enrich already confirmed this exact mailbox
            name, result = "guess", lead.get("email_check") if lead.get("email_check") == "valid" else "invalid"
        else:
            try:
                result = PROVIDERS[name](ctx, lead)
                if result == "unknown":               # the checker could not tell: fall back to the domain check
                    result = mx_only(ctx, lead)
            except CheckerError as e:                 # out of credits or down: outreach goes on with the free check
                counts["checker_down"] = counts.get("checker_down", 0) + 1
                if counts["checker_down"] == 1:
                    ctx.note("verify", "checker_unavailable", detail={"error": str(e)})
                name, result = "mx_only", mx_only(ctx, lead)
            except Exception as e:
                ctx.fail(lead, "verify", e)
                counts["errors"] += 1
                continue
        ok = result in SENDABLE
        ctx.move(lead, "verify", "email_checked", S.VERIFIED if ok else S.INVALID, provider=name,
                 changes={"email_check": result, **ctx.ok(lead)}, detail={"result": result})
        counts["verified" if ok else "invalid"] += 1
    return counts
