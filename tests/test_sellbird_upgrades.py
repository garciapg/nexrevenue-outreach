"""Signals, mailbox checks, owner email finder, pre-send gate, automatic sending rules, offers and CRM sharing."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from outreach import gate, pace
from outreach import statuses as S
from outreach.blocks import enrich, signals, verify
from outreach.blocks.approve import next_email
from outreach.config import ROOT, load_config
from outreach.core import run_job
from outreach.integrations.ghl import GHL, GHLError
from outreach.render import body_only, load_template, render_step, sequence
from tests.test_pipeline import env  # noqa: F401  (fixture)

TUE_10AM_ET = datetime(2026, 12, 29, 15, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def no_checker_keys(monkeypatch):
    for k in verify.KEYS.values():
        monkeypatch.delenv(k, raising=False)


def add(repo, name="Acme", **kw):
    dom = name.lower().replace(" ", "") + ".com"
    return repo.insert_lead({"business_name": name, "email": f"ann@{dom}", "domain": dom, "status": S.APPROVED,
                             "segment": "agency", "fit_score": 85, "state": "FL", "email_check": "mx_ok",
                             "approved": True, "approved_by": "sheet_send", **kw})


def sending(cfg, provider, monkeypatch, open_now=True):
    cfg["blocks"]["send"]["provider"] = provider
    monkeypatch.setattr("outreach.blocks.send.in_window", lambda *a: open_now)


# ---- signals ----------------------------------------------------------------------------------------------
def test_signals_keep_proof_and_do_not_invent():
    lead = {"fit_score": 70, "signals": {"page_tags": {"meta_pixel": "fbq('init"}}, "research_text":
            "=== PAGE: https://x.com/become-an-agent\nFinal expense made simple. Leads provided. 1,200 licensed agents."}
    got = signals.scan(lead)
    keys = {f["key"]: f for f in got["found"]}
    assert set(keys) == {"gives_leads", "fex_focus", "team", "meta_pixel"}     # a URL is not a claim: no "recruiting"
    assert "Leads provided" in keys["gives_leads"]["proof"] and "1,200" in keys["team"]["label"]
    assert got["boost"] == signals.MAX_BOOST and got["priority"] == 95
    empty = signals.scan({"fit_score": 70, "research_text": ""})
    assert empty["found"] == [] and empty["priority"] == 70


def test_health_heavy_agency_goes_down():
    got = signals.scan({"fit_score": 70, "research_text": "Medicare plans. " * 15 + "Final expense."})
    assert got["priority"] == 65 and any(f["key"] == "health_heavy" for f in got["found"])


def test_signals_ignore_lookalikes_seen_on_real_sites():
    text = ("We're licensed, not a call center. After a career in sales. Broad nationwide networks. "
            "Shared with 5-10 other agents. 410 has amazing agents. Lifecare360 agents help. Smalltown, Tx 75999 903-555-5115\nProducts\nAgents\n"
            "4.8 from 300+ reviews Licensed agents")
    assert signals.scan({"fit_score": 60, "research_text": text})["found"] == []
    got = signals.scan({"fit_score": 60, "research_text": "We are not a carrier. Our call center has 80+ agents in 31 states"})
    assert {f["key"] for f in got["found"]} == {"phone_sales", "team", "multi_state"}


def test_page_tags():
    tags = signals.page_tags(["<script>fbq('init', '123');</script>", "gtag('config','AW-123456789')"])
    assert set(tags) == {"meta_pixel", "google_ads"} and signals.page_tags(["<p>we love facebook</p>"]) == {}


def test_signals_never_approve_and_scan_once(env):
    repo, cfg, c = env
    lid = add(repo, status=S.REVIEW, approved=False, approved_by=None, fit_score=70,
              research_text="Final expense. Join our team. Leads provided. Telesales.")
    out = run_job("s", cfg, repo, clients=c, only=["signals", "approve"])
    assert not out["errors"] and out["counts"]["signals"]["scanned"] == 1
    lead = repo.get_lead(lid)
    assert lead["status"] == S.REVIEW and lead["fit_score"] == 70 and signals.priority(lead) == 95
    row = c["sheets"].read("review")[0]
    assert row["Priority"] == "95" and "gives its agents leads" in row["Why This One"]
    assert "Are you guys buying FEX calls or leads?" in row["Email Text"] and 'Reply "no"' in row["Email Text"]
    assert run_job("s", cfg, repo, clients=c, only=["signals"])["counts"]["signals"]["scanned"] == 0


# ---- mailbox checks and the owner email finder -----------------------------------------------------------------
def test_checker_failure_never_leaks_the_key(monkeypatch):
    import requests
    monkeypatch.setenv("REOON_KEY", "SECRET123")

    def boom(url, params=None, timeout=None):
        raise requests.ConnectionError(f"{url}?key={params['key']}")
    monkeypatch.setattr(verify.requests, "get", boom)
    with pytest.raises(verify.CheckerError) as e:
        verify.reoon(None, {"email": "a@b.com"})
    assert "SECRET" not in str(e.value) and e.value.__suppress_context__


def test_verify_uses_checker_and_falls_back(env, monkeypatch):
    repo, cfg, c = env
    a, b = add(repo, "Good", status=S.ENRICHED), add(repo, "Gone", status=S.ENRICHED)
    monkeypatch.setenv("REOON_KEY", "k")
    monkeypatch.setitem(verify.PROVIDERS, "reoon", lambda ctx, l: "invalid" if "gone" in l["email"] else "valid")
    run_job("v", cfg, repo, clients=c, only=["verify"])
    assert repo.get_lead(a)["email_check"] == "valid" and repo.get_lead(b)["status"] == S.INVALID

    def down(ctx, l):
        raise verify.CheckerError("reoon: no result")
    monkeypatch.setitem(verify.PROVIDERS, "reoon", down)
    d = add(repo, "Later", status=S.ENRICHED)
    out = run_job("v", cfg, repo, clients=c, only=["verify"])
    assert repo.get_lead(d)["email_check"] == "mx_ok" and out["counts"]["verify"]["checker_down"] == 1


def test_owner_email_only_when_the_mailbox_is_confirmed(env, monkeypatch):
    repo, cfg, c = env
    kw = dict(status=S.QUALIFIED, email=None, contact_name="Maria Lopez", email_check=None)
    lid = add(repo, "Sunrise", **kw)
    run_job("e", cfg, repo, clients=c, only=["enrich"])
    assert repo.get_lead(lid)["status"] == S.NO_CONTACT                        # no checker key: never guesses

    monkeypatch.setenv("REOON_KEY", "k")
    asked = []

    def check(ctx, l):
        asked.append(l["email"])
        return "catch_all" if "catch" in l["email"] else ("valid" if l["email"].startswith("mlopez@") else "invalid")
    monkeypatch.setitem(verify.PROVIDERS, "reoon", check)
    catch = add(repo, "Catch", **kw)
    out = run_job("e", cfg, repo, clients=c, only=["enrich", "verify"])      # the parked lead gets its one retry
    lead = repo.get_lead(lid)
    assert not out["errors"] and lead["status"] == S.VERIFIED and lead["email"] == "mlopez@sunrise.com"
    assert repo.get_lead(catch)["status"] == S.NO_CONTACT                      # catch-all proves nothing
    n = len(asked)
    run_job("e", cfg, repo, clients=c, only=["enrich"])
    assert len(asked) == n                                                     # tried once, never again


def test_never_guesses_around_an_opt_out(env, monkeypatch):
    repo, cfg, c = env
    monkeypatch.setenv("REOON_KEY", "k")
    monkeypatch.setitem(verify.PROVIDERS, "reoon", lambda ctx, l: "valid")
    repo.suppress("info@sunrise.com", "email", "unsubscribe")
    lid = add(repo, "Sunrise", status=S.QUALIFIED, email=None, contact_name="Maria Lopez",
              signals={"site_emails": ["info@sunrise.com"]})
    run_job("e", cfg, repo, clients=c, only=["enrich"])
    assert repo.get_lead(lid)["status"] == S.NO_CONTACT


def test_formats_need_a_real_name_and_own_domain():
    f = lambda n, d: enrich.formats({"contact_name": n, "domain": d, "business_name": "X"})   # noqa: E731
    assert f("Maria Lopez", "x.com") == ["maria@x.com", "mlopez@x.com", "maria.lopez@x.com"]
    assert f("Maria", "x.com") == [] and f("Sales Team", "x.com") == [] and f("Maria Lopez", "facebook.com") == []


# ---- gate -------------------------------------------------------------------------------------------------
def test_every_live_template_passes_the_gate(env):
    repo, cfg, c = env
    for seg, s in cfg["segments"].items():
        for steps in [s["sequence"], *(s.get("offers") or {}).values()]:
            for step in steps:
                lead = {"segment": seg, "email": "ann@acme.com", "contact_name": "Ann Lee", "business_name": "Acme"}
                subject, text = render_step(lead, cfg, step["template"])
                got = gate.issues(lead, subject or "Re: x", body_only(lead, cfg, step["template"]), text, step["step"],
                                  cfg["owner"]["approved_claims"])
                assert got == [], (step["template"], got)


def test_gate_catches_bad_emails():
    ok = 'Hi\n\n1505 Brentwood Dr, Kissimmee, FL 34746\nNot relevant? Reply "no" and I won\'t follow up.'
    lead = {"email": "a@b.com"}
    assert gate.issues(lead, "hi", "Hi", ok, 1) == []
    for subject, body, step, word in [("hi", "We guarantee it", 1, "banned"), ("hi", "{{name}}", 1, None), ("re: hi", "Hi", 1, "reply"),
                                      ("hi", "a.com and b.com/x", 1, "link"), ("hi", "x " * 126, 1, "words"), ("", "Hi", 2, "empty")]:
        got = gate.issues(lead, subject, body, ok + ("{{name}}" if "{{" in body else ""), step)
        assert got and (word is None or word in " ".join(got)), (subject, body, got)
    assert gate.issues({"email": "a@b.com", "email_check": "invalid"}, "hi", "Hi", ok, 1)
    assert "missing opt-out line" in gate.issues(lead, "hi", "Hi", "Hi FL 34746", 1)


def test_gate_block_goes_to_review_not_to_gmail(env):
    repo, cfg, c = env
    lid = add(repo, email_check="invalid")
    out = run_job("d", cfg, repo, clients=c, only=["send"])
    assert out["counts"]["send"]["gate_blocked"] == 1 and not c["gmail"].drafts
    assert repo.get_lead(lid)["status"] == S.REVIEW and "invalid" in repo.get_lead(lid)["qa_result"]


# ---- automatic sending ----------------------------------------------------------------------------------------
def test_default_still_only_drafts(env):
    repo, cfg, c = env
    assert cfg["blocks"]["send"]["provider"] == "gmail_drafts"
    add(repo)
    run_job("d", cfg, repo, clients=c, only=["send"])
    assert len(c["gmail"].drafts) == 1 and c["gmail"].sent_direct == []


def test_approved_mode_sends_only_what_pablo_approved_under_it(env, monkeypatch):
    repo, cfg, c = env
    sending(cfg, "gmail_approved", monkeypatch)
    add(repo, "Byhand")
    add(repo, "Byscore", approved_by="auto")
    add(repo, "Earlier", approved_by="sheet")          # approved back when approving only made a draft
    out = run_job("d", cfg, repo, clients=c, only=["send"])
    assert not out["errors"], out["errors"]
    assert [m["to"] for m in c["gmail"].sent_direct] == ["ann@byhand.com"] and len(c["gmail"].drafts) == 2


def test_sheet_approval_is_marked_only_in_approved_mode(env, monkeypatch):
    repo, cfg, c = env
    for provider, mark in (("gmail_drafts", "sheet"), ("gmail_approved", "sheet_send")):
        cfg["blocks"]["send"]["provider"] = provider
        lid = add(repo, mark.replace("_", ""), status=S.REVIEW, approved=False, approved_by=None)
        run_job("a", cfg, repo, clients=c, only=["approve"])
        c["sheets"].set_cells("review", 2, {"Decision": "approve"})
        run_job("a", cfg, repo, clients=c, only=["approve"])
        assert repo.get_lead(lid)["approved_by"] == mark


def test_auto_send_threads_follow_ups_and_stops_on_reply(env, monkeypatch):
    repo, cfg, c = env
    sending(cfg, "gmail_auto", monkeypatch)
    lid = add(repo)
    run_job("d", cfg, repo, clients=c, only=["send"])
    lead = repo.get_lead(lid)
    assert lead["status"] == S.SENT and lead["last_rfc_id"] and lead["data"]["offer"] == "calls"
    due = "update outreach.leads set next_action_at = now() - interval '1 minute' where id = %s"
    repo.conn.execute(due, (lid,))
    run_job("d", cfg, repo, clients=c, only=["send"])
    assert repo.get_lead(lid)["emails_sent"] == 2 and c["gmail"].sent_direct[1]["subject"] == "Re: fex calls or leads?"
    c["gmail"].inbound("ann@acme.com", "Re: fex calls or leads?", "yes", lead["gmail_thread_id"])
    repo.conn.execute(due, (lid,))
    run_job("d", cfg, repo, clients=c, only=["send"])            # replies block has not run: still no third email
    assert len(c["gmail"].sent_direct) == 2


def test_crash_while_sending_never_sends_twice(env, monkeypatch):
    repo, cfg, c = env
    sending(cfg, "gmail_auto", monkeypatch)
    lid = add(repo)
    real, calls = c["gmail"].send, []

    def cut(*a, **k):
        calls.append(1)
        real(*a, **k)
        raise ConnectionError("cut after Gmail accepted it")
    monkeypatch.setattr(c["gmail"], "send", cut)
    run_job("d", cfg, repo, clients=c, only=["send"])
    run_job("d", cfg, repo, clients=c, only=["send"])
    assert len(calls) == 1 and repo.get_lead(lid)["status"] == S.REVIEW
    assert "check Gmail Sent" in repo.get_lead(lid)["qa_result"]


def test_office_hours_are_the_recipients():
    ny = "America/New_York"
    assert pace.in_window({"state": "FL"}, ny, [9, 17], TUE_10AM_ET)
    assert pace.in_window({"state": "TX"}, ny, [9, 17], TUE_10AM_ET)          # 9am in Texas
    assert not pace.in_window({"state": "CA"}, ny, [9, 17], TUE_10AM_ET)      # 7am in California
    assert pace.in_window({"state": None}, ny, [9, 17], TUE_10AM_ET)
    assert not pace.in_window({"state": "FL"}, ny, [9, 17], TUE_10AM_ET - timedelta(days=2))   # Sunday
    assert len(pace.STATE_ZONE) == 51


def test_closed_window_waits(env, monkeypatch):
    repo, cfg, c = env
    sending(cfg, "gmail_auto", monkeypatch, open_now=False)
    lid = add(repo)
    out = run_job("d", cfg, repo, clients=c, only=["send"])
    assert out["counts"]["send"]["waiting"] == 1 and repo.get_lead(lid)["status"] == S.APPROVED


def test_warmup_and_bounce_brake(env, monkeypatch):
    repo, cfg, c = env
    sending(cfg, "gmail_auto", monkeypatch)
    cfg["blocks"]["send"]["ramp"] = [2, 4]
    for i in range(6):
        add(repo, f"Co{i}")
    run_job("d", cfg, repo, clients=c, only=["send"])
    assert len(c["gmail"].sent_direct) == 2                                      # week 1
    lid = add(repo, "Old", status=S.COMPLETED)
    repo.conn.execute("insert into outreach.events (at, lead_id, block, type) select now() - interval '10 days', %s, 'send',"
                      " 'email_sent_auto' from generate_series(1,5)", (lid,))
    assert pace.ramped_cap(repo, 20, [2, 4]) == 4
    assert pace.bounce_brake(repo, 5) is None
    for _ in range(3):
        repo.event(lid, None, "replies", "bounced")
    assert "bounced" in pace.bounce_brake(repo, 5)
    out = run_job("d", cfg, repo, clients=c, only=["send"])
    assert out["counts"]["send"]["auto_sending_stopped"] and len(c["gmail"].sent_direct) == 2


def test_deleted_follow_up_is_not_restarted_at_email_one(env):
    repo, cfg, c = env
    lid = add(repo, step=2, emails_sent=1, gmail_thread_id="t9", first_subject="fex calls or leads?")
    run_job("d", cfg, repo, clients=c, only=["send"])
    lead = repo.get_lead(lid)
    assert lead["step"] == 2 and "Following up" in c["gmail"].drafts[lead["draft_id"]]["_body"]


# ---- offers -----------------------------------------------------------------------------------------------
def test_offer_switch_keeps_threads_consistent(env):
    repo, cfg, c = env
    lid = add(repo)
    run_job("d", cfg, repo, clients=c, only=["send"])
    cfg["segments"]["agency"]["offer"] = "system"
    lead = repo.get_lead(lid)
    assert "/v3/" in sequence(cfg, "agency", lead)[1]["template"]                 # started on calls, stays on calls
    assert "/v3/" in sequence(cfg, "agency", {"step": 1, "data": {}})[1]["template"]   # leads from before this option
    new = repo.get_lead(add(repo, "Newco"))
    assert "90 fex policies in 90 days" in next_email(new, cfg) and "/v3/" in sequence(cfg, "buyer", {})[0]["template"]
    cfg["segments"]["agency"]["offer"] = "typo"
    with pytest.raises(ValueError):
        sequence(cfg, "agency", {})


def test_system_copy_follows_the_house_rules():
    paths = sorted((ROOT / "templates/agency/system").glob("*.md"))
    assert len(paths) == 3
    for p in paths:
        subject, body = load_template(str(p.relative_to(ROOT / "templates")))
        assert len(body.split()) <= 120 and body.count("?") <= 2 and "!" not in body
        assert subject is None or (subject == subject.lower() and len(subject) <= 30)
        assert "publisher" not in body.lower() and "sold" not in body.lower()      # they would ask to buy calls instead
        assert "$1" not in body and "$3" not in body and "unlimited" not in body


def test_only_the_exact_guarantee_passes(env):
    repo, cfg, c = env
    lead, claims = {"email": "a@b.com"}, cfg["owner"]["approved_claims"]
    foot = '\nKissimmee, FL 34746\nReply "no"'
    assert gate.issues(lead, "hi", claims[0], foot, 1, claims) == []
    for other in ("We guarantee 100 policies", "It's guaranteed to generate 90 FEX policies in the next 90 days.", claims[0] + " Guaranteed."):
        assert any("banned" in i for i in gate.issues(lead, "hi", other, foot, 1, claims))


def test_live_config_drafts_the_system_offer_to_agencies_and_calls_to_buyers(env):
    repo, _, c = env
    cfg = load_config()                                                          # the real pipeline.yaml
    a, b = add(repo, "Ag"), add(repo, "Buy", segment="buyer")
    old = add(repo, "Old", status=S.SENT, step=1, emails_sent=1, gmail_thread_id="t1", first_subject="fex calls or leads?",
              next_action_at=datetime.now(timezone.utc) - timedelta(days=1))
    out = run_job("d", cfg, repo, clients=c, only=["send"])
    assert not out["errors"] and out["counts"]["send"]["drafted"] == 3
    body = lambda lid: c["gmail"].drafts[repo.get_lead(lid)["draft_id"]]["_body"]   # noqa: E731
    assert "scale your agency to 8 figures, or you don't pay." in body(a)
    assert "buying FEX calls or leads" in body(b) and "small test split" in body(old)
    assert repo.get_lead(a)["data"]["offer"] == "system"


def test_private_context_never_prints_in_github(env, monkeypatch, capsys):
    from outreach import __main__ as m
    repo, cfg, c = env
    repo.conn.execute("insert into outreach.context (key, title, body) values ('offer-system', 'Offer', 'secret terms')")
    monkeypatch.setattr(m, "_repo", lambda: repo)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    m.cmd_context("offer-system")
    assert "secret terms" in capsys.readouterr().out
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    with pytest.raises(SystemExit):
        m.cmd_context("offer-system")
    assert "secret" not in capsys.readouterr().out


# ---- CRM ----------------------------------------------------------------------------------------------------
def test_ghl_reuses_the_existing_opportunity(monkeypatch):
    g = GHL("t", "loc")

    def dup(*a, **k):
        raise GHLError("400", {"code": "OPPORTUNITY_NO_DUPLICATE", "meta": {"existingId": "opp1"}})
    monkeypatch.setattr(g, "_call", dup)
    assert g.create_opportunity("c", "n", "p", "s") == "opp1"

    def other(*a, **k):
        raise GHLError("401", {"message": "bad token"})
    monkeypatch.setattr(g, "_call", other)
    with pytest.raises(GHLError):
        g.create_opportunity("c", "n", "p", "s")


def test_shared_opportunity_never_moves_back(env):
    repo, cfg, c = env
    ghl = c["ghl"]
    oid = ghl.create_opportunity("c1", "Acme", "p1", "s_c")
    add(repo, "Acme", status=S.SENT, ghl_opportunity_id=oid, ghl_synced_status=S.SENT)
    two = repo.insert_lead({"business_name": "Acme", "email": "bob@acme.com", "status": S.REVIEW, "segment": "agency"})
    ghl.create_opportunity = lambda *a: oid
    out = run_job("c", cfg, repo, clients=c, only=["crm"])
    assert not out["errors"] and repo.get_lead(two)["ghl_opportunity_id"] == oid
    assert ghl.opps[oid] == {"contact": "c1", "stage": "s_c", "status": "open"}


def test_extra_contact_never_gets_the_owners_name(env):
    repo, cfg, c = env
    lid = add(repo, "Sunrise", email="bob@sunrise.com", status=S.ENRICHED, data={"contact": True}, city="Tampa",
              research_text="Dan Reyes, Owner. We sell final expense.")
    own = add(repo, "Moonrise", status=S.ENRICHED, city="Tampa", research_text="Dan Reyes, Owner. We sell final expense.")
    run_job("o", cfg, repo, clients=c, only=["owner"])
    assert repo.get_lead(lid)["contact_name"] is None and repo.get_lead(own)["contact_name"] == "Dan Reyes"


def test_today_runs(env, monkeypatch, capsys):
    from outreach import __main__ as m
    repo, cfg, c = env
    add(repo, status=S.REVIEW, research_text="Leads provided")
    run_job("s", cfg, repo, clients=c, only=["signals"])
    monkeypatch.setattr(m, "_repo", lambda: repo)
    m.cmd_today()
    out = capsys.readouterr().out
    assert "Leads to approve or drop in Review: 1" in out and "gives its agents leads" in out


def test_greeting_skips_the_name_when_the_address_is_someone_elses():
    from outreach.render import greeting
    g = lambda email, kind="person": greeting({"contact_name": "Maria Lopez", "email": email, "email_type": kind})   # noqa: E731
    assert g("bob@x.com") == "Hey!" and g("maria@x.com") == g("mlopez@x.com") == g("info@x.com", "generic") == "Hey Maria,"
