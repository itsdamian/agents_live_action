"""Java template, Mock Java manifest and template hints (execution-station Task 17; no Docker)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from agents.base_agent import file_manifest_note
from core.execution import templates
from core.execution.manifest import parse_manifest
from core.execution.settings import parse_execution_settings

REPO = Path(__file__).resolve().parents[2]


def test_java_template_passes_its_own_validation():
    s = templates.get_template("java")
    assert (s.template, s.image) == ("java", "ala-sandbox-java:21-1")
    assert [c.argv for c in s.commands] == [["mvn", "-o", "-q", "-B", "compile"], ["mvn", "-o", "-q", "-B", "test"]]
    assert "target" in s.exclude and all(c.required for c in s.commands)
    raw = s.model_dump()
    raw["enabled"] = True
    assert templates.validate_project_execution(raw).enabled is True
    assert "java" in templates.template_names() and templates.JAVA_IMAGE in templates.image_allowlist()


def test_both_templates_listed_and_independent():
    assert [t["name"] for t in templates.list_templates()][:2] == ["go", "java"]
    assert templates.get_template("java").env == {"HOME": "/tmp"}


def test_mock_java_manifest_parses_and_matches_the_warm_junit_version():
    m = parse_manifest([templates.mock_manifest("java")])
    assert set(m.files) == {"pom.xml", "src/main/java/hello/Hello.java", "src/test/java/hello/HelloTest.java"}
    assert not m.rejected
    assert f"<version>{templates.JUNIT_VERSION}</version>" in m.files["pom.xml"]
    warm = (REPO / "runner/images/java/warmup/pom.xml").read_text()
    assert f"<version>{templates.JUNIT_VERSION}</version>" in warm  # prewarmed = the version the mock asks for
    assert "exclamation" not in m.files["src/main/java/hello/Hello.java"]


def test_broken_java_manifest_differs_only_in_the_source():
    ok = parse_manifest([templates.mock_manifest("java")]).files
    bad = parse_manifest([templates.mock_manifest("java", broken=True)]).files
    assert ok["pom.xml"] == bad["pom.xml"] and ok["src/test/java/hello/HelloTest.java"] == bad["src/test/java/hello/HelloTest.java"]
    assert "exclamation" in bad["src/main/java/hello/Hello.java"]


def test_runner_allowlist_and_compose_build_the_java_image():
    app = (REPO / "runner/app.py").read_text()
    block = re.search(r"BUILTIN_IMAGES = \[(.*?)\]", app, re.S).group(1)
    assert templates.JAVA_IMAGE in re.findall(r'"([^"]+)"', block)
    compose = (REPO / "compose.runner.yml").read_text()
    assert "build: ./runner/images/java" in compose and f"image: {templates.JAVA_IMAGE}" in compose
    assert "service_completed_successfully" in compose


def test_dockerfile_pins_base_by_digest_and_warms_up_offline_repo():
    text = (REPO / "runner/images/java/Dockerfile").read_text()
    assert re.search(r"^FROM maven:\S+@sha256:[0-9a-f]{64}$", text, re.M)
    assert "/opt/m2/repository" in text and "mvn -B -q package" in text


@pytest.mark.parametrize("template,needle", [("java", "pom.xml"), ("go", "go.mod")])
@pytest.mark.parametrize("lang", ["en", "zh"])
def test_manifest_note_carries_the_template_hint(template, lang, needle):
    note = file_manifest_note(template, lang)
    assert needle in note and f"template={template}" in note
    assert "{marker}" not in note


def test_unknown_template_note_has_no_hint():
    assert "template=cobol" in file_manifest_note("cobol", "en")
