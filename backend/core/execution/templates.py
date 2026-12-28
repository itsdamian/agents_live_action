"""Built-in execution templates (plan E5). Program constants, served by ``GET /api/execution/templates``."""

from __future__ import annotations

import os
from typing import Any

from core.execution.languages import LANGUAGE_HINTS, LANGUAGE_TEMPLATES, mock_language_manifest
from core.execution.settings import ExecutionSettings, ExecutionSettingsError, parse_execution_settings

# Pinned by digest (the multi-arch index of golang:1.27-bookworm, looked up 2026-12-01).
GO_IMAGE = (
    "golang:1.27-bookworm@sha256:ce59b41415e2524ae99926fe1f37ce48ba8c194dcbd2a56a65436cdcefa2bd34"
)

_GO: dict[str, Any] = {
    "enabled": False,
    "template": "go",
    "image": GO_IMAGE,
    "env": {
        "GOPROXY": "off",
        "GOTOOLCHAIN": "local",
        "GOFLAGS": "-mod=mod",
        "HOME": "/tmp",
        "GOCACHE": "/tmp/gocache",
    },
    "commands": [
        {"argv": ["gofmt", "-l", "."], "required": True, "timeout_s": 60, "fail_on_output": True},
        {"argv": ["go", "build", "./..."], "required": True, "timeout_s": 120},
        {"argv": ["go", "vet", "./..."], "required": True, "timeout_s": 120},
        {"argv": ["go", "test", "./..."], "required": True, "timeout_s": 180},
    ],
    "total_timeout_s": 300,
    "exclude": [],
    "suggest_allow": ["go", "gofmt"],
    "max_suggested": 3,
}

# Built by compose.runner.yml from runner/images/java (JDK 21 + Maven, local repository pre-filled,
# so Maven can build offline). A local tag, not a digest: it is never pulled.
JAVA_IMAGE = "ala-sandbox-java:21-1"
JUNIT_VERSION = "5.10.2"  # the version warmed up in runner/images/java/warmup/pom.xml

_JAVA: dict[str, Any] = {
    "enabled": False,
    "template": "java",
    "image": JAVA_IMAGE,
    "env": {"HOME": "/tmp"},
    "commands": [
        {"argv": ["mvn", "-o", "-q", "-B", "compile"], "required": True, "timeout_s": 180},
        {"argv": ["mvn", "-o", "-q", "-B", "test"], "required": True, "timeout_s": 300},
    ],
    "total_timeout_s": 600,
    "exclude": ["target"],
    "suggest_allow": ["java", "javac"],
    "max_suggested": 3,
}

_TEMPLATES: dict[str, dict[str, Any]] = {"go": _GO, "java": _JAVA, **LANGUAGE_TEMPLATES}

# Added to the file-manifest note of a real LLM (agents/base_agent.py): what the sandbox has.
TEMPLATE_HINTS: dict[str, dict[str, str]] = {
    "go": {
        "en": "Go module: provide go.mod (go 1.21 or newer) and use only the standard library; no module can be downloaded.",
        "zh": "Go 模組：請提供 go.mod（go 1.21 以上）並只用標準函式庫，沙盒無法下載任何模組。",
    },
    "java": {
        "en": (
            "Maven project: provide pom.xml (jar packaging, maven.compiler.release 21) with sources under "
            f"src/main/java and src/test/java. Offline, only the JDK and org.junit.jupiter:junit-jupiter:{JUNIT_VERSION} "
            "(test scope) are available: do not pin plugin versions and add no other dependencies."
        ),
        "zh": (
            "Maven 專案：請提供 pom.xml（jar 封裝、maven.compiler.release 21），原始碼放在 src/main/java 與 src/test/java。"
            f"離線環境只有 JDK 與 org.junit.jupiter:junit-jupiter:{JUNIT_VERSION}（test scope）：不要指定 plugin 版本，也不要加其他相依套件。"
        ),
    },
    **LANGUAGE_HINTS,
}


def template_names() -> list[str]:
    return list(_TEMPLATES)


def get_template(name: str) -> ExecutionSettings:
    """A fresh validated copy of a template; raises ``ExecutionSettingsError`` for unknown names."""

    raw = _TEMPLATES.get(name)
    if raw is None:
        raise ExecutionSettingsError(f"沒有這個範本：{name!r}（可用：{', '.join(_TEMPLATES)}）")
    return parse_execution_settings(raw)


