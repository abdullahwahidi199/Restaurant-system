"""Independent reference reader for tests; production validation never uses it."""
import copy
import re


def expand_input_schemas(catalog):
    result = copy.deepcopy(catalog)
    definitions = result.pop("$defs", None)
    if definitions is None:
        return result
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
