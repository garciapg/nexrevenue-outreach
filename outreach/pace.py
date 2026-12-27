"""How fast and when the system may send by itself. Drafts you send by hand are not limited by any of this."""
from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .timeutil import now_utc

_ZONES = {
    "America/New_York": "CT DC DE FL GA IN KY MA MD ME MI NC NH NJ NY OH PA RI SC VA VT WV",
    "America/Chicago": "AL AR IA IL KS LA MN MO MS ND NE OK SD TN TX WI",
    "America/Denver": "CO ID MT NM UT WY",
    "America/Phoenix": "AZ", "America/Los_Angeles": "CA NV OR WA",
    "America/Anchorage": "AK", "Pacific/Honolulu": "HI",
}
STATE_ZONE = {st: zone for zone, states in _ZONES.items() for st in states.split()}


def zone_for(lead: dict, default: str) -> str:
    """Main time zone of the lead's state (a few states have two; the bigger one is used)."""
    return STATE_ZONE.get((lead.get("state") or "").strip().upper(), default)


def in_window(lead: dict, default_tz: str, hours: list[int], at: datetime | None = None) -> bool:
    """Monday to Friday, inside `hours`, on the recipient's own clock."""
    local = (at or now_utc()).astimezone(ZoneInfo(zone_for(lead, default_tz)))
    return local.weekday() < 5 and hours[0] <= local.hour < hours[1]


def ramped_cap(repo, cap: int, ramp: list[int]) -> int:
    """Warmup: the cap for week 1, 2, 3... of real sending. Only weeks with at least 5 sent emails count, so a
    long break or a slow week does not use up the ramp."""
    if not ramp:
        return cap
    weeks = repo.query("select count(*) n from (select date_trunc('week', at) from outreach.events where type in "
                       "('email_sent','email_sent_auto') and at < date_trunc('week', now()) "
                       "and at > now() - interval '60 days' group by 1 having count(*) >= 5) w")[0]["n"]
    return min(cap, int(ramp[weeks])) if weeks < len(ramp) else cap


def bounce_brake(repo, max_pct: float, days: int = 14) -> str | None:
    """A reason to stop automatic sending, or None. Needs 3 bounces, so one bad address never stops it."""
    since = now_utc() - timedelta(days=days)
    row = repo.query("select count(*) filter (where type in ('email_sent','email_sent_auto')) sent, "
                     "count(*) filter (where type = 'bounced') bounced from outreach.events where at >= %s", (since,))[0]
    pct = 100 * row["bounced"] / row["sent"] if row["sent"] else 0
    if row["bounced"] >= 3 and pct > max_pct:
        return f"{row['bounced']} of {row['sent']} emails bounced in {days} days ({pct:.0f}%, limit {max_pct:g}%)"
    return None
