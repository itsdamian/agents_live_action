"""The execution templates besides Go and Java: settings, hints for a real LLM, Mock SWE files.

Data only; ``core/execution/templates.py`` serves it. Every image but Ruby's is built by
compose.runner.yml from ``runner/images/<folder>``: a local tag that is never pulled, so a change to
the Dockerfile needs a new tag here, in compose.runner.yml and in ``runner/app.py``. The sandbox has
no network, a read-only root and 1 GB of memory: build output goes to ``/tmp`` where the tool allows it.
"""

from __future__ import annotations

from typing import Any

PYTHON_IMAGE = "ala-sandbox-python:3.13-1"
NODE_IMAGE = "ala-sandbox-node:24-1"
RUST_IMAGE = "ala-sandbox-rust:1.100-1"
CPP_IMAGE = "ala-sandbox-cpp:12-1"
PHP_IMAGE = "ala-sandbox-php:8.4-1"
DOTNET_IMAGE = "ala-sandbox-dotnet:10-1"
# The official image has all that is needed (minitest is part of Ruby); pinned, pulled on first use.
RUBY_IMAGE = "ruby:3.4-slim-bookworm@sha256:1485de241ece6ca3bab3b2c89c5ada167037b49c2e0ffa69e444bd2edba9c97c"

# Versions restored into the C# image (runner/images/dotnet/warmup/Warm.csproj).
DOTNET_PACKAGES = {"Microsoft.NET.Test.Sdk": "17.14.1", "xunit": "2.9.3", "xunit.runner.visualstudio": "3.1.4"}


def _command(*argv: str, timeout_s: int = 120, required: bool = True) -> dict[str, Any]:
    return {"argv": list(argv), "required": required, "timeout_s": timeout_s}


def _template(name: str, image: str, commands: list[dict[str, Any]], *, env: dict[str, str] | None = None,
              exclude: tuple[str, ...] = (), suggest: tuple[str, ...] = (), total_s: int = 300) -> dict[str, Any]:
    return {
        "enabled": False, "template": name, "image": image, "env": {"HOME": "/tmp", **(env or {})},
        "commands": commands, "total_timeout_s": total_s, "exclude": list(exclude),
        "suggest_allow": list(suggest), "max_suggested": 3,
    }


# A script of the image: ``node --test`` that fails when there is no test file (Node reports success).
_NODE_TEST = _command("node-test")
_RUBY_TESTS = (
    'files = Dir["test/**/{*_test,test_*}.rb"].sort; abort "no test files in test/" if files.empty?; '
    "files.each { |f| require File.expand_path(f) }"
)

LANGUAGE_TEMPLATES: dict[str, dict[str, Any]] = {
    "python": _template(
        "python", PYTHON_IMAGE,
        [_command("python", "-m", "compileall", "-q", "."),
         _command("python", "-m", "pytest", "-q", "-p", "no:cacheprovider", timeout_s=180)],
        env={"PYTHONPATH": "src", "PYTHONPYCACHEPREFIX": "/tmp/pycache"},
        exclude=(".venv", "venv"), suggest=("python",),
    ),
    "typescript": _template(
        "typescript", NODE_IMAGE, [_command("tsc", "--noEmit"), _NODE_TEST],
        exclude=("dist",), suggest=("node", "tsc"),
    ),
    "node": _template("node", NODE_IMAGE, [_NODE_TEST], exclude=("dist",), suggest=("node",)),
    "rust": _template(
        "rust", RUST_IMAGE,
        [_command("cargo", "fmt", "--check", required=False, timeout_s=60),
         _command("cargo", "build", timeout_s=240), _command("cargo", "test", timeout_s=300)],
        env={"CARGO_HOME": "/tmp/cargo", "CARGO_TARGET_DIR": "/tmp/target", "CARGO_NET_OFFLINE": "true",
             "CARGO_INCREMENTAL": "0"},
        exclude=("target",), suggest=("cargo",), total_s=600,
    ),
    "cpp": _template(
        "cpp", CPP_IMAGE,
        [_command("cmake", "-S", ".", "-B", "/tmp/build"),
         _command("cmake", "--build", "/tmp/build", timeout_s=300),
         _command("ctest", "--test-dir", "/tmp/build", "--output-on-failure", "--no-tests=error", timeout_s=180)],
        exclude=("build",), suggest=("cmake", "ctest"), total_s=600,
    ),
    "php": _template(
        "php", PHP_IMAGE,
        [_command("php-lint"),
         _command("phpunit", "--do-not-cache-result", "--fail-on-empty-test-suite", "tests", timeout_s=180)],
        exclude=("vendor",), suggest=("php", "phpunit"),
    ),
    "csharp": _template(
        "csharp", DOTNET_IMAGE,
        [_command("dotnet", "build", "--nologo", timeout_s=240),
         _command("dotnet", "test", "--nologo", "--no-build", "--",
                  "RunConfiguration.TreatNoTestsAsError=true", timeout_s=240)],
        env={"NUGET_PACKAGES": "/opt/nuget", "NuGetAudit": "false", "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
             "DOTNET_NOLOGO": "1", "MSBUILDDISABLENODEREUSE": "1", "UseSharedCompilation": "false"},
        exclude=("bin", "obj"), suggest=("dotnet",), total_s=600,
    ),
    "ruby": _template(
        "ruby", RUBY_IMAGE, [_command("ruby", "-w", "-Ilib", "-Itest", "-e", _RUBY_TESTS, timeout_s=180)],
        suggest=("ruby",),
    ),
}

