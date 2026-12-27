# What we took from Sellbird, and what we left

[Sellbird](https://github.com/ethanplusai/sellbird) is an open source outreach agent. On 2026-12-25 we compared it with
this system and combined the best of both here, in one repo with one database.

**No Sellbird code is in this repo.** It is licensed AGPL-3.0, which would put this public repo under the same
license. We used its documentation for ideas and wrote our own versions.

| Sellbird idea | Here |
| --- | --- |
| Buying signals with a reason behind each prospect | `signals` block, FEX rules: recruiting agents, gives agents leads, sells by phone, team size, many states, names final expense, ad tags. Each keeps its proof |
| Outbox: read the real email, then approve | Review tab: Priority, Why This One, Email Text |
| Approve once and it sends | `send.provider: gmail_approved` (off by default) |
| Pre-send check without a model | `outreach/gate.py`, on every step, drafts too |
| Office hours in the recipient's time zone | `outreach/pace.py`, from the lead's state |
| Warmup ramp and bounce protection | `send.ramp`, `send.max_bounce_pct` |
| Learn and verify the owner's address | `enrich` fallback `guess`, only when a mailbox checker confirms it |
| Honest address status | `verify`: Reoon or MillionVerifier when a key is set |
| Objection playbook for replies | `prompts/reply_draft.v2.md`, FEX objections, approved facts only |
| "What needs me?" in your agent | `python -m outreach today`, `/today` |

## Kept from ours
Google Maps lead gen, FEX qualification, owner name ladder, call list, GHL sync, Supabase, open tracking and GitHub
Actions, which runs without your computer on. Sellbird keeps its data on one computer and has no GHL sync.

## Left out
- **Running Sellbird next to this.** Two systems with separate do-not-contact lists would email the same agencies twice.
- **AI-written openers.** Pablo's v3 rule is short, problem first, no personalized opener.
- **Its dashboard, social posting, texting and mentions.** The Sheet and GHL already cover this, and we do no cold SMS.

## Automatic sending: how it stays safe
Applies to `gmail_approved` and `gmail_auto`.
- `gmail_approved` sends only what you approve in Review after turning it on. Older approvals and leads approved by
  score still become drafts.
- Monday to Friday, 9 to 5 on the recipient's clock. 8 a day in week 1, then 12, 16, 20.
- Stops when more than 5% bounce over 14 days (at least 3 bounces).
- Looks at the thread before each follow-up: if they wrote back, nothing goes out.
- If a run dies while sending, the lead goes to Review with "check Gmail Sent" instead of being sent again.
- `paused: true` stops everything.
