"""Tasks 33-35: GitHub URLs, copying a local folder, and GitHub tarballs. No network."""

import asyncio
import gzip
import io
import os
import socket
import tarfile

import httpx
import pytest

import config
from core.importer import (
    GitHubSource,
    ImportLimitError,
    ImportLimits,
    ImportSourceError,
    copy_local_tree,
    download_github_tarball,
    extract_tarball,
    parse_github_url,
    resolve_local_source,
)

SHA = "7fd1a60b01f91b314f59955a4e4d4e80d8edf11d"


def tree(root):
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if not p.is_dir())


# -- Task 33: the URL --


@pytest.mark.parametrize(("url", "ref", "expected"), [
    ("https://github.com/octocat/Hello-World", None, ("octocat", "Hello-World", None)),
    ("https://github.com/octocat/Hello-World/", None, ("octocat", "Hello-World", None)),
    ("https://github.com/octocat/Hello-World.git", None, ("octocat", "Hello-World", None)),
    ("https://github.com/o/r", "", ("o", "r", None)),
    ("https://github.com/o/r", "v1.2", ("o", "r", "v1.2")),
    ("https://github.com/o/r/tree/main", None, ("o", "r", "main")),
    ("https://github.com/o/r/tree/main/", None, ("o", "r", "main")),
    ("https://github.com/o/r/tree/feat/x-1", None, ("o", "r", "feat/x-1")),
    ("https://github.com/o/r/tree/main", "main", ("o", "r", "main")),
    ("https://github.com/o/.github", None, ("o", ".github", None)),
])
def test_accepted_urls(url, ref, expected):
    assert parse_github_url(url, ref) == GitHubSource(*expected)


@pytest.mark.parametrize(("url", "ref"), [
    ("http://github.com/o/r", None),
    ("https://user:pw@github.com/o/r", None),
    ("https://github.com:443/o/r", None),
    ("https://github.com/o/r?x=1", None),
    ("https://github.com/o/r#x", None),
    ("https://github.com/o/r/tree/main?x=1", None),
    ("https://gitlab.com/o/r", None),
    ("https://github.com.evil.test/o/r", None),
    ("https://evil.test/https://github.com/o/r", None),
    ("https://github.com/o", None),
    ("https://github.com/o/r/issues", None),
    ("https://github.com/o/..", None),
    ("https://github.com/o/.git", None),
    ("https://github.com/-o/r", None),
    ("https://github.com/" + "o" * 40 + "/r", None),
    ("https://github.com/o/r\n", None),
    ("https://github.com/o/r%2f..", None),
    (" https://github.com/o/r", None),
    ("git@github.com:o/r.git", None),
    ("https://github.com/o/r/tree/a/../b", None),
    ("https://github.com/o/r/tree/a//b", None),
    ("https://github.com/o/r", "/main"),
    ("https://github.com/o/r", "main/"),
    ("https://github.com/o/r", "a/./b"),
    ("https://github.com/o/r", "a b"),
    ("https://github.com/o/r", "a%2e%2e"),
    ("https://github.com/o/r", "main\n"),
    ("https://github.com/o/r/tree/main", "dev"),
])
def test_refused_urls(url, ref):
    with pytest.raises(ImportSourceError):
        parse_github_url(url, ref)


# -- Task 34: a local folder --


@pytest.fixture
def root(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    app = tmp_path / "root" / "team" / "app"
    app.mkdir(parents=True)
    (app / "main.py").write_text("print(1)", encoding="utf-8")
    return tmp_path / "root"


def test_a_folder_below_the_root_is_found(root):
    assert resolve_local_source(root, "team/app/") == (root / "team" / "app").resolve()


@pytest.mark.parametrize("path", [
    "", "/", "/etc", "..", "../outside", "team/../../outside", ".", "team/./app", "a\0b", "missing",
    "team/app/main.py", "team/node_modules", "team/.ENV.d", "escape", "loop", "to-git", "x" * 5000,
])
def test_other_paths_are_refused(root, path):
    (root / "escape").symlink_to(root.parent / "outside")
    (root / "loop").symlink_to(root / "loop")
    (root / "team" / "node_modules").mkdir()
    (root / "team" / ".git").mkdir()
    (root / "to-git").symlink_to(root / "team" / ".git")
    with pytest.raises(ImportSourceError):
        resolve_local_source(root, path)


def test_only_regular_wanted_files_are_copied(root, tmp_path):
    app = root / "team" / "app"
    for name in (".env", ".env.local", ".ENV", ".DS_Store", "node_modules/x.js", ".git/config",
                 "pkg/__pycache__/a.pyc", "pkg/ok.py"):
        (app / name).parent.mkdir(parents=True, exist_ok=True)
        (app / name).write_text("x", encoding="utf-8")
    (app / "link.txt").symlink_to(root.parent / "outside" / "secret.txt")
    (app / "linkdir").symlink_to(root.parent / "outside")
    os.mkfifo(app / "pipe")
    stats = copy_local_tree(app, tmp_path / "out")
    assert tree(tmp_path / "out") == ["main.py", "pkg/ok.py"]
    assert (stats.files, stats.bytes) == (2, 9)
    assert stats.skipped["link"] == 2 and stats.skipped["special"] == 1 and stats.skipped["excluded"] >= 6


def test_a_large_file_is_left_out_and_exact_limits_pass(root, tmp_path):
    app = root / "team" / "app"
    (app / "big.bin").write_bytes(b"x" * 11)
    (app / "ten.bin").write_bytes(b"x" * 10)
    stats = copy_local_tree(app, tmp_path / "out", ImportLimits(file_bytes=10, files=2, total_bytes=18))
    assert tree(tmp_path / "out") == ["main.py", "ten.bin"] and stats.skipped == {"large": 1}


@pytest.mark.parametrize("limits", [ImportLimits(files=1), ImportLimits(total_bytes=17)])
def test_over_a_limit_nothing_stays(root, tmp_path, limits):
    (root / "team" / "app" / "ten.bin").write_bytes(b"x" * 10)
    with pytest.raises(ImportLimitError):
        copy_local_tree(root / "team" / "app", tmp_path / "out", limits)
    assert not (tmp_path / "out").exists()


def test_an_existing_folder_is_neither_used_nor_removed(root, tmp_path):
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "mine").write_text("x", encoding="utf-8")
    with pytest.raises(FileExistsError):
        copy_local_tree(root / "team" / "app", tmp_path / "out")
    assert tree(tmp_path / "out") == ["mine"]


