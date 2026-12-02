"""Every example embedded in openapi.yaml validates against its own schema."""

from typing import Any

import pytest

from tests.contract.spec import load_spec, resolve, validate_against


def _examples_in(node: Any, path: str = "") -> list[tuple[str, dict[str, Any], Any]]:
    """Walk the spec collecting (location, schema, example_value) triples."""
    found: list[tuple[str, dict[str, Any], Any]] = []
    if not isinstance(node, dict):
        return found

    schema = node.get("schema")
    examples = node.get("examples")
    if isinstance(examples, dict):
        for name, example in examples.items():
            example = resolve(example)
            if schema is not None and isinstance(example, dict) and "value" in example:
                found.append((f"{path}/examples/{name}", schema, example["value"]))
    elif isinstance(examples, list) and schema is not None:
        for index, example in enumerate(examples):
            found.append((f"{path}/examples/{index}", schema, resolve(example)))
    if schema is not None and "example" in node:
        found.append((f"{path}/example", schema, node["example"]))

    for key, child in node.items():
        if key in ("examples", "example", "schema"):
            continue
        child_path = f"{path}/{key}"
        if isinstance(child, dict):
            found.extend(_examples_in(child, child_path))
        elif isinstance(child, list):
            for index, item in enumerate(child):
                found.extend(_examples_in(item, f"{child_path}/{index}"))
    return found


EXAMPLES = _examples_in(load_spec())


def test_the_spec_contains_examples_to_check() -> None:
    assert len(EXAMPLES) >= 10


@pytest.mark.parametrize(("location", "schema", "value"), EXAMPLES, ids=[e[0] for e in EXAMPLES])
def test_each_example_matches_its_schema(location: str, schema: dict, value: Any) -> None:
    errors = validate_against(schema, value)

    assert errors == [], f"{location}: " + "; ".join(errors)
