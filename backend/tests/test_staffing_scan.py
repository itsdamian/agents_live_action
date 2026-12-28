"""Task 37: scanning a project for the staffing proposal."""

import json
import os

import pytest

from core.staffing_scan import MAX_CHARS, MAX_DOCS, MAX_TREE_LINES, scan_project, text_size


def make(root, files):
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    return root


def on(scan):
    return {name for name, value in scan["signals"].items() if value}


@pytest.fixture
def web_shop(tmp_path):
    return make(tmp_path, {
        "tasks.yaml": "tasks: []", "agents/PM_agent.yaml": "x",
        "source/package.json": '{"dependencies": {"react": "19", "next-auth": "5"}}',
        "source/README.md": "# Shop", "source/src/App.tsx": "x", "source/src/api.ts": "x",
        "source/docs/a.md": "A", "source/node_modules/x/readme.md": "no", "source/.env": "KEY=secret",
    })


def test_an_imported_web_shop(web_shop):
    scan = scan_project(web_shop)
    assert on(scan) == {"frontend", "auth"}
    assert scan["files"] == 5 and scan["languages"] == {"TypeScript": 2}
    assert scan["tree"] == ["README.md", "docs/ (1)", "package.json", "src/ (2)"]
    assert [d["path"] for d in scan["docs"]] == ["README.md", "docs/a.md"]
    assert "secret" not in json.dumps(scan)
    assert scan_project(web_shop) == scan


def test_an_infrastructure_repo(tmp_path):
    scan = scan_project(make(tmp_path, {"source/Dockerfile": "FROM x", "source/infra/main.tf": "x", "source/run.sh": "x"}))
    assert on(scan) == {"docker", "terraform"} and scan["docs"] == [] and scan["doc_count"] == 0


def test_a_documented_python_library_that_was_not_imported(tmp_path):
    files = {f"docs/{n}.md": f"doc {n}" for n in range(8)}
    scan = scan_project(make(tmp_path, {**files, "pyproject.toml": 'dependencies = ["httpx"]', "lib/a.py": "x",
                                        "tasks.yaml": "tasks: []", "logs/x.md": "platform", "agents/PM_agent.yaml": "x"}))
    assert on(scan) == {"docs"} and scan["doc_count"] == 8 and len(scan["docs"]) == MAX_DOCS
    assert scan["tree"] == ["docs/ (8)", "lib/ (1)", "pyproject.toml"]


def test_an_empty_project(tmp_path):
    scan = scan_project(tmp_path)
    assert scan["files"] == 0 and on(scan) == set() and scan["tree"] == []


def test_the_text_stays_within_the_limit(tmp_path):
    files = {f"source/d{n}.md": "字" * 50_000 for n in range(12)}
    files |= {f"source/p{n}/package.json": "y" * 50_000 for n in range(12)}
    files |= {f"source/{'n' * 150}{n}/x.py": "x" for n in range(100)}
    scan = scan_project(make(tmp_path, files))
    assert text_size(scan) <= MAX_CHARS and len(scan["docs"]) == MAX_DOCS and len(scan["tree"]) == MAX_TREE_LINES
    assert scan["tree"][-1].startswith("…（另外")


def test_links_pipes_and_binary_files_do_no_harm(tmp_path):
    outside = make(tmp_path / "outside", {"secret.md": "secret"})
    source = make(tmp_path / "p", {"source/README.md": "a\x00b\x1b[31m\u202ec"}) / "source"
    (source / "link.md").symlink_to(outside / "secret.md")
    (source / "dir").symlink_to(outside)
    os.mkfifo(source / "pipe.md")
    (source / "bin.md").write_bytes(bytes(range(256)))
    scan = scan_project(tmp_path / "p")
    assert "secret" not in json.dumps(scan)
    assert scan["docs"][0]["text"] == "ab[31mc"


@pytest.mark.parametrize(("name", "text", "hit"), [
    ("requirements.txt", "PyJWT==2\n", True), ("requirements.txt", "joserfc-like\n", False), ("go.mod", "github.com/golang-jwt/jwt/v5", True),
    ("package.json", '{"dependencies":{"@auth0/nextjs-auth0":"1"}}', True), ("README.md", "passport", False),
])
def test_auth_dependencies(tmp_path, name, text, hit):
    assert scan_project(make(tmp_path, {f"source/{name}": text}))["signals"]["auth"] is hit