def test_import_root_setting(monkeypatch):
    monkeypatch.setenv("IMPORT_ROOT", " ")
    assert config.get_import_root() is None
    monkeypatch.setenv("IMPORT_ROOT", "/data")
    assert str(config.get_import_root()) == "/data"


# -- Task 35: the download --


@pytest.fixture
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to use the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


def answer(body):
    return httpx.Response(200, stream=httpx.ByteStream(body))  # not read yet, as from a real server


def download(tmp_path, handler, source=GitHubSource("o", "r", "main"), **limits):
    return asyncio.run(download_github_tarball(
        source, tmp_path / "a.tgz", transport=httpx.MockTransport(handler), limits=ImportLimits(**limits)))


def test_the_default_branch_is_looked_up(tmp_path, no_network):
    asked = []

    def handler(request):
        asked.append(str(request.url))
        if request.url.host == "api.github.com":
            return answer(b'{"default_branch": "trunk"}')
        return answer(b"data")

    assert download(tmp_path, handler, GitHubSource("o", "r")) == "trunk"
    assert asked == ["https://api.github.com/repos/o/r", "https://codeload.github.com/o/r/tar.gz/trunk"]
    assert (tmp_path / "a.tgz").read_bytes() == b"data"


def test_a_redirect_between_the_two_hosts_is_followed(tmp_path, no_network):
    def handler(request):
        if request.url.host == "codeload.github.com":
            return httpx.Response(302, headers={"location": "https://github.com/x"})
        return answer(b"data")

    assert download(tmp_path, handler) == "main"


@pytest.mark.parametrize("location", [
    "https://evil.test/x", "http://github.com/x", "https://github.com:444/x", "https://a@github.com/x",
    "//evil.test/x", "file:///etc/passwd", "https://github.com.evil.test/x", "https://api.github.com/x",
    "https://[bad/x", "",
])
def test_other_redirects_are_refused(tmp_path, no_network, location):
    asked = []

    def handler(request):
        asked.append(request.url.host)
        return httpx.Response(302, headers={"location": location})

    with pytest.raises(ImportSourceError):
        download(tmp_path, handler)
    assert asked == ["codeload.github.com"]


def test_a_redirect_loop_ends(tmp_path, no_network):
    with pytest.raises(ImportSourceError, match="太多次"):
        download(tmp_path, lambda r: httpx.Response(302, headers={"location": str(r.url)}))


@pytest.mark.parametrize(("status", "text"), [(404, "公開"), (403, "限制"), (429, "限制"), (500, "500")])
@pytest.mark.parametrize("ref", [None, "main"])
def test_github_errors_are_explained(tmp_path, no_network, status, text, ref):
    with pytest.raises(ImportSourceError, match=text):
        download(tmp_path, lambda r: httpx.Response(status), GitHubSource("o", "r", ref))


@pytest.mark.parametrize("body", [b"no json", b"[]", b"{}", b'{"default_branch": "../x"}', b'{"default_branch": 1}'])
def test_a_bad_default_branch_answer(tmp_path, no_network, body):
    with pytest.raises(ImportSourceError):
        download(tmp_path, lambda r: answer(body), GitHubSource("o", "r"))


