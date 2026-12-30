"""AC9/AC10 — compose wiring: only the runner touches Docker, nothing is on by default.

Pure YAML checks (no Docker needed). `docker compose config` is also run when the CLI exists.
"""
import copy
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "docker-compose.yml"
RUNNER = ROOT / "compose.runner.yml"
SOCK = "docker.sock"


def load(path):
    return yaml.safe_load(path.read_text())


def merge(base, over):
    """Compose-style merge of the parts we use: mappings merge, lists append."""
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = merge(out[k], v)
        elif isinstance(v, list) and isinstance(out.get(k), list):
            out[k] = out[k] + v
        else:
            out[k] = copy.deepcopy(v)
    return out


@pytest.fixture(scope="module")
def base():
    return load(BASE)


@pytest.fixture(scope="module")
def merged(base):
    return merge(base, load(RUNNER))


def mounts_socket(svc):
    return any(SOCK in str(v) for v in svc.get("volumes", []))


# ---- AC10: not enabled by default -------------------------------------------
def test_base_compose_has_no_runner_and_no_docker_access(base):
    assert set(base["services"]) == {"postgres", "backend", "frontend"}
    assert not any(mounts_socket(s) for s in base["services"].values())
    assert "runner-secret" not in (base.get("volumes") or {})


def test_base_compose_does_not_enable_the_runner_by_default(base):
    env = base["services"]["backend"]["environment"]
    assert not any("RUNNER_MODE" in e for e in env)  # code default is "off"


def test_runner_file_is_not_an_auto_loaded_override():
    assert RUNNER.name != "docker-compose.override.yml"
    assert not (ROOT / "docker-compose.override.yml").exists()


# ---- AC9: the backend has no Docker access; only the runner does -------------
def test_only_the_runner_mounts_the_docker_socket(merged):
    holders = [n for n, s in merged["services"].items() if mounts_socket(s)]
    assert holders == ["runner"]


@pytest.mark.parametrize("service", ["backend", "frontend", "postgres"])
def test_other_services_have_no_docker_related_privileges(merged, service):
    svc = merged["services"][service]
    assert not mounts_socket(svc)
    assert not svc.get("privileged")
    assert not svc.get("cap_add")
    assert svc.get("network_mode") not in ("host",)
    assert svc.get("pid") != "host"
    assert not svc.get("devices")
    assert not any(str(v).startswith(("/:", "/var/run", "/run")) for v in svc.get("volumes", [])
                   if "runner-secret" not in str(v))


def test_runner_publishes_no_ports_and_has_no_privileged_flags(merged):
    r = merged["services"]["runner"]
    assert "ports" not in r and "expose" not in r
    assert not r.get("privileged") and not r.get("cap_add")
    assert r.get("network_mode") is None


def test_runner_gets_no_env_file_and_no_project_or_secret_mounts(merged):
    r = merged["services"]["runner"]
    assert "env_file" not in r  # never reads the user's .env (API keys)
    vols = [str(v) for v in r["volumes"]]
    assert len(vols) == 2 and any(SOCK in v for v in vols) and any(v.startswith("runner-secret:") for v in vols)
    assert not any("projects" in v or ".env" in v for v in vols)
    assert not any("KEY" in e or "TOKEN" in e or "SECRET" in e for e in r["environment"])


def test_backend_gets_the_token_read_only_and_remote_mode(merged):
    b = merged["services"]["backend"]
    assert "runner-secret:/run/runner-secret:ro" in b["volumes"]
    env = " ".join(b["environment"])
    assert "RUNNER_MODE=remote" in env and "RUNNER_URL=http://runner:8000" in env
    assert b["depends_on"]["runner"]["condition"] == "service_healthy"


def test_runner_sits_on_its_own_network_shared_only_with_the_backend(merged):
    members = {n for n, s in merged["services"].items() if "runner-net" in (s.get("networks") or [])}
    assert members == {"runner", "backend"}
    assert "runner-net" in merged["networks"]
    assert merged["services"]["runner"]["networks"] == ["runner-net"]  # not on the default network


def test_runner_has_a_healthcheck_that_uses_the_token_and_requires_docker(merged):
    test = merged["services"]["runner"]["healthcheck"]["test"]
    cmd = " ".join(test)
    assert "/run/runner-secret/token" in cmd and "Bearer" in cmd and "['docker']" in cmd


# ---- the files are valid compose ---------------------------------------------
@pytest.mark.skipif(shutil.which("docker") is None, reason="docker CLI not installed")
def test_docker_compose_config_accepts_both_setups():
    for files in ([BASE], [BASE, RUNNER]):
        args = ["docker", "compose"] + [x for f in files for x in ("-f", str(f))] + ["config", "-q"]
        r = subprocess.run(args, capture_output=True, text=True, cwd=ROOT)
        if "docker compose" in r.stderr and "not a docker command" in r.stderr:
            pytest.skip("docker compose plugin not installed")
        assert r.returncode == 0, r.stderr


# ---- the image only contains the service --------------------------------------
def test_runner_image_copies_only_service_files_and_runs_the_factory():
    text = (ROOT / "runner" / "Dockerfile").read_text()
    assert "COPY . " not in text and "COPY .. " not in text
    for name in ("app.py", "auth.py", "sandbox.py", "workspaces.py"):
        assert (ROOT / "runner" / name).exists() and name in text
    assert "--factory" in text and "app:get_app" in text
    ignore = (ROOT / "runner" / ".dockerignore").read_text()
    assert "tests/" in ignore and ".env" in ignore


# ---- the gateway of the session lines --------------------------------------------
def test_only_the_gateway_gets_the_key_for_sessions_and_it_is_closed(merged):
    gateway, runner = merged["services"]["gateway"], merged["services"]["runner"]
    assert any(e.startswith("ANTHROPIC_API_KEY=") for e in gateway["environment"])
    assert not any("API_KEY" in e for e in runner["environment"]) and "env_file" not in gateway
    assert "ports" not in gateway and gateway["read_only"] and gateway["cap_drop"] == ["ALL"]
    assert gateway["networks"] == ["gateway-net"] and "gateway-net" not in runner["networks"]
    # The runner looks for the gateway of its own installation.
    assert f"RUNNER_SPACE={gateway['labels']['ala.gateway']}" in runner["environment"]


def test_the_cli_image_is_the_one_the_runner_asks_for(merged):
    from sessions import CLAUDE_IMAGE

    assert merged["services"]["claude-cli"]["image"] == CLAUDE_IMAGE
    version = CLAUDE_IMAGE.split(":")[1].rsplit("-", 1)[0]
    assert f"claude-code@{version}" in (ROOT / "runner/images/claude-cli/Dockerfile").read_text()
