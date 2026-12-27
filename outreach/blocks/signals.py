"""Block: Signals. Reads the saved website text for reasons an agency would want FEX leads, and turns them into
a priority plus a plain "why this one" line. No model, no cost.

Every signal keeps the words it was found in (`proof`), so nobody has to trust a label. Signals decide who goes
first and what you see in Review. They never change fit_score, approve a lead, or get quoted in an email.
Input: any lead that has website text and has not been drafted yet  Output: same status, signals.scan filled
"""
from __future__ import annotations

import re

from .. import statuses as S

VERSION = 1            # raise this after changing the rules: every waiting lead is scanned again
MAX_BOOST = 25
SCAN = [S.QUALIFIED, S.ENRICHED, S.VERIFIED, S.PERSONALIZED, S.REVIEW, S.APPROVED, S.NO_CONTACT]

# key: (label, points, pattern). One hit is enough, the first one found is the proof.
TEXT_RULES: dict[str, tuple[str, int, str]] = {
    "recruiting": ("recruiting agents", 10,
                   r"join our (?:sales )?team|become an? (?:\w+ ){0,3}agent|(?:now|we(?:'|’)re|we are|currently) hiring|"
                   r"agent opportunit\w+|career opportunit\w+|agent careers|(?:agent|agency) contracting"),
    "gives_leads": ("gives its agents leads", 10,
                    r"leads? (?:are )?provided|we provide (?:\w+ ){0,3}leads|(?:free|exclusive|warm|in-?house) leads|"
                    r"lead (?:program|system)"),
    "phone_sales": ("sells by phone", 10,
                    r"tele-?sales|(?:sell|sales|selling) (?:over|by) the phone|call cent(?:er|re)|(?:remote|virtual) agents?"),
    "multi_state": ("sells in many states", 5,
                    r"licensed in (?:over |more than )?\d{2}\+? states|\ball (?:50|fifty) states|\b[1-5]\d\+? states\b"),
    "fex_focus": ("names final expense on its site", 5,
                  r"final expense|burial insurance|funeral (?:insurance|expense)|seguro (?:funerario|de entierro)|gastos finales"),
}
# "1,200+ licensed agents" counts; "5-10 other agents", a zip code or "300+ reviews" next to a menu does not.
TEAM = re.compile(r"(?<![\w,.\-–$])(\d{1,3}(?:,\d{3})+|\d{1,4})[ \t]*\+?[ \t]+"
                  r"(?:(?:licensed|independent|insurance|life|professional|contracted|active|sales|appointed)[ \t]+){0,2}"
                  r"(?:agents|producers|advisors)\b", re.I)
NEGATED = re.compile(r"\b(?:not|never|no|isn(?:'|’)t|aren(?:'|’)t|without)\s+(?:an?\s+|your\s+)?(?:\w+\s+)?$", re.I)
HEALTH = re.compile(r"\bmedicare\b|\bobamacare\b|\baca\b|\bhealth insurance\b|\bmarketplace\b", re.I)
FEX = re.compile(TEXT_RULES["fex_focus"][2], re.I)

# Tags in the page code, saved by the research block. A tag shows they set ads up, not that ads run today.
TAG_RULES: dict[str, tuple[str, int, str]] = {
    "meta_pixel": ("has a Meta ad pixel", 8, r"connect\.facebook\.net/[^\"']*fbevents|\bfbq\(\s*['\"]init"),
    "google_ads": ("has a Google Ads tag", 8, r"\bAW-\d{6,}|googleadservices\.com/pagead"),
}


def page_tags(htmls: list[str]) -> dict[str, str]:
    """{key: proof} for ad tags in raw page code. Called by research, which is the only block that sees the code."""
    out = {}
    for key, (_, _, pattern) in TAG_RULES.items():
        for html in htmls:
            m = re.search(pattern, html)
            if m:
                out[key] = m.group(0)[:60]
                break
    return out


def _proof(text: str, start: int, end: int) -> str:
    return re.sub(r"\s+", " ", text[max(0, start - 40):end + 40]).strip()


def scan(lead: dict) -> dict:
    # Page markers hold URLs like /become-an-agent: they are not something the company says.
    text = re.sub(r"^=== PAGE:.*$", "", lead.get("research_text") or "", flags=re.M)
    found, points = [], 0
    for key, (label, pts, pattern) in TEXT_RULES.items():
        m = next((m for m in re.finditer(pattern, text, re.I) if not NEGATED.search(text[max(0, m.start() - 25):m.start()])), None)
        if m:
            found.append({"key": key, "label": label, "proof": _proof(text, m.start(), m.end())})
            points += pts
    team = max(((int(m.group(1).replace(",", "")), m) for m in TEAM.finditer(text)), key=lambda t: t[0], default=None)
    if team and team[0] >= 5:
        found.append({"key": "team", "label": f"says {team[0]:,} agents", "proof": _proof(text, *team[1].span())})
        points += 10 if team[0] >= 50 else 5
    for key, proof in ((lead.get("signals") or {}).get("page_tags") or {}).items():
        if key in TAG_RULES:
            found.append({"key": key, "label": TAG_RULES[key][0], "proof": proof})
            points += TAG_RULES[key][1]
    health, fex = len(HEALTH.findall(text)), len(FEX.findall(text))
    if health >= 15 and health > 8 * fex:
        found.append({"key": "health_heavy", "label": "mostly health or Medicare", "proof": f"{health} mentions vs {fex} FEX"})
        points -= 10
    boost = min(points, MAX_BOOST)
    return {"v": VERSION, "found": found, "boost": boost,
            "priority": max(0, min(100, int(lead.get("fit_score") or 0) + boost))}


def why(lead: dict) -> str:
    found = ((lead.get("signals") or {}).get("scan") or {}).get("found") or []
    return ", ".join(f["label"] for f in found)


def priority(lead: dict) -> int:
    got = ((lead.get("signals") or {}).get("scan") or {}).get("priority")
    return int(got if got is not None else lead.get("fit_score") or 0)


# For ORDER BY: best reasons first, plain fit score for leads not scanned yet.
PRIORITY_SQL = "coalesce((signals->'scan'->>'priority')::int, fit_score, 0) desc, created_at"


def run(ctx, cfg: dict) -> dict:
    counts = {"scanned": 0, "with_reasons": 0}
    for lead in ctx.repo.leads(SCAN, limit=int(cfg.get("batch", 300)), params=(VERSION,),
                               where="coalesce((signals->'scan'->>'v')::int, 0) < %s"):
        result = scan(lead)
        ctx.move(lead, "signals", "signals_scanned", changes={"signals": {**(lead.get("signals") or {}), "scan": result}},
                 provider="rules", detail={"priority": result["priority"], "keys": [f["key"] for f in result["found"]]})
        counts["scanned"] += 1
        counts["with_reasons"] += bool(result["found"])
    return counts