_XUNIT = "、".join(f"{k} {v}" for k, v in DOTNET_PACKAGES.items())

LANGUAGE_HINTS: dict[str, dict[str, str]] = {
    "python": {
        "en": ("Python 3.13 project: only the standard library and pytest are installed; add no other package. Put "
               "tests in tests/test_*.py; the project folder and src/ are on the import path."),
        "zh": ("Python 3.13 專案：只裝了標準函式庫與 pytest，不要用其他套件。測試放在 tests/test_*.py；"
               "專案資料夾與 src/ 都在 import 路徑上。"),
    },
    "typescript": {
        "en": ("TypeScript 7 on Node 24, no other package. Provide package.json (\"type\": \"module\") and tsconfig.json "
               "(strict, noEmit, module and moduleResolution nodenext, target es2024, types [\"node\"], "
               "allowImportingTsExtensions, erasableSyntaxOnly). Node runs the .ts files directly: import with the .ts "
               "extension, use `import type` for types, no enum or namespace. Tests are *.test.ts files with node:test "
               "and node:assert/strict."),
        "zh": ("TypeScript 7 搭配 Node 24，沒有其他套件。請提供 package.json（\"type\": \"module\"）與 tsconfig.json"
               "（strict、noEmit、module 與 moduleResolution 用 nodenext、target es2024、types [\"node\"]、"
               "allowImportingTsExtensions、erasableSyntaxOnly）。Node 直接執行 .ts：import 要寫 .ts 副檔名、"
               "型別用 `import type`、不要用 enum 或 namespace。測試是 *.test.ts，用 node:test 與 node:assert/strict。"),
    },
    "node": {
        "en": ("JavaScript on Node 24, no other package. Provide package.json (\"type\": \"module\"). Tests are "
               "*.test.js files with node:test and node:assert/strict."),
        "zh": ("Node 24 的 JavaScript，沒有其他套件。請提供 package.json（\"type\": \"module\"）。測試是 *.test.js，"
               "用 node:test 與 node:assert/strict。"),
    },
    "rust": {
        "en": ("Cargo project: provide Cargo.toml (edition 2021 or 2024) without dependencies; no crate can be "
               "downloaded. Use the built-in test framework and rustfmt style."),
        "zh": ("Cargo 專案：請提供 Cargo.toml（edition 2021 或 2024），不要有 dependencies，沙盒無法下載任何 crate。"
               "測試用內建的測試框架，格式照 rustfmt。"),
    },
    "cpp": {
        "en": ("C++ with g++ 12 (up to C++20) and CMake 3.25: provide a CMakeLists.txt in the project folder that calls "
               "enable_testing(). Only the standard library and GoogleTest are installed: find_package(GTest REQUIRED), "
               "link GTest::gtest_main, include(GoogleTest) and gtest_discover_tests. No FetchContent."),
        "zh": ("C++ 使用 g++ 12（最高 C++20）與 CMake 3.25：請在專案資料夾提供 CMakeLists.txt 並呼叫 enable_testing()。"
               "只裝了標準函式庫與 GoogleTest：用 find_package(GTest REQUIRED)、連結 GTest::gtest_main、"
               "include(GoogleTest) 與 gtest_discover_tests。不要用 FetchContent。"),
    },
    "php": {
        "en": ("PHP 8.4 with PHPUnit 12, no Composer and no other package: load files with require_once and __DIR__. "
               "Tests are tests/*Test.php classes extending PHPUnit\\Framework\\TestCase; use attributes, not "
               "doc-comment annotations."),
        "zh": ("PHP 8.4 與 PHPUnit 12，沒有 Composer 也沒有其他套件：用 require_once 搭配 __DIR__ 載入檔案。"
               "測試是 tests/*Test.php，繼承 PHPUnit\\Framework\\TestCase；用 attribute，不要用註解式標記。"),
    },
    "csharp": {
        "en": ("C# on .NET 10 (net10.0): put exactly one .csproj in the project folder, holding both the code and the "
               f"tests. Only these packages can be restored, in exactly these versions: {_XUNIT.replace('、', ', ')}. "
               "Provide no Program.cs or Main."),
        "zh": (f"C# 使用 .NET 10（net10.0）：專案資料夾只放一個 .csproj，同時包含程式與測試。只能還原這些套件，"
               f"版本要完全相同：{_XUNIT}。不要提供 Program.cs 或 Main。"),
    },
    "ruby": {
        "en": ("Ruby 3.4: only the standard library and minitest are installed; no gem can be downloaded. Put code in "
               "lib/ and tests in test/*_test.rb with require \"minitest/autorun\"; lib/ is on the load path."),
        "zh": ("Ruby 3.4：只有標準函式庫與 minitest，沙盒無法下載任何 gem。程式放 lib/，測試放 test/*_test.rb 並 "
               "require \"minitest/autorun\"；lib/ 已在載入路徑上。"),
    },
}

