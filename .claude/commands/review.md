---
description: Walk Pablo through leads waiting in the Review tab and apply his decisions
---
List leads in status `review`, highest priority first (`python -m outreach today`, or order by
signals->'scan'->>'priority'). For each show business, priority, why this one, fit reason, QA result and the exact
email it gets next. For the ones he is unsure about, open the website and check each reason against the page: say
which hold, which are wrong and which are doubtful. Ask Pablo which to approve, fix or drop. To apply his decisions
set Decision in the Review tab, then run `python -m outreach run approve`.

If `blocks.send.provider` is `gmail_approved`, approving sends the email and its follow-ups: say so before he decides.
