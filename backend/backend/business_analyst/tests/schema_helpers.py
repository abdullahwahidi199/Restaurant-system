"""Independent reference reader for tests; production validation never uses it."""
import copy
import re


def expand_input_schemas(catalog):
    result = copy.deepcopy(catalog)
    definitions = result.pop("$defs", None)
    if definitions is not None:
        used = set()
        for domain in result["domains"]:
            for tool in domain["tools"]:
                reference = tool["parameters"]
                assert set(reference) == {"$ref"}, reference
                match = re.fullmatch(r"#/\$defs/(p[1-9][0-9]*)", reference["$ref"])
                assert match, reference
                identity = match.group(1)
                assert identity in definitions, identity
                tool["parameters"] = copy.deepcopy(definitions[identity])
                used.add(identity)
        assert used == set(definitions), "Unreferenced definitions"
        return result

    if not any("parameter_definitions" in domain for domain in result["domains"]):
        return result
    for domain in result["domains"]:
        local = domain.pop("parameter_definitions", None)
        if local is None:
            assert not domain["tools"] or all(
                isinstance(tool["parameters"], dict)
                and tool["parameters"].get("type") == "object"
                and "schema_ref" not in tool["parameters"]
                for tool in domain["tools"]), "Tools without parameter definitions"
            continue
        assert set(local) == {"fields", "schemas"}, local
        fields, schemas = local["fields"], local["schemas"]
        assert list(fields) == [f"f{i}" for i in range(1, len(fields) + 1)]
        assert list(schemas) == [f"s{i}" for i in range(1, len(schemas) + 1)]
        used_fields, used_schemas = set(), set()
        for tool in domain["tools"]:
            reference = tool["parameters"]
            if (isinstance(reference, dict) and reference.get("type") == "object"
                    and "schema_ref" not in reference):
                continue
            assert set(reference) == {"schema_ref"}, reference
            identity = reference["schema_ref"]
            assert re.fullmatch(r"s[1-9][0-9]*", identity or ""), reference
            assert identity in schemas, identity
            schema = copy.deepcopy(schemas[identity])
            for name, value in list(schema.get("properties", {}).items()):
                if isinstance(value, str):
                    match = re.fullmatch(r"@f([1-9][0-9]*)", value)
                    assert match, (name, value)
                    field_id = "f" + match.group(1)
                    assert field_id in fields, field_id
                    schema["properties"][name] = copy.deepcopy(fields[field_id])
                    used_fields.add(field_id)
            tool["parameters"] = schema
            used_schemas.add(identity)
        assert used_schemas == set(schemas), "Unreferenced complete schemas"
        assert used_fields == set(fields), "Unreferenced field definitions"
    return result
