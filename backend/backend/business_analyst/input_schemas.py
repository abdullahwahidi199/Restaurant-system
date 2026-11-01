"""Lossless AI-facing schema presentations; never used for validation."""
import copy
import json


INLINE_FORMAT = "inline"
SHARED_COMPLETE_FORMAT = "shared_complete"
DOMAIN_PARAMETERS_FORMAT = "domain_parameters"
DEFAULT_FORMAT = DOMAIN_PARAMETERS_FORMAT
FORMATS = frozenset({INLINE_FORMAT, SHARED_COMPLETE_FORMAT, DOMAIN_PARAMETERS_FORMAT})
# Keep a complete schema beside this tool's purpose: a live mixed-domain check
# showed one valid but semantically incomplete call that omitted its active-only
# filter when both the whole schema and fields required lookups. This is AI-facing
# presentation only; registry validation and execution always use the original.
DOMAIN_INLINE_TOOL_IDS = frozenset({"get_contractor_summary"})


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":"))


def _require_expanded(capability_map):
    if "$defs" in capability_map or any("parameter_definitions" in domain
                                        for domain in capability_map.get("domains", ())):
        raise ValueError("Expected an expanded capability map.")


def compact_input_schemas(capability_map):
    """Reference identical whole schemas by their deterministic JSON identity.

    Object key order is immaterial; arrays, values and every schema keyword are
    preserved. IDs follow first occurrence in the existing catalog order. Full
    canonical strings are keys, so sharing does not depend on truncated hashes.
    The input remains the authoritative, expanded catalog used by synthesis.
    """
    _require_expanded(capability_map)
    result = copy.deepcopy(capability_map)
    definitions, identifiers = {}, {}
    for domain in result["domains"]:
        for tool in domain["tools"]:
            canonical = _canonical(tool["parameters"])
            if canonical not in identifiers:
                identity = f"p{len(identifiers) + 1}"
                identifiers[canonical] = identity
                definitions[identity] = json.loads(canonical)
            tool["parameters"] = {"$ref": f"#/$defs/{identifiers[canonical]}"}
    # Keep existing catalog/document/tool ordering. Definitions are complete
    # schemas, not domain-level or field-level fragments.
    result["$defs"] = definitions
    return result


def domain_input_schemas(capability_map, *, inline_tool_ids=DOMAIN_INLINE_TOOL_IDS):
    """Share complete schemas and profitable fields inside each domain.

    A tool points to one local complete schema. Within those unique schemas, a
    property points to a local field definition only when the same property name
    and complete structural definition occur more than once and sharing actually
    reduces serialized bytes. Same-named fields with different meanings or
    constraints therefore never collide. References are one hop at each level.
    """
    _require_expanded(capability_map)
    result = copy.deepcopy(capability_map)
    for domain in result["domains"]:
        if not domain["tools"]:
            continue
        schemas, schema_ids = {}, {}
        for tool in domain["tools"]:
            canonical = _canonical(tool["parameters"])
            if tool.get("id") in inline_tool_ids:
                tool["parameters"] = json.loads(canonical)
                continue
            if canonical not in schema_ids:
                identity = f"s{len(schema_ids) + 1}"
                schema_ids[canonical] = identity
                schemas[identity] = json.loads(canonical)
            tool["parameters"] = {"schema_ref": schema_ids[canonical]}

        occurrences = {}
        for schema_id, schema in schemas.items():
            for name, definition in schema.get("properties", {}).items():
                key = (name, _canonical(definition))
                occurrences.setdefault(key, []).append((schema_id, name))

        fields = {}
        for (name, definition_json), locations in occurrences.items():
            if len(locations) < 2:
                continue
            identity = f"f{len(fields) + 1}"
            before = len(_canonical({"fields": fields, "schemas": schemas}).encode("utf-8"))
            fields[identity] = json.loads(definition_json)
            for schema_id, property_name in locations:
                schemas[schema_id]["properties"][property_name] = f"@{identity}"
            after = len(_canonical({"fields": fields, "schemas": schemas}).encode("utf-8"))
            if after >= before:
                for schema_id, property_name in locations:
                    schemas[schema_id]["properties"][property_name] = json.loads(definition_json)
                del fields[identity]

        definitions = {"fields": fields, "schemas": schemas}
        rebuilt = {}
        for key, value in domain.items():
            if key == "tools" and schemas:
                rebuilt["parameter_definitions"] = definitions
            rebuilt[key] = value
        domain.clear()
        domain.update(rebuilt)
    return result


def present_input_schemas(capability_map, representation=DEFAULT_FORMAT):
    """Select a development/benchmark presentation from one expanded registry map."""
    if representation == INLINE_FORMAT:
        _require_expanded(capability_map)
        return copy.deepcopy(capability_map)
    if representation == SHARED_COMPLETE_FORMAT:
        return compact_input_schemas(capability_map)
    if representation == DOMAIN_PARAMETERS_FORMAT:
        return domain_input_schemas(capability_map)
    raise ValueError(f"Unsupported capability map representation: {representation}")
