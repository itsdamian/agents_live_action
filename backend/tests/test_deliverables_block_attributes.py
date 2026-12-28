"""Code blocks whose opening fence has attributes (```` ```go path=slug.go ````, the run station's
file format) become standalone files with their own content, not the blank lines between blocks."""

from core.deliverables import extract_code_blocks, write_deliverable, write_deliverable_at

ANSWER = (
    "```go path=go.mod\nmodule example.com/slug\n\ngo 1.21\n```\n\n"
    "```go path=slug.go\npackage slug\n```\n\n"
    '```java path="src/A b.java"\r\nclass A {}\r\n```\n\n'
    "```\nplain\n```\n"
)
BLOCKS = [
    ("go", "module example.com/slug\n\ngo 1.21"),
    ("go", "package slug"),
    ("java", "class A {}"),
    ("", "plain"),
]


def test_blocks_with_attributes_keep_their_language_and_body():
    assert extract_code_blocks(ANSWER) == BLOCKS


def test_a_block_without_a_language_but_with_a_path():
    assert extract_code_blocks("``` path=Makefile\nall:\n```") == [("", "all:")]


def test_both_writers_save_the_code(tmp_path):
    write_deliverable(tmp_path / "a", "t", "SWE_agent", ANSWER)
    write_deliverable_at(tmp_path / "b", "t", "SWE_agent", ANSWER, 1)
    for root in ("a", "b"):
        folder = tmp_path / root / "deliverables" / "t"
        assert (folder / "01_SWE_agent_2.go").read_text(encoding="utf-8") == "package slug"
        assert (folder / "01_SWE_agent_3.java").exists() and (folder / "01_SWE_agent_4.txt").exists()
        assert all(p.stat().st_size for p in folder.iterdir())
