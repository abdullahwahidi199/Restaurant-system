"""Offline Stage 3 map/request measurements; mocked HTTP, no database reads."""
import argparse
import collections
import hashlib
import json
import math
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--output", type=Path)
args = parser.parse_args()
root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / "backend/backend"))
os.environ["DJANGO_SETTINGS_MODULE"] = "business_analyst.tests.settings"

import django

django.setup()

import httpx
from django.test import override_settings
from ai_assistant.model_configuration import ModelConfiguration
from ai_assistant.provider import DeepSeekProvider
from business_analyst.config import Limits
from business_analyst.documents import DocumentRepository
from business_analyst.executor import BATCH_DEFINITION
from business_analyst.input_schemas import (DOMAIN_PARAMETERS_FORMAT, INLINE_FORMAT,
    SHARED_COMPLETE_FORMAT, present_input_schemas)
from business_analyst.prompts import system_prompt_for
from business_analyst.registry import json_bytes, production_registry


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":"))


documents = DocumentRepository()
registry = production_registry(documents)
expanded = documents.capability_map(SimpleNamespace(role="Admin"), registry)
formats = {
    "a_original": INLINE_FORMAT,
    "b_stage2_shared_complete": SHARED_COMPLETE_FORMAT,
    "c_stage3_domain_parameters": DOMAIN_PARAMETERS_FORMAT,
}
catalogs = {name: present_input_schemas(expanded, representation)
            for name, representation in formats.items()}

result = {
    "measurement": "Current authoritative registry; offline JSON and actual HTTPX serialization with mocked transport",
    "date": "2026-11-01",
    "timezone": "Asia/Kabul",
    "source_file_bytes": len((documents.root / "business_ai_capability_map.json").read_bytes()),
    "tools": sum(len(domain["tools"]) for domain in expanded["domains"]),
    "documents": sum(len(domain["documents"]) for domain in expanded["domains"]),
    "domains": len(expanded["domains"]),
    "formats": {},
    "domain_analysis": [],
    "same_name_structural_variants": [],
}
prompt_checks = {}
for label, git_ref, representation in (
        ("stage1_inline", "0336f7b3", INLINE_FORMAT),
        ("stage2_shared_complete", "fa784677", SHARED_COMPLETE_FORMAT)):
    namespace = {}
    source = subprocess.check_output(
        ["git", "show", f"{git_ref}:backend/backend/business_analyst/prompts.py"], cwd=root)
    exec(compile(source, f"{label}_prompt.py", "exec"), namespace)
    current = system_prompt_for(representation)
    expected = namespace["SYSTEM_PROMPT"]
    prompt_checks[label] = {
        "git_ref": git_ref,
        "byte_exact": current == expected,
        "current_bytes": len(current.encode("utf-8")),
        "expected_bytes": len(expected.encode("utf-8")),
    }
result["stable_prompt_checks"] = prompt_checks
for name, catalog in catalogs.items():
    serialized = json_bytes(catalog)
    result["formats"][name] = {
        "map_bytes": len(serialized),
        "approximate_map_tokens": math.ceil(len(serialized.decode("utf-8")) / 4),
        "map_sha256": hashlib.sha256(serialized).hexdigest(),
    }

c_bytes = result["formats"]["c_stage3_domain_parameters"]["map_bytes"]
for baseline in ("a_original", "b_stage2_shared_complete"):
    baseline_bytes = result["formats"][baseline]["map_bytes"]
    result["formats"][baseline]["stage3_reduction_bytes"] = baseline_bytes - c_bytes
    result["formats"][baseline]["stage3_reduction_percent"] = round(
        100 * (baseline_bytes - c_bytes) / baseline_bytes, 4)

expanded_domains = {domain["id"]: domain for domain in expanded["domains"]}
stage3_domains = {domain["id"]: domain for domain in catalogs["c_stage3_domain_parameters"]["domains"]}
for domain_id, original in expanded_domains.items():
    compact = stage3_domains[domain_id]
    definitions = compact.get("parameter_definitions", {"fields": {}, "schemas": {}})
    aliases = collections.Counter()
    for schema in definitions["schemas"].values():
        for name, value in schema.get("properties", {}).items():
            if isinstance(value, str) and value.startswith("@f"):
                aliases[value[1:]] += 1
    result["domain_analysis"].append({
        "id": domain_id,
        "tools": len(original["tools"]),
        "referenced_complete_schemas": len(definitions["schemas"]),
        "inline_complete_schemas": sum(
            isinstance(tool["parameters"], dict) and tool["parameters"].get("type") == "object"
            for tool in compact["tools"]),
        "shared_field_definitions": len(definitions["fields"]),
        "shared_field_alias_occurrences": sum(aliases.values()),
        "original_bytes": len(json_bytes(original)),
        "stage3_bytes": len(json_bytes(compact)),
    })
    by_name = collections.defaultdict(lambda: collections.defaultdict(list))
    for tool in original["tools"]:
        for name, definition in tool["parameters"].get("properties", {}).items():
            by_name[name][canonical(definition)].append(tool["id"])
    for name, variants in by_name.items():
        if len(variants) > 1:
            result["same_name_structural_variants"].append({
                "domain": domain_id,
                "property": name,
                "structural_variants": len(variants),
                "occurrences": sum(len(tool_ids) for tool_ids in variants.values()),
            })

result["unique_complete_schemas_stage2_global"] = len(catalogs["b_stage2_shared_complete"]["$defs"])
result["referenced_complete_schemas_stage3_domain_local"] = sum(
    item["referenced_complete_schemas"] for item in result["domain_analysis"])
result["inline_complete_schemas_stage3"] = sum(
    item["inline_complete_schemas"] for item in result["domain_analysis"])
result["shared_field_definitions"] = sum(
    item["shared_field_definitions"] for item in result["domain_analysis"])
result["shared_field_alias_occurrences"] = sum(
    item["shared_field_alias_occurrences"] for item in result["domain_analysis"])
result["token_estimate_method"] = "ceil(decoded character count / 4); not the DeepSeek tokenizer"
result["first_requests"] = {}

for name, representation in formats.items():
    captured = []

    def handle(request):
        captured.append(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content":
            '{"kind":"limitation","content":"Offline capture only.","citations":[]}'},
            "finish_reason": "stop"}]})

    messages = [
        {"role": "system", "content": system_prompt_for(representation)
         + '\nTrusted server date context: {"today":"2026-11-01","timezone":"Asia/Kabul"}'},
        {"role": "user", "content": "Business Capability Map (selection metadata):\n"
         + json_bytes(catalogs[name]).decode("utf-8")},
        {"role": "user", "content": "What does dashboard sales mean?"},
    ]
    with override_settings(DEEPSEEK_API_KEY="stage3-offline-key"):
        DeepSeekProvider(transport=httpx.MockTransport(handle)).complete(
            messages=messages, tools=[BATCH_DEFINITION], tool_choice="auto", limits=Limits(), timeout=20,
            request_id=f"stage3-offline-{name}", configuration=ModelConfiguration("deepseek-flash", "none"))
    result["first_requests"][name] = {
        "payload_bytes": len(captured[0]),
        "messages_bytes": len(json_bytes(messages)),
        "payload_sha256": hashlib.sha256(captured[0]).hexdigest(),
        "physical_requests": len(captured),
    }

serialized = json.dumps(result, indent=2) + "\n"
if args.output:
    args.output.write_text(serialized, encoding="utf-8")
else:
    print(serialized)
