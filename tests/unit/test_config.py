from pathlib import Path

import pytest
import yaml

from agent.config import load_config

ROOT = Path(__file__).resolve().parents[2]


def write(tmp_path, name, data):
    p = tmp_path / name
    p.write_text(yaml.safe_dump(data), encoding="utf-8")
    return p


def test_a_file_extends_another_and_dicts_merge_while_everything_else_is_replaced(tmp_path):
    write(tmp_path, "base.yaml", {"crm": {"adapter": "memory", "timeout_ms": 2000}, "languages": ["bn-BD", "en"], "kb": {"min_coverage": 0.6}})
    child = write(tmp_path, "child.yaml", {"extends": "base.yaml", "crm": {"adapter": "builtin_pg"}, "languages": ["en"]})
    cfg = load_config(child)
    assert cfg["crm"] == {"adapter": "builtin_pg", "timeout_ms": 2000} and cfg["languages"] == ["en"] and cfg["kb"] == {"min_coverage": 0.6} and "extends" not in cfg


def test_chains_work_and_circles_and_runaway_depth_are_refused(tmp_path):
    write(tmp_path, "a.yaml", {"x": 1, "y": 1})
    write(tmp_path, "b.yaml", {"extends": "a.yaml", "y": 2})
    assert load_config(write(tmp_path, "c.yaml", {"extends": "b.yaml", "z": 3})) == {"x": 1, "y": 2, "z": 3}
    write(tmp_path, "p.yaml", {"extends": "q.yaml"})
    write(tmp_path, "q.yaml", {"extends": "p.yaml"})
    with pytest.raises(ValueError, match="circle"):
        load_config(tmp_path / "p.yaml")
    for i in range(7):
        write(tmp_path, f"d{i}.yaml", {"extends": f"d{i + 1}.yaml"})
    write(tmp_path, "d7.yaml", {})
    with pytest.raises(ValueError, match="levels"):
        load_config(tmp_path / "d0.yaml")


def test_the_environment_variable_picks_the_file_and_the_shipped_overlay_turns_postgres_on(monkeypatch):
    monkeypatch.setenv("TENANT_CONFIG", str(ROOT / "config" / "local-postgres.yaml"))
    cfg = load_config()
    assert cfg["crm"]["adapter"] == "builtin_pg" and cfg["data"]["source"] == "postgres" and cfg["crm"]["timeout_ms"] == 2000  # the rest comes from the demo config
    assert cfg["sync"]["enabled"] is False and cfg["auth"]["mode"] == "static"  # and nothing external is switched on by it
