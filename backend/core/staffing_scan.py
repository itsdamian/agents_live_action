"""What a project is made of, as far as file names and a few files can tell (plan section 8; Task 37).

The first step of the staffing graph. Deterministic and bounded: the same tree gives the same result,
which is plain JSON (it goes into a graph checkpoint) and holds at most ``MAX_CHARS`` characters of
text. Everything in it comes from the project and is untrusted.
"""

from __future__ import annotations

import os
import re
import stat
from collections import Counter
from pathlib import Path

from core.importer import is_excluded
from core.task_watcher import IMPORTED_SOURCE_DIR

MAX_CHARS = 24_000
MAX_DOCS = 6
MAX_DOC_CHARS = 3_000
MAX_MANIFESTS = 6
MAX_MANIFEST_CHARS = 700
MAX_TREE_LINES = 60
MAX_TREE_LINE = 80
MAX_FILES = 10_000  # files looked at; an imported project has at most 5000
_READ_BYTES = 64 * 1024
MANY_DOCS = 5

# What the platform itself keeps in a project folder: not part of the code.
_PLATFORM_NAMES = frozenset({"agents", "logs", "deliverables", "tasks.yaml", "execution.yaml"})

_LANGUAGES = {
    ".py": "Python", ".ts": "TypeScript", ".tsx": "TypeScript", ".js": "JavaScript", ".jsx": "JavaScript",
    ".mjs": "JavaScript", ".vue": "Vue", ".svelte": "Svelte", ".go": "Go", ".rs": "Rust", ".java": "Java",
    ".kt": "Kotlin", ".rb": "Ruby", ".php": "PHP", ".cs": "C#", ".c": "C", ".h": "C", ".cpp": "C++",
    ".swift": "Swift", ".sql": "SQL", ".sh": "Shell", ".tf": "Terraform", ".html": "HTML", ".css": "CSS",
    ".scss": "CSS",
}
_FRONTEND_SUFFIXES = frozenset({".tsx", ".jsx", ".vue", ".svelte", ".css", ".scss", ".html"})
_DOC_SUFFIXES = frozenset({".md", ".rst", ".adoc"})
_MANIFESTS = frozenset({
    "package.json", "pyproject.toml", "requirements.txt", "go.mod", "cargo.toml", "pom.xml", "build.gradle",
    "build.gradle.kts", "gemfile", "composer.json",
})
_FRONTEND_DEPS = re.compile(r'"(?:react|vue|svelte|next|nuxt|preact|solid-js|astro|@angular/core)"\s*:')
_AUTH_DEPS = re.compile(
    r"(?<![\w-])(?:passport|next-auth|jsonwebtoken|jose|bcrypt(?:js)?|argon2(?:-cffi)?|pyjwt|python-jose|authlib|oauthlib|"
    r"django-allauth|flask-login|fastapi-users|passlib|golang-jwt|spring-(?:boot-starter-)?security|devise|omniauth|"
    r"keycloak[\w-]*|@auth0/[\w-]+|firebase-admin)\b", re.IGNORECASE)


def scan_root(project_path: Path) -> Path:
    """Imported projects keep the code in ``source/``; in any other project it is the folder itself."""

    source = project_path / IMPORTED_SOURCE_DIR
    return source if source.is_dir() and not source.is_symlink() else project_path


