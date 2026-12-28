"""Every template of core/execution/languages.py on the real runner and its real image.

Needs Docker (skipped without it; fails when CI=true). An image that is not there yet is built from
runner/images (the first build downloads the toolchain).
"""

from __future__ import annotations

import subprocess

import pytest

from agents.run_agent import RunAgent
from core.execution import languages, templates
from core.execution.manifest import parse_manifest
from core.execution.runner_client import RemoteRunner
from tests.integration.test_runner_client_real import RUNNER_DIR, runner_service  # noqa: F401  (fixture)
from tests.pipeline_harness import make_task

NAMES = list(languages.LANGUAGE_TEMPLATES)


@pytest.fixture(scope="module")
def run(runner_service, tmp_path_factory):  # noqa: F811
    import docker

    client = docker.from_env()
    url, token_file = runner_service

    def _run(name: str, manifest_text: str):
        image = templates.get_template(name).image
        if image.startswith("ala-sandbox-"):
            try:
                client.images.get(image)
            except docker.errors.ImageNotFound:
                folder = RUNNER_DIR / "images" / image.split(":")[0].removeprefix("ala-sandbox-")
                subprocess.run(["docker", "build", "-t", image, str(folder)], check=True, capture_output=True)
        settings = templates.get_template(name).model_copy(update={"enabled": True})
        project = tmp_path_factory.mktemp(name)
        agent = RunAgent("runner", settings, RemoteRunner(url, token_file), projects_dir=project)
        return agent.run(make_task(), {"manifest": parse_manifest([manifest_text])}, project_path=project)

    return _run


@pytest.mark.parametrize("name", NAMES)
def test_the_mock_files_pass_offline(run, name):
    res = run(name, templates.mock_manifest(name))
    assert res.success and res.meta["passed"] is True, res.meta["feedback"]
    assert all(c["exit_code"] == 0 for c in res.meta["commands"]), res.meta["report_full"]


@pytest.mark.parametrize("name", NAMES)
def test_broken_source_fails_and_names_the_problem(run, name):
    res = run(name, templates.mock_manifest(name, broken=True))
    assert res.success and res.meta["passed"] is False
    assert "exclamation" in res.meta["feedback"], res.meta["feedback"]


@pytest.mark.parametrize("name", NAMES)
def test_a_failing_test_is_reported(run, name):
    text = templates.mock_manifest(name)
    source, files = languages.MOCK_FILES[name]
    expected = next(b.split('"Hello, ')[1].split('"')[0] for p, (_, b) in files.items()
                    if "test" in p.lower() and '"Hello, ' in b)
    res = run(name, text.replace(f'"Hello, {expected}"', f'"Bye, {expected}"'))
    assert res.success and res.meta["passed"] is False
    assert "Bye, " in res.meta["feedback"], res.meta["feedback"]


@pytest.mark.parametrize("name", NAMES)
def test_a_project_without_tests_does_not_pass_where_the_tool_can_tell(run, name):
    if name == "rust":
        pytest.skip("cargo test reports 0 tests as a success, like go test")
    _, files = languages.MOCK_FILES[name]
    kept = "".join(f"```{lang} path={p}\n{b}```\n" for p, (lang, b) in files.items() if "test" not in p.lower())
    if name == "cpp":
        kept = kept.replace("add_executable(hello_test hello_test.cpp)\n", "").replace(
            "target_link_libraries(hello_test hello GTest::gtest_main)\n", "").replace(
            "gtest_discover_tests(hello_test)\n", "")
    res = run(name, kept)
    assert res.success and res.meta["passed"] is False, res.meta["report_full"]
