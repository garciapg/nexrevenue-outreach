# What we sell (public version)

This repo is public. Costs, ad spend, terms and margins are **not** here: they are in the private table
`outreach.context`, key `offer-system`. Read them with `python -m outreach context offer-system`, or a SELECT through
the Supabase connector. Never copy them into this repo, an issue, a pull request or a run log.

## Main offer to agencies: `system`
We'll install an AI acquisition system that's guaranteed to generate 90 FEX policies in the next 90 days and build the
foundations to scale your agency to 8 figures, or you don't pay. Done for you: ads, funnels, call flow and tracking. We can also keep running it after the install.

- **For:** agencies selling final expense, in English or English and Spanish, that want to grow and own their acquisition.
- **They get:** their own inbound calls and form leads, the source and cost of each one, and full control of the pipeline.
- **Instead of:** vendor traffic they can't trace, people asking for free state benefits, and a race to the bottom on price.
- **Why us:** we only do FEX, we work in it every day, and we know how hard platforms, middlemen and untraceable traffic are.

## Second offer: `calls`
Inbound calls, leads and live transfers from our own funnels. Used for the `buyer` segment.

## Rules for copy
- To agencies, don't say we are publishers or that we sell calls: they ask to buy calls instead of the system. If they ask
  directly, answer honestly and steer back to owning the system.
- The guarantee appears only in the exact words listed in `pipeline.yaml` under `owner.approved_claims`. `gate.py`
  blocks any other promise.
- "You don't pay" means what they pay us. Email 2 says the system runs on their ad budget, and any reply that asks gets a
  straight answer: ad spend is not refunded.
- Offer the exact terms before anyone commits. No other income claims, no "unlimited", no prices in cold emails.
- Changing the offer: update the private context first, then this file, the templates and `approved_claims`.
