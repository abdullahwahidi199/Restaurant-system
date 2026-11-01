"""Lossless presentation of complete input schemas; never used for validation."""
import copy
import json


def compact_input_schemas(capability_map):
    """Reference identical whole schemas by their deterministic JSON identity.

    Object key order is immaterial; arrays, values and every schema keyword are
    preserved. IDs follow first occurrence in the existing catalog order. Full
    canonical strings are keys, so sharing does not depend on truncated hashes.
    The input remains the authoritative, expanded catalog used by synthesis.
    """
    if "$defs" in capability_map:
        raise ValueError("Expected an expanded capability map.")
    result = copy.deepcopy(capability_map)
    definitions, identifiers = {}, {}
    for domain in result["domains"]:
        for tool in domain["tools"]:
            canonical = json.dumps(tool["parameters"], sort_keys=True, ensure_ascii=False,
                                   allow_nan=False, separators=(",", ":"))
            if canonical not in identifiers:
                identity = f"p{len(identifiers) + 1}"
                identifiers[canonical] = identity
                definitions[identity] = json.loads(canonical)
            tool["parameters"] = {"$ref": f"#/$defs/{identifiers[canonical]}"}
    # Keep existing catalog/document/tool ordering. Definitions are complete
    # schemas, not domain-level or field-level fragments.
    result["$defs"] = definitions
    return result
