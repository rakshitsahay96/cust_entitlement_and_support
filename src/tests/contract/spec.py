"""Load openapi.yaml once and resolve $ref pointers for the contract tests."""

from __future__ import annotations

from functools import lru_cache
from typing import Any

import yaml
from openapi_schema_validator import OAS31Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from platform_api.config import REPO_ROOT

SPEC_URI = "urn:support-platform:openapi"


@lru_cache
def load_spec() -> dict[str, Any]:
    return yaml.safe_load((REPO_ROOT / "openapi.yaml").read_text())


@lru_cache
def registry() -> Registry:
    return Registry().with_resource(
        SPEC_URI, Resource.from_contents(load_spec(), default_specification=DRAFT202012)
    )


def resolve(node: Any) -> Any:
    """Expand local $ref pointers. OpenAPI components are a shallow tree of them."""
    if isinstance(node, dict):
        if set(node) == {"$ref"} and node["$ref"].startswith("#/"):
            target: Any = load_spec()
            for part in node["$ref"][2:].split("/"):
                target = target[part]
            return resolve(target)
        return {key: resolve(value) for key, value in node.items()}
    if isinstance(node, list):
        return [resolve(item) for item in node]
    return node


def validator_for(schema: dict[str, Any]) -> OAS31Validator:
    return OAS31Validator(
        schema,
        registry=registry(),
        format_checker=OAS31Validator.FORMAT_CHECKER,
    )


def validate_against(schema_ref: dict[str, Any], instance: Any) -> list[str]:
    """Return human-readable validation errors for `instance` against a schema (or $ref)."""
    schema = resolve(schema_ref)
    # Local refs become inlined; remaining ones (if any) still resolve via the registry.
    return [
        f"{'.'.join(str(p) for p in error.absolute_path) or '<root>'}: {error.message}"
        for error in validator_for(schema).iter_errors(instance)
    ]


def operations() -> list[tuple[str, str, dict[str, Any]]]:
    """(method, path, operation) for every path operation in the spec."""
    result = []
    for path, item in load_spec()["paths"].items():
        for method, operation in item.items():
            if method in ("get", "post", "put", "patch", "delete"):
                result.append((method.upper(), path, operation))
    return result


def response_schema(operation: dict[str, Any], status: str) -> dict[str, Any] | None:
    """The JSON Schema for a documented status, or None when the status has no body."""
    response = resolve(operation["responses"][status])
    content = response.get("content") or {}
    for media in ("application/json", "application/problem+json"):
        if media in content and "schema" in content[media]:
            return content[media]["schema"]
    return None


def required_headers(operation: dict[str, Any], status: str) -> set[str]:
    response = resolve(operation["responses"][status])
    headers = response.get("headers") or {}
    # Headers the contract marks required, plus ones every success response documents.
    return {
        name
        for name, header in headers.items()
        if resolve(header).get("required") is True
        or name in ("ETag", "Location", "WWW-Authenticate", "Retry-After", "Allow")
    }
