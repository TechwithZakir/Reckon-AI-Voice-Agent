import yaml
from pathlib import Path


from tools.sip_setup import AGENT_NAME, build_requests, describe

CFG = yaml.safe_load((Path(__file__).resolve().parents[2] / "config" / "demo-co.yaml").read_text(encoding="utf-8"))["sip"]


def test_requests_are_valid_livekit_messages_in_creation_order():
    reqs = build_requests(CFG, {"LOCAL_SIP_USER": "u1", "LOCAL_SIP_PASS": "p1", "TWILIO_SIP_USER": "u2", "TWILIO_SIP_PASS": "p2"})
    assert [m for _, m, _ in reqs] == ["create_sip_inbound_trunk", "create_sip_dispatch_rule", "create_sip_outbound_trunk", "create_sip_outbound_trunk"]
    rule = reqs[1][2].dispatch_rule
    assert rule.rule.dispatch_rule_individual.room_prefix == "in-"
    assert [a.agent_name for a in rule.room_config.agents] == [AGENT_NAME]  # every inbound room gets the agent
    local = reqs[2][2].trunk
    assert local.address.startswith("sip.local-carrier") and local.auth_username == "u1" and local.auth_password == "p1"


def test_passwords_come_from_env_and_are_never_printed():
    reqs = build_requests(CFG, {"LOCAL_SIP_USER": "u1", "LOCAL_SIP_PASS": "hunter2"})
    assert "hunter2" not in str([describe(r) for _, _, r in reqs])
    assert build_requests(CFG, {})[2][2].trunk.auth_password == ""  # missing env means no password, not a crash


def test_dispatch_agent_name_matches_the_worker_and_the_dialer():
    import re
    main = (Path(__file__).resolve().parents[2] / "agent" / "main.py").read_text(encoding="utf-8")
    assert f'agent_name="{AGENT_NAME}"' in main and re.search(r'agent_name: str = "voice-agent"', (Path(__file__).resolve().parents[2] / "agent" / "dialer.py").read_text(encoding="utf-8"))
