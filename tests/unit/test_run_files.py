"""The files a person uses to run the project must stay valid: the example config loads, and the example environment names real settings."""
import re
from pathlib import Path

from agent.config import load_config

ROOT = Path(__file__).resolve().parents[2]


def test_the_production_example_loads_and_is_safe_by_default():
    cfg = load_config(str(ROOT / "config" / "prod.example.yaml"))
    assert cfg["crm"]["adapter"] == "builtin_pg" and cfg["data"]["source"] == "postgres"
    assert cfg["auth"]["mode"] == "oidc" and cfg["sync"]["enabled"] is False
    assert cfg["kill_switch"]["if_unreadable"] == "handoff" and cfg["dialer"]["trunks"] == {}
    assert "demo" not in str(cfg).lower()  # nothing inherited from the demo


def test_the_production_example_is_not_a_demo_config_in_disguise():
    text = (ROOT / "config" / "prod.example.yaml").read_text(encoding="utf-8")
    assert "extends" not in re.sub(r"#.*", "", text) and "ST_replace_me" not in text


def test_the_example_environment_has_no_real_secret_values():
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            v = v.split("#")[0].strip()
            assert not re.search(r"(KEY|SECRET|TOKEN|PASSWORD)", k) or v in ("", "dev:admin"), k
            assert "@" not in v or "user:password" in v, k
