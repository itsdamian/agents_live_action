"""The templates of core/execution/languages.py: consistent with the runner, compose and the images."""

import re
from pathlib import Path

import pytest

from agents.base_agent import file_manifest_note
from core.execution import languages, templates
from core.execution.manifest import parse_manifest

REPO = Path(__file__).resolve().parents[2]
NAMES = ["python", "typescript", "node", "rust", "cpp", "php", "csharp", "ruby"]


def test_the_languages_follow_go_and_java():
    assert templates.template_names() == ["go", "java", *NAMES]
    assert len(templates.template_images()) == len(set(templates.template_images()))


@pytest.mark.parametrize("name", NAMES)
def test_a_template_is_valid_and_off_until_chosen(name):
    s = templates.get_template(name)
    assert s.template == name and s.enabled is False and any(c.required for c in s.commands)
    assert s.env["HOME"] == "/tmp"
    templates.check_image_allowed(s.image)


@pytest.mark.parametrize("name", NAMES)
def test_the_runner_allows_the_image_and_compose_builds_it(name):
    image = templates.get_template(name).image
    block = re.search(r"BUILTIN_IMAGES = \[(.*?)\]", (REPO / "runner/app.py").read_text(), re.S).group(1)
    assert image in re.findall(r'"([^"]+)"', block)
    if not image.startswith("ala-sandbox-"):
        assert re.search(r"@sha256:[0-9a-f]{64}$", image)
        return
    folder = image.split(":")[0].removeprefix("ala-sandbox-")
    compose = (REPO / "compose.runner.yml").read_text()
    assert f"build: ./runner/images/{folder}\n    image: {image}\n" in compose
    assert f"sandbox-{folder}:\n        condition: service_completed_successfully" in compose
    assert re.search(r"^FROM \S+@sha256:[0-9a-f]{64}$", (REPO / f"runner/images/{folder}/Dockerfile").read_text(), re.M)


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("lang", ["en", "zh"])
def test_a_real_model_is_told_what_the_sandbox_has(name, lang):
    note = file_manifest_note(name, lang)
    assert languages.LANGUAGE_HINTS[name][lang] in note and f"template={name}" in note


@pytest.mark.parametrize("name", NAMES)
def test_only_the_source_differs_in_the_broken_mock_files(name):
    good = parse_manifest([templates.mock_manifest(name)])
    bad = parse_manifest([templates.mock_manifest(name, broken=True)])
    source = languages.MOCK_FILES[name][0]
    assert not good.rejected and list(good.files) == list(languages.MOCK_FILES[name][1])
    assert {p for p in good.files if good.files[p] != bad.files[p]} == {source}
    assert "exclamation" in bad.files[source]


def test_csharp_uses_the_versions_the_image_restored():
    warm = (REPO / "runner/images/dotnet/warmup/Warm.csproj").read_text()
    for package, version in languages.DOTNET_PACKAGES.items():
        assert f'Include="{package}" Version="{version}"' in warm
