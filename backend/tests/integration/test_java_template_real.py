"""The Java template on the real runner and the real ala-sandbox-java image (execution-station Task 17).

Needs Docker (skipped without it; fails when CI=true). The image is built from
runner/images/java if it is not there yet (first build downloads Maven plugins: a few minutes).
"""

from __future__ import annotations

import subprocess

import pytest

from agents.run_agent import RunAgent
from core.execution import templates
from core.execution.manifest import parse_manifest
from core.execution.runner_client import RemoteRunner
from tests.integration.test_runner_client_real import RUNNER_DIR, runner_service  # noqa: F401  (fixture)
from tests.pipeline_harness import make_task

IMAGE_DIR = RUNNER_DIR / "images" / "java"


@pytest.fixture(scope="module")
def java_image(runner_service):  # noqa: F811
    import docker

    client = docker.from_env()
    try:
        client.images.get(templates.JAVA_IMAGE)
    except docker.errors.ImageNotFound:
        subprocess.run(["docker", "build", "-t", templates.JAVA_IMAGE, str(IMAGE_DIR)], check=True, capture_output=True)
    return templates.JAVA_IMAGE


def agent(runner_service, project) -> RunAgent:  # noqa: F811
    url, token_file = runner_service
    settings = templates.get_template("java").model_copy(update={"enabled": True})
    return RunAgent("runner", settings, RemoteRunner(url, token_file), projects_dir=project)


def run(runner_service, tmp_path, manifest_text):  # noqa: F811
    manifest = parse_manifest([manifest_text])
    return agent(runner_service, tmp_path).run(make_task(), {"manifest": manifest}, project_path=tmp_path)


def test_mock_manifest_compiles_and_tests_offline(java_image, runner_service, tmp_path):  # noqa: F811
    res = run(runner_service, tmp_path, templates.mock_manifest("java"))
    assert res.success and res.meta["passed"] is True, res.meta["feedback"]
    cmds = res.meta["commands"]
    assert [c["argv"][-1] for c in cmds] == ["compile", "test"] and all(c["exit_code"] == 0 for c in cmds)
    # no console-library stack trace in a passing report (the reason /tmp is exec)
    assert "UnsatisfiedLinkError" not in res.meta["report_full"] and "jansi" not in res.meta["report_full"]


def test_broken_manifest_fails_compile_with_javac_message(java_image, runner_service, tmp_path):  # noqa: F811
    res = run(runner_service, tmp_path, templates.mock_manifest("java", broken=True))
    assert res.success and res.meta["passed"] is False
    assert "exclamation" in res.meta["feedback"] and "mvn -o -q -B compile" in res.meta["feedback"]


def test_failing_test_is_reported(java_image, runner_service, tmp_path):  # noqa: F811
    text = templates.mock_manifest("java").replace('"Hello, Java!"', '"Bye, Java!"')
    res = run(runner_service, tmp_path, text)
    assert res.meta["passed"] is False
    assert "mvn -o -q -B test" in res.meta["feedback"] and "greets" in res.meta["feedback"]


def test_dependency_outside_the_warm_list_fails_with_an_offline_error(java_image, runner_service, tmp_path):  # noqa: F811
    text = templates.mock_manifest("java").replace(
        "</dependencies>",
        "<dependency><groupId>com.google.guava</groupId><artifactId>guava</artifactId>"
        "<version>33.0.0-jre</version></dependency></dependencies>",
    )
    res = run(runner_service, tmp_path, text)
    assert res.success and res.meta["passed"] is False
    assert "offline mode" in res.meta["feedback"] and "guava" in res.meta["feedback"]
