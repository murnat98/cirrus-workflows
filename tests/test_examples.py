"""Every example compiles without warnings, matches its checked-in YAML,
and validates against the official Workflows JSON schema."""
import pytest
import yaml

from cirrus import compile_file
from conftest import ROOT

EXAMPLES = sorted((ROOT / "examples").glob("*.cirrus"))


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.stem)
def test_example(path, schema_validator):
    result = compile_file(str(path))
    assert [w.message for w in result.warnings] == []

    text = result.yaml()
    golden = path.with_suffix(".yaml")
    assert golden.read_text() == text, f"run: python -m cirrus build {path.name} -o {golden.name}"

    data = yaml.safe_load(text)
    errors = sorted(schema_validator.iter_errors(data), key=lambda e: list(e.path))
    assert not errors, "\n".join(e.message for e in errors)


def test_there_are_examples():
    assert len(EXAMPLES) >= 5