def test_too_large_too_slow_and_no_connection_leave_no_file(tmp_path, no_network):
    async def slow(request):
        await asyncio.sleep(5)

    def down(request):
        raise httpx.ConnectError("x")

    with pytest.raises(ImportLimitError, match="太大"):
        download(tmp_path, lambda r: answer(b"x" * 11), archive_bytes=10)
    with pytest.raises(ImportLimitError, match="秒"):
        download(tmp_path, slow, seconds=0.05)
    with pytest.raises(ImportSourceError, match="連不上"):
        download(tmp_path, down)
    assert not (tmp_path / "a.tgz").exists()


# -- Task 35: the archive --


def pack(path, entries, sha=SHA):
    """``entries``: (name, bytes) for files, or a ready ``TarInfo``."""

    headers = {"comment": sha} if sha else {}
    with tarfile.open(path, "w:gz", format=tarfile.PAX_FORMAT, pax_headers=headers) as tar:
        for entry in entries:
            if isinstance(entry, tarfile.TarInfo):
                tar.addfile(entry)
            else:
                info = tarfile.TarInfo(entry[0])
                info.size = len(entry[1])
                tar.addfile(info, io.BytesIO(entry[1]))
    return path


def special(name, kind, link=""):
    info = tarfile.TarInfo(name)
    info.type, info.linkname = kind, link
    return info


def test_a_normal_archive(tmp_path):
    archive = pack(tmp_path / "a.tgz", [
        special("r-main", tarfile.DIRTYPE), ("r-main/README.md", b"hi"), ("r-main/src/a.py", b"a"),
        ("r-main/.env", b"KEY"), ("r-main/node_modules/x/i.js", b"x"),
    ])
    stats = extract_tarball(archive, tmp_path / "out")
    assert tree(tmp_path / "out") == ["README.md", "src/a.py"]
    assert stats.as_dict() == {"files": 2, "bytes": 3, "skipped": {"excluded": 2}, "sha": SHA}


def test_a_hostile_archive_writes_only_the_harmless_file(tmp_path):
    archive = pack(tmp_path / "a.tgz", [
        ("/etc/evil", b"x"), ("r/../../evil", b"x"), ("../evil", b"x"), ("top-level-file", b"x"),
        special("r/link", tarfile.SYMTYPE, "/etc"), ("r/link/evil", b"inside"),
        special("r/hard", tarfile.LNKTYPE, "../../evil"), special("r/dev", tarfile.CHRTYPE),
        special("r/fifo", tarfile.FIFOTYPE), ("r/twice", b"1"), ("r/twice", b"2"), ("r/twice/deeper", b"3"),
        ("r/" + "n" * 300, b"x"),
    ], sha="not a sha")
    stats = extract_tarball(archive, tmp_path / "deep" / "out")
    out = tmp_path / "deep" / "out"
    # "link" is an ordinary folder here: the symlink of that name was never made
    assert tree(out) == ["link/evil", "twice"] and not (out / "link").is_symlink()
    assert (out / "twice").read_text(encoding="utf-8") == "1"
    assert sorted(p.name for p in tmp_path.rglob("*evil*")) == ["evil"]
    assert stats.skipped == {"unsafe": 7, "link": 2, "special": 2} and stats.sha is None


def test_archive_limits(tmp_path):
    archive = pack(tmp_path / "a.tgz", [("r/a", b"x" * 10), ("r/b", b"x" * 10), ("r/big", b"x" * 30)])
    assert extract_tarball(archive, tmp_path / "ok", ImportLimits(file_bytes=20)).skipped == {"large": 1}
    for limits in (ImportLimits(files=1), ImportLimits(total_bytes=15), ImportLimits(unpacked_bytes=1024)):
        with pytest.raises(ImportLimitError):
            extract_tarball(archive, tmp_path / "out", limits)
        assert not (tmp_path / "out").exists()


def test_a_gzip_bomb_is_stopped(tmp_path):
    bomb = tarfile.TarInfo("r/zeros")
    bomb.size = 60 * 1024 * 1024
    huge_header = tarfile.TarInfo("r/x")
    huge_header.type, huge_header.size = tarfile.XHDTYPE, 40 * 1024 * 1024
    for info in (bomb, huge_header):
        with gzip.open(tmp_path / "b.tgz", "wb", compresslevel=1) as out:
            out.write(info.tobuf(tarfile.USTAR_FORMAT))
            for _ in range(info.size // (1024 * 1024)):
                out.write(bytes(1024 * 1024))
            out.write(bytes(1024))
        with pytest.raises(ImportLimitError):
            extract_tarball(tmp_path / "b.tgz", tmp_path / "out", ImportLimits(unpacked_bytes=30 * 1024 * 1024))


@pytest.mark.parametrize("damage", [lambda b: b"<html>", lambda b: b[: len(b) // 2], lambda b: b""])
def test_a_damaged_archive(tmp_path, damage):
    archive = pack(tmp_path / "a.tgz", [("r/a", os.urandom(5000))])
    archive.write_bytes(damage(archive.read_bytes()))
    with pytest.raises(ImportSourceError):
        extract_tarball(archive, tmp_path / "out")
    assert not (tmp_path / "out").exists()
