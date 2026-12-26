"""Block 9: Send. Creates Gmail drafts for approved leads and due follow-ups, or sends them.

Providers:
- gmail_drafts (default): everything becomes a draft and you press Send.
- gmail_approved: an email you approved yourself (Review tab) goes out on its own, and so do its follow-ups.
  Leads the score approved still become drafts, because nobody has read those yet.
- gmail_auto: everything approved goes out on its own.
Automatic sends wait for office hours on the recipient's clock, follow the warmup ramp, and stop when too many
emails bounce. Every email passes gate.py first, draft or not.
Input: approved (step 1), sent with a due next step  Output: drafted (or sent), completed, review (gate failed)
"""
from __future__ import annotations

from .. import gate
from .. import statuses as S
from ..integrations.gmail import header, sender_email
from ..log import lead_line
from ..pace import bounce_brake, in_window, ramped_cap
from ..render import body_only, offer_for, render_email, sequence
from ..timeutil import add_business_days, local_midnight_utc, now_utc
from .signals import PRIORITY_SQL

AUTO = ("gmail_approved", "gmail_auto")
BY_YOU = "sheet_send"      # set by the approve block only while provider is gmail_approved, so older approvals stay drafts
COMPLETE_AFTER_DAYS = 5   # after the last email, wait this many business days for a reply


def _sends_itself(provider: str, lead: dict) -> bool:
    return provider == "gmail_auto" or (provider == "gmail_approved" and lead.get("approved_by") == BY_YOU)


def _maybe_sent_already(ctx, lead: dict, step: int) -> bool:
    """True when an earlier run started sending this step and never recorded the result (a crash or a network
    cut). We cannot know if it left, so a person looks. Approving the lead again clears it."""
    return bool(ctx.repo.query(
        "select 1 from outreach.events e where e.lead_id = %s and e.type = 'send_started' and (e.detail->>'step')::int = %s "
        "and e.at > coalesce((select max(a.at) from outreach.events a where a.lead_id = e.lead_id and a.type = 'approved'),"
        " '-infinity') limit 1", (lead["id"], step)))


def _they_wrote_back(gmail, lead: dict) -> bool:
    """Looks at the thread itself right before an automatic follow-up, in case the replies block has not run yet."""
    if not lead.get("gmail_thread_id"):
        return False
    me = getattr(gmail, "from_email", "").lower()
    return any(sender_email(m) != me for m in gmail.thread(lead["gmail_thread_id"]).get("messages", []))


def _rfc_id(gmail, message_id: str) -> str | None:
    """Message-ID of an email we just sent, so follow-ups land in the same thread for the other person too."""
    try:
        return header(gmail.get(message_id, "metadata"), "Message-ID") or None
    except Exception:
        return None


def _subject(lead: dict, step: dict, rendered_subject: str | None) -> str:
    if step["step"] == 1:
        return rendered_subject or lead.get("subject") or f"{lead.get('business_name')}"
    base = (lead.get("first_subject") or rendered_subject or "").removeprefix("Re: ")
    return f"Re: {base}"


def _deliver(ctx, cfg: dict, lead: dict, step: dict, provider: str) -> bool:
    """True when a draft or email went out, False when the gate stopped it."""
    gmail = ctx.client("gmail")
    rendered_subject, body, html = render_email(lead, ctx.cfg, step["template"], step["step"])
    subject = _subject(lead, step, rendered_subject)
    found = gate.issues(lead, subject, body_only(lead, ctx.cfg, step["template"]), body, step["step"],
                        (ctx.cfg.get("owner") or {}).get("approved_claims"))
    if found:
        # A follow-up keeps its place: approving it in Review tries the same step again.
        ctx.move(lead, "send", "gate_blocked", S.REVIEW, changes={
            "qa_result": "fail: " + "; ".join(found), "approved": False, "approved_by": None},
            detail={"step": step["step"], "issues": found})
        return False
    follow_up = step["step"] > 1
    thread = lead.get("gmail_thread_id") if follow_up else None
    reply_to = lead.get("last_rfc_id") if follow_up else None
    if ctx.dry_run:
        lead_line("send", lead, f"{provider} step {step['step']}")
        return True
    data = {**(lead.get("data") or {}), "offer": offer_for(lead, ctx.cfg) or "calls"} if step["step"] == 1 \
        else (lead.get("data") or {})
    if _sends_itself(provider, lead):
        if _maybe_sent_already(ctx, lead, step["step"]):
            ctx.move(lead, "send", "send_unconfirmed", S.REVIEW, changes={
                "qa_result": f"fail: email {step['step']} may already have gone out, check Gmail Sent before approving"},
                detail={"step": step["step"]})
            return False
        if follow_up and _they_wrote_back(gmail, lead):
            return False                               # the replies block will file it on its next run
        ctx.note("send", "send_started", lead, detail={"step": step["step"]})
        out = gmail.send(lead["email"], subject, body, thread, reply_to, html)
        nxt = _next_step(ctx, lead, step["step"])
        rfc_id = _rfc_id(gmail, out["message_id"])
        ctx.repo.add_message(lead["id"], "out", "sent", step=step["step"], gmail_id=out["message_id"], rfc_id=rfc_id,
                             thread_id=out["thread_id"], subject=subject, body=body, template=step["template"],
                             sent_at=now_utc())
        ctx.move(lead, "send", "email_sent_auto", S.SENT, provider=provider, changes={
            "step": step["step"], "gmail_thread_id": out["thread_id"], "sent_at": now_utc(), "data": data,
            "last_rfc_id": rfc_id or lead.get("last_rfc_id"),
            "first_subject": subject if step["step"] == 1 else lead.get("first_subject"),
            "emails_sent": int(lead.get("emails_sent") or 0) + 1, "last_touch_at": now_utc(),
            "next_action_at": add_business_days(now_utc(), nxt["day"] if nxt else COMPLETE_AFTER_DAYS), "draft_id": None},
            detail={"step": step["step"], "subject": subject})
        return True
    out = gmail.create_draft(lead["email"], subject, body, thread, reply_to, html)
    ctx.repo.add_message(lead["id"], "out", "draft", step=step["step"], gmail_id=out["message_id"],
                         thread_id=out["thread_id"], subject=subject, body=body, template=step["template"])
    ctx.move(lead, "send", "draft_created", S.DRAFTED, provider=provider, changes={
        "step": step["step"], "draft_id": out["draft_id"], "data": data, "gmail_thread_id": out["thread_id"] or thread,
        "first_subject": subject if step["step"] == 1 else lead.get("first_subject")},
        detail={"step": step["step"], "subject": subject, "draft_id": out["draft_id"]})
    return True