def scan_project(project_path: Path) -> dict:
    root = scan_root(project_path)
    files = _list_files(root, skip=frozenset() if root != project_path else _PLATFORM_NAMES)
    languages: Counter[str] = Counter()
    top: Counter[str] = Counter()
    docs, manifests = [], []
    signals = {"frontend": False, "docker": False, "terraform": False, "auth": False, "docs": False}
    for path in files:
        name, suffix = path.name.lower(), path.suffix.lower()
        if suffix in _LANGUAGES:
            languages[_LANGUAGES[suffix]] += 1
        top[path.parts[0] + ("/" if len(path.parts) > 1 else "")] += 1
        if suffix in _DOC_SUFFIXES:
            docs.append(path)
        if name in _MANIFESTS:
            manifests.append(path)
        signals["frontend"] |= suffix in _FRONTEND_SUFFIXES
        signals["docker"] |= (name == "dockerfile" or name.startswith("dockerfile.")
                              or bool(re.fullmatch(r"(docker-)?compose.*\.ya?ml", name)))
        signals["terraform"] |= suffix == ".tf"

    found_manifests = []
    for path in sorted(manifests, key=lambda p: (len(p.parts), str(p))):
        text = _read(root / path)
        signals["frontend"] |= path.name.lower() == "package.json" and _FRONTEND_DEPS.search(text) is not None
        signals["auth"] |= _AUTH_DEPS.search(text) is not None
        if len(found_manifests) < MAX_MANIFESTS:
            found_manifests.append({"path": _short(path), "text": text[:MAX_MANIFEST_CHARS]})
    signals["docs"] = len(docs) >= MANY_DOCS

    found_docs = []
    # README first, then what is nearest to the top.
    for path in sorted(docs, key=lambda p: (len(p.parts), not p.name.lower().startswith("readme"), str(p))):
        if len(found_docs) == MAX_DOCS:
            break
        text = _read(root / path).strip()
        if text:
            found_docs.append({"path": _short(path), "text": text[:MAX_DOC_CHARS]})

    tree = [f"{_short(name)} ({count})" if name.endswith("/") else _short(name)
            for name, count in sorted(top.items())]
    if len(tree) > MAX_TREE_LINES:
        tree = [*tree[:MAX_TREE_LINES - 1], f"…（另外 {len(tree) - MAX_TREE_LINES + 1} 項）"]
    scan = {
        "files": len(files),
        "languages": dict(languages.most_common(8)),
        "signals": signals,
        "doc_count": len(docs),
        "tree": tree,
        "manifests": found_manifests,
        "docs": found_docs,
    }
    _keep_within(scan, MAX_CHARS)
    return scan


def text_size(scan: dict) -> int:
    """Characters of project text in the scan."""

    return (sum(map(len, scan["tree"]))
            + sum(len(item["path"]) + len(item["text"]) for item in (*scan["manifests"], *scan["docs"])))


def _keep_within(scan: dict, limit: int) -> None:
    """Shorten the last documents until everything fits; the limits above normally make it fit already."""

    while (over := text_size(scan) - limit) > 0 and scan["docs"]:
        last = scan["docs"][-1]
        if len(last["text"]) > over:
            last["text"] = last["text"][:-over]
        else:
            scan["docs"].pop()


def _list_files(root: Path, *, skip: frozenset[str]) -> list[Path]:
    """Regular files below ``root`` as relative paths, in a fixed order; symlinks are left out."""

    found: list[Path] = []
    for folder, dirs, files in os.walk(root, followlinks=False):
        here = Path(folder)
        at_top = here == root
        dirs[:] = sorted(d for d in dirs if not is_excluded(d) and not (at_top and d in skip)
                         and not (here / d).is_symlink())
        for name in sorted(files):
            if is_excluded(name) or (at_top and name in skip) or (here / name).is_symlink():
                continue
            found.append((here / name).relative_to(root))
            if len(found) >= MAX_FILES:
                return found
    return found


def _read(path: Path) -> str:
    """The start of a text file without control characters; empty when it can not be read."""

    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return ""
            raw = fh.read(_READ_BYTES)
    except OSError:
        return ""
    return _printable(raw.decode("utf-8", errors="replace"))


def _printable(text: str) -> str:
    return "".join(ch for ch in text if ch in "\n\t" or ch.isprintable())


def _short(path: Path | str) -> str:
    text = _printable(str(path)).replace("\n", " ")
    return text if len(text) <= MAX_TREE_LINE else text[:MAX_TREE_LINE - 1] + "…"