# -- Mock SWE output: {template: (path of the source, {path: (fence language, content)})} ------------
# The broken version replaces ``"!"`` in the source with a name that does not exist.

_PACKAGE_JSON = '{\n  "name": "hello",\n  "private": true,\n  "type": "module"\n}\n'
_CSPROJ_REFS = "".join(f'    <PackageReference Include="{k}" Version="{v}" />\n' for k, v in DOTNET_PACKAGES.items())

MOCK_FILES: dict[str, tuple[str, dict[str, tuple[str, str]]]] = {
    "python": ("hello.py", {
        "hello.py": ("python", 'def greet(name: str) -> str:\n    return "Hello, " + name + "!"\n'),
        "tests/test_hello.py": ("python", (
            "from hello import greet\n\n\n"
            'def test_greet():\n    assert greet("Python") == "Hello, Python!"\n')),
    }),
    "typescript": ("hello.ts", {
        "package.json": ("json", _PACKAGE_JSON),
        "tsconfig.json": ("json", (
            '{\n  "compilerOptions": {\n    "strict": true,\n    "noEmit": true,\n    "target": "es2024",\n'
            '    "module": "nodenext",\n    "moduleResolution": "nodenext",\n    "types": ["node"],\n'
            '    "allowImportingTsExtensions": true,\n    "erasableSyntaxOnly": true\n  }\n}\n')),
        "hello.ts": ("ts", 'export function greet(name: string): string {\n  return "Hello, " + name + "!";\n}\n'),
        "hello.test.ts": ("ts", (
            'import assert from "node:assert/strict";\nimport { test } from "node:test";\n'
            'import { greet } from "./hello.ts";\n\n'
            'test("greets", () => {\n  assert.equal(greet("TypeScript"), "Hello, TypeScript!");\n});\n')),
    }),
    "node": ("hello.js", {
        "package.json": ("json", _PACKAGE_JSON),
        "hello.js": ("js", 'export function greet(name) {\n  return "Hello, " + name + "!";\n}\n'),
        "hello.test.js": ("js", (
            'import assert from "node:assert/strict";\nimport { test } from "node:test";\n'
            'import { greet } from "./hello.js";\n\n'
            'test("greets", () => {\n  assert.equal(greet("Node"), "Hello, Node!");\n});\n')),
    }),
    "rust": ("src/lib.rs", {
        "Cargo.toml": ("toml", '[package]\nname = "hello"\nversion = "0.1.0"\nedition = "2021"\n'),
        "src/lib.rs": ("rust", 'pub fn greet(name: &str) -> String {\n    String::from("Hello, ") + name + "!"\n}\n'),
        "tests/hello.rs": ("rust", (
            'use hello::greet;\n\n#[test]\nfn greets() {\n    assert_eq!(greet("Rust"), "Hello, Rust!");\n}\n')),
    }),
    "cpp": ("hello.cpp", {
        "CMakeLists.txt": ("cmake", (
            "cmake_minimum_required(VERSION 3.25)\nproject(hello CXX)\nset(CMAKE_CXX_STANDARD 20)\n"
            "enable_testing()\nfind_package(GTest REQUIRED)\nadd_library(hello hello.cpp)\n"
            "add_executable(hello_test hello_test.cpp)\ntarget_link_libraries(hello_test hello GTest::gtest_main)\n"
            "include(GoogleTest)\ngtest_discover_tests(hello_test)\n")),
        "hello.hpp": ("cpp", "#pragma once\n#include <string>\n\nstd::string greet(const std::string& name);\n"),
        "hello.cpp": ("cpp", (
            '#include "hello.hpp"\n\nstd::string greet(const std::string& name) {\n'
            '  return "Hello, " + name + "!";\n}\n')),
        "hello_test.cpp": ("cpp", (
            '#include "hello.hpp"\n#include <gtest/gtest.h>\n\n'
            'TEST(Hello, Greets) { EXPECT_EQ(greet("C++"), "Hello, C++!"); }\n')),
    }),
    "php": ("src/hello.php", {
        "src/hello.php": ("php", (
            '<?php\n\ndeclare(strict_types=1);\n\nfunction greet(string $name): string\n{\n'
            '    return "Hello, " . $name . "!";\n}\n')),
        "tests/HelloTest.php": ("php", (
            "<?php\n\ndeclare(strict_types=1);\n\nuse PHPUnit\\Framework\\TestCase;\n\n"
            "require_once __DIR__ . '/../src/hello.php';\n\nfinal class HelloTest extends TestCase\n{\n"
            "    public function testGreets(): void\n    {\n"
            '        self::assertSame("Hello, PHP!", greet("PHP"));\n    }\n}\n')),
    }),
    "csharp": ("Hello.cs", {
        "Hello.csproj": ("xml", (
            '<Project Sdk="Microsoft.NET.Sdk">\n  <PropertyGroup>\n    <TargetFramework>net10.0</TargetFramework>\n'
            "    <Nullable>enable</Nullable>\n    <ImplicitUsings>enable</ImplicitUsings>\n  </PropertyGroup>\n"
            f"  <ItemGroup>\n{_CSPROJ_REFS}  </ItemGroup>\n</Project>\n")),
        "Hello.cs": ("csharp", (
            "public static class Hello\n{\n    public static string Greet(string name) =>\n"
            '        "Hello, " + name + "!";\n}\n')),
        "HelloTest.cs": ("csharp", (
            "using Xunit;\n\npublic class HelloTest\n{\n    [Fact]\n    public void Greets() =>\n"
            '        Assert.Equal("Hello, C#!", Hello.Greet("C#"));\n}\n')),
    }),
    "ruby": ("lib/hello.rb", {
        "lib/hello.rb": ("ruby", 'def greet(name)\n  "Hello, " + name + "!"\nend\n'),
        "test/hello_test.rb": ("ruby", (
            'require "minitest/autorun"\nrequire "hello"\n\nclass HelloTest < Minitest::Test\n'
            '  def test_greets\n    assert_equal "Hello, Ruby!", greet("Ruby")\n  end\nend\n')),
    }),
}

_MARK = '"!"'


def mock_language_manifest(template: str, broken: bool = False) -> str | None:
    if template not in MOCK_FILES:
        return None
    source, files = MOCK_FILES[template]
    return "".join(
        f"```{lang} path={path}\n{body.replace(_MARK, 'exclamation') if broken and path == source else body}```\n"
        for path, (lang, body) in files.items()
    )
