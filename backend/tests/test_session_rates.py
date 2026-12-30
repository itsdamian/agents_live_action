"""The rates the gateway gets come from the one price table; checked against the paid trial's real usage."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from core.llm_selection import MODEL_LABELS
from core.usage_tracker import estimate_cost, session_rates

GATEWAY = Path(__file__).resolve().parents[2] / "gateway"


@pytest.mark.parametrize("model", [m for m in MODEL_LABELS if m.startswith("claude-")])
def test_every_model_of_the_menu_has_rates(model):
    rates = session_rates(model)
    assert (1_000 * rates["input"] + 1_000 * rates["output"]) / 1e6 == pytest.approx(estimate_cost("anthropic", model, 1_000, 1_000))
    assert 0 < rates["cache_read"] < rates["input"] < rates["cache_write_5m"] < rates["cache_write_1h"]


@pytest.mark.skipif(not GATEWAY.exists(), reason="the backend image does not hold the gateway")
def test_the_trials_real_usage_costs_what_the_cli_reported():
    spec = importlib.util.spec_from_file_location("gateway_ledger", GATEWAY / "ledger.py")
    ledger = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[spec.name] = ledger  # dataclasses look their module up
    spec.loader.exec_module(ledger)
    for run in json.loads((GATEWAY / "tests" / "trial_usage.json").read_text()):
        cost = sum(ledger.cost_of(ledger.counts_of(r["usage"]), session_rates(r["model"])) for r in run["requests"])
        assert cost == pytest.approx(run["cli_cost"], abs=1e-4), run["trial"]