def list_templates() -> list[dict[str, Any]]:
    return [{"name": n, **get_template(n).model_dump()} for n in _TEMPLATES]


def template_images() -> list[str]:
    return list(dict.fromkeys(t["image"] for t in _TEMPLATES.values()))  # two templates may share one


def image_allowlist() -> list[str]:
    """Images a project may use: the templates' images plus ``RUNNER_IMAGE_ALLOWLIST`` if the
    backend sees it. The runner checks again; this check only gives a friendlier error."""

    extra = [s.strip() for s in (os.environ.get("RUNNER_IMAGE_ALLOWLIST") or "").split(",") if s.strip()]
    return template_images() + [i for i in extra if i not in template_images()]


def check_image_allowed(image: str) -> None:
    allowed = image_allowlist()
    if image not in allowed:
        raise ExecutionSettingsError(f"映像檔不在允許清單內：{image!r}（允許：{', '.join(allowed)}）")


def validate_project_execution(raw: Any) -> ExecutionSettings:
    """Full check used before saving: structure rules plus the image allowlist when enabled."""

    settings = parse_execution_settings(raw)
    if settings.enabled:
        check_image_allowed(settings.image)
    return settings


# -- Mock SWE output: the smallest manifest that passes the template's commands -------------------

_GO_MOD = "module example.com/hello\n\ngo 1.21\n"
_GO_SRC = (
    "package hello\n\n"
    "// Greet returns a greeting for name.\n"
    "func Greet(name string) string {\n"
    '\treturn "Hello, " + name + "!"\n'
    "}\n"
)
_GO_SRC_BROKEN = _GO_SRC.replace('"!"', "exclamation")  # undefined: exclamation
_GO_TEST = (
    "package hello\n\n"
    'import "testing"\n\n'
    "func TestGreet(t *testing.T) {\n"
    '\tif got := Greet("Go"); got != "Hello, Go!" {\n'
    '\t\tt.Fatalf("Greet() = %q", got)\n'
    "\t}\n"
    "}\n"
)


_JAVA_POM = f"""<?xml version="1.0" encoding="UTF-8"?>
<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>example</groupId>
  <artifactId>hello</artifactId>
  <version>1.0</version>
  <properties>
    <maven.compiler.release>21</maven.compiler.release>
    <project.build.sourceEncoding>UTF-8</project.build.sourceEncoding>
  </properties>
  <dependencies>
    <dependency>
      <groupId>org.junit.jupiter</groupId>
      <artifactId>junit-jupiter</artifactId>
      <version>{JUNIT_VERSION}</version>
      <scope>test</scope>
    </dependency>
  </dependencies>
</project>
"""
_JAVA_SRC = (
    "package hello;\n\n"
    "public final class Hello {\n"
    "    private Hello() {}\n\n"
    "    public static String greet(String name) {\n"
    '        return "Hello, " + name + "!";\n'
    "    }\n"
    "}\n"
)
_JAVA_SRC_BROKEN = _JAVA_SRC.replace('"!"', "exclamation")  # cannot find symbol
_JAVA_TEST = (
    "package hello;\n\n"
    "import static org.junit.jupiter.api.Assertions.assertEquals;\n\n"
    "import org.junit.jupiter.api.Test;\n\n"
    "class HelloTest {\n"
    "    @Test\n"
    "    void greets() {\n"
    '        assertEquals("Hello, Java!", Hello.greet("Java"));\n'
    "    }\n"
    "}\n"
)


def mock_manifest(template: str, broken: bool = False) -> str | None:
    """File manifest of the Mock SWE for ``template`` (``broken``: does not compile); ``None`` if unknown."""

    if template == "go":
        files = {"go.mod": _GO_MOD, "hello.go": _GO_SRC_BROKEN if broken else _GO_SRC, "hello_test.go": _GO_TEST}
        lang = "go"
    elif template == "java":
        files = {
            "pom.xml": _JAVA_POM,
            "src/main/java/hello/Hello.java": _JAVA_SRC_BROKEN if broken else _JAVA_SRC,
            "src/test/java/hello/HelloTest.java": _JAVA_TEST,
        }
        lang = None
    else:
        return mock_language_manifest(template, broken)
    return "".join(
        f"```{lang or ('xml' if path.endswith('.xml') else 'java')} path={path}\n{body}```\n" for path, body in files.items()
    )