def _next_step(ctx, lead: dict, current: int) -> dict | None:
    steps = sequence(ctx.cfg, lead.get("segment") or "agency", lead)
    return next((s for s in steps if s["step"] == current + 1), None)


def run(ctx, cfg: dict) -> dict:
    counts = {"drafted": 0, "sent": 0, "completed": 0, "suppressed": 0, "errors": 0}
    if ctx.cfg.get("paused"):
        return {"paused": True}
    provider = cfg.get("provider", "gmail_drafts")
    tz = ctx.cfg.get("timezone", "America/New_York")
    hours = cfg.get("business_hours", [9, 17])
    cap = int(cfg.get("daily_cap", 20))
    used = ctx.repo.sent_since(local_midnight_utc(tz))
    room = cap - used
    auto_room, brake = 0, None
    if provider in AUTO:
        brake = bounce_brake(ctx.repo, float(cfg.get("max_bounce_pct", 5)))
        auto_room = 0 if brake else ramped_cap(ctx.repo, cap, cfg.get("ramp") or []) - used
        if brake:
            counts["auto_sending_stopped"] = brake
            ctx.note("send", "bounce_brake", detail={"reason": brake})

    # 1) finish sequences whose last email was sent and whose wait is over
    for lead in ctx.repo.leads([S.SENT], limit=500, where="next_action_at <= now()"):
        if _next_step(ctx, lead, int(lead.get("step") or 0)) is None:
            ctx.move(lead, "send", "sequence_completed", S.COMPLETED)
            counts["completed"] += 1

    # 2) follow-ups first (they keep threads alive), then new leads, best fit first
    due = ctx.repo.leads([S.SENT], limit=200, where="next_action_at <= now()", order="next_action_at")
    # Several contacts at one company get spaced out: no new first email while a colleague's draft is waiting
    # or was sent less than contact_gap_days ago.
    gap = int(cfg.get("contact_gap_days", 2))
    new = ctx.repo.leads([S.APPROVED], limit=200, order=PRIORITY_SQL, where=(
        "(domain is null or not exists (select 1 from outreach.leads o where o.domain = leads.domain "
        "and o.id <> leads.id and (o.status = 'drafted' or o.sent_at > now() - make_interval(days => %s))))"),
        params=(gap,))
    drafted_domains: set[str] = set()
    for lead in due + new:
        if room <= 0:
            counts["capped"] = True
            break
        if lead["status"] == S.APPROVED and gap > 0 and lead.get("domain") in drafted_domains:
            continue                       # a colleague at this company already got a first email today
        # Emails already sent decide the step, so a follow-up you sent back to Review is never restarted at email 1.
        done = int(lead.get("step") or 0) if lead["status"] == S.SENT else int(lead.get("emails_sent") or 0)
        step = _next_step(ctx, lead, done)
        if not step:
            continue
        blocked = ctx.repo.is_suppressed(lead.get("email"), lead.get("domain"), lead.get("phone"))
        if blocked:
            ctx.move(lead, "send", "suppressed", S.SUPPRESSED, detail={"match": blocked})
            counts["suppressed"] += 1
            continue
        itself = _sends_itself(provider, lead)
        if itself and (auto_room <= 0 or not in_window(lead, tz, hours)):
            counts["waiting"] = counts.get("waiting", 0) + 1      # goes out later: warmup, office hours or bounces
            continue
        try:
            if not _deliver(ctx, cfg, lead, step, provider):
                counts["gate_blocked"] = counts.get("gate_blocked", 0) + 1
                continue
            if lead.get("domain"):
                drafted_domains.add(lead["domain"])
            counts["sent" if itself else "drafted"] += 1
            room -= 1
            auto_room -= 1
        except Exception as e:
            ctx.fail(lead, "send", e)
            counts["errors"] += 1
    return counts
