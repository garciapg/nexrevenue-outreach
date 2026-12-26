"""Block 8: Approve. Decides what may be drafted.

- Leads you mark approve/drop in the Review tab are applied first.
- QA pass + fit score >= auto_approve_score -> approved automatically.
- Everything else goes to the Review tab for you.
Input: personalized (qa done) and review  Output: approved | review | dropped
"""
from __future__ import annotations

from .. import statuses as S
from ..render import render_step, sequence
from .signals import PRIORITY_SQL, priority, why

REVIEW_HEADER = ["Lead ID", "Decision", "Business", "Priority", "Why This One", "Fit Reason", "Email", "Email Text",
                 "QA", "Website", "Segment", "Fit"]


def next_email(lead: dict, cfg: dict) -> str:
    """The exact email this lead gets next, so approving means approving real words."""
    try:
        done = int(lead.get("emails_sent") or 0)
        step = next(s for s in sequence(cfg, lead.get("segment") or "agency", lead) if s["step"] == done + 1)
        subject, body = render_step(lead, cfg, step["template"])
    except StopIteration:
        return "(no more emails in the sequence)"
    return (f"Subject: {subject}\n\n" if subject else f"(follow-up {done})\n\n") + body


def apply_sheet_decisions(ctx) -> dict:
    counts = {"approved_by_you": 0, "dropped_by_you": 0}
    sheets = ctx.client("sheets")
    by = "sheet_send" if ctx.block_cfg("send").get("provider") == "gmail_approved" else "sheet"
    for row in sheets.read("review"):
        decision = (row.get("Decision") or "").strip().lower()
        lead_id = (row.get("Lead ID") or "").strip()
        if decision not in ("approve", "approved", "yes", "drop", "no") or not lead_id:
            continue
        lead = ctx.repo.get_lead(lead_id)
        if not lead or lead["status"] != S.REVIEW:
            continue
        if decision in ("approve", "approved", "yes"):
            ctx.move(lead, "approve", "approved", S.APPROVED, changes={"approved": True, "approved_by": by})
            counts["approved_by_you"] += 1
        else:
            ctx.move(lead, "approve", "dropped", S.DROPPED, changes={"fit_reason": "dropped in Review tab"})
            counts["dropped_by_you"] += 1
    return counts


def run(ctx, cfg: dict) -> dict:
    counts = apply_sheet_decisions(ctx)
    auto = int(cfg.get("auto_approve_score", 80))
    counts.update({"auto_approved": 0, "to_review": 0})
    for lead in ctx.repo.leads([S.PERSONALIZED], limit=200, where="qa_result is not null"):
        if lead["qa_result"] == "pass" and (lead.get("fit_score") or 0) >= auto:
            ctx.move(lead, "approve", "approved", S.APPROVED, changes={"approved": True, "approved_by": "auto"},
                     detail={"score": lead.get("fit_score")})
            counts["auto_approved"] += 1
        else:
            ctx.move(lead, "approve", "sent_to_review", S.REVIEW, detail={"qa": lead["qa_result"]})
            counts["to_review"] += 1

    if not ctx.dry_run:
        pending = ctx.repo.leads([S.REVIEW], limit=500, order=PRIORITY_SQL)
        rows = [[str(l["id"]), "", l.get("business_name"), priority(l), why(l), l.get("fit_reason"), l.get("email"),
                 next_email(l, ctx.cfg), l.get("qa_result"), l.get("website"), l.get("segment"), l.get("fit_score")]
                for l in pending]
        ctx.client("sheets").write_table("review", REVIEW_HEADER, rows)
    return counts
