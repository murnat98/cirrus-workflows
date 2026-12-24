"""The examples in docs/reference.md.

Every ```js block there is Cirrus code and must compile. A ```yaml block that
follows one, with only blank lines between, is its exact output without the
header line.

After a compiler change, rewrite those YAML blocks with:

    python tests/test_docs.py --update
"""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cirrus import compile_source  # noqa: E402

REFERENCE = ROOT / "docs" / "reference.md"
OPEN = re.compile(r"^( *)```(\w+)\s*$")


def fenced_blocks(lines):
    """(language, first line, closing line, indent, code) for each fenced block."""
    i = 0
    while i < len(lines):
        m = OPEN.match(lines[i])
        if not m:
            i += 1
            continue
        indent, lang = m.groups()
        j = i + 1
        while lines[j].rstrip() != indent + "```":
            j += 1
        code = "\n".join(line[len(indent):] for line in lines[i + 1:j])
        yield lang, i, j, indent, code
        i = j + 1


def examples(lines):
    """(line number, Cirrus code, YAML block or None) for each Cirrus example."""
    blocks = list(fenced_blocks(lines))
    out = []
    for k, (lang, start, end, _, code) in enumerate(blocks):
        if lang != "js":
            continue
        output = None
        if k + 1 < len(blocks):
            nlang, nstart, nend, nindent, ncode = blocks[k + 1]
            if nlang == "yaml" and all(not line.strip() for line in lines[end + 1:nstart]):
                output = (nstart, nend, nindent, ncode)
        out.append((start + 1, code, output))
    return out


def compiled(code: str, line: int) -> str:
    return compile_source(code + "\n", f"reference.md:{line}").yaml(header=False).rstrip("\n")


LINES = REFERENCE.read_text().split("\n")
EXAMPLES = examples(LINES)


def test_reference_has_examples():
    assert len(EXAMPLES) >= 25
    assert sum(1 for *_, output in EXAMPLES if output) >= 15


def pytest_generate_tests(metafunc):
    if "example" in metafunc.fixturenames:
        metafunc.parametrize("example", EXAMPLES, ids=[f"line{line}" for line, _, _ in EXAMPLES])


def test_example(example):
    line, code, output = example
    yaml = compiled(code, line)  # raises CirrusError if the example doesn't compile
    if output is not None:
        assert yaml == output[3], f"docs/reference.md:{line}: run `python tests/test_docs.py --update`"


def update() -> int:
    lines = list(LINES)
    changed = 0
    # Replace from the end so earlier line numbers stay valid.
    for line, code, output in reversed(EXAMPLES):
        if output is None:
            continue
        start, end, indent, old = output
        new = compiled(code, line)
        if new != old:
            lines[start + 1:end] = [(indent + text) if text else "" for text in new.split("\n")]
            changed += 1
    REFERENCE.write_text("\n".join(lines))
    return changed


if __name__ == "__main__":
    if "--update" in sys.argv:
        print(f"updated {update()} YAML block(s) in {REFERENCE.relative_to(ROOT)}")
    else:
        print(__doc__)
