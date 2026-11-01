"""Offline Stage 2 map and first-request measurements; mocked HTTP, no database reads."""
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
parser.add_argument("--baseline-prompt-ref", default="0336f7b3")
args = parser.parse_args()
root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / "backend/backend"))
os.environ["DJANGO_SETTINGS_MODULE"] = "business_analyst.tests.settings"
import django
django.setup()
import httpx
from django.test import override_settings
from business_analyst.config import Limits
from business_analyst.documents import DocumentRepository
from business_analyst.executor import BATCH_DEFINITION
from business_analyst.input_schemas import compact_input_schemas
from business_analyst.prompts import SYSTEM_PROMPT
from business_analyst.registry import json_bytes, production_registry
from ai_assistant.model_configuration import ModelConfiguration
from ai_assistant.provider import DeepSeekProvider

documents = DocumentRepository()
registry = production_registry(documents)
original = documents.capability_map(SimpleNamespace(role="Admin"), registry)
compact = compact_input_schemas(original)
groups = collections.defaultdict(list)
original_tools = [t for d in original["domains"] for t in d["tools"]]
for tool in original_tools:
    normalized = json.dumps(tool["parameters"], sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    groups[normalized].append(tool["id"])
namespace = {}
source = subprocess.check_output(["git", "show", f"{args.baseline_prompt_ref}:backend/backend/business_analyst/prompts.py"], cwd=root)
exec(compile(source, "baseline_prompt.py", "exec"), namespace)
before = json_bytes(original)
after = json_bytes(compact)
result = {"measurement": "Current authoritative registry; offline JSON and actual HTTPX serialization with mocked transport",
    "baseline_prompt_ref": args.baseline_prompt_ref, "date": "2026-11-01", "timezone": "Asia/Kabul",
    "source_file_bytes": len((documents.root / "business_ai_capability_map.json").read_bytes()),
    "tools": len(original_tools), "documents": sum(len(d["documents"]) for d in original["domains"]),
    "domains": len(original["domains"]), "unique_schemas": len(groups),
    "duplicate_schema_groups": sum(len(ids) > 1 for ids in groups.values()),
    "repeated_schema_occurrences": sum(len(ids) - 1 for ids in groups.values()),
    "tools_in_duplicate_groups": sum(len(ids) for ids in groups.values() if len(ids) > 1),
    "original_compact_map_bytes": len(before), "optimized_compact_map_bytes": len(after),
    "reduction_bytes": len(before) - len(after), "reduction_percent": round(100 * (len(before) - len(after)) / len(before), 4),
    "original_map_sha256": hashlib.sha256(before).hexdigest(), "optimized_map_sha256": hashlib.sha256(after).hexdigest(),
    "approximate_tokens_before": math.ceil(len(before.decode("utf-8")) / 4),
    "approximate_tokens_after": math.ceil(len(after.decode("utf-8")) / 4),
    "token_estimate_method": "ceil(decoded character count / 4); not the DeepSeek tokenizer", "first_requests": {},
    "duplicate_groups": [{"tools": ids, "complete_schema_bytes": len(schema.encode("utf-8"))} for schema, ids in groups.items() if len(ids) > 1]}
result["approximate_token_savings"] = result["approximate_tokens_before"] - result["approximate_tokens_after"]
for variant, catalog, prompt in (("before", original, namespace["SYSTEM_PROMPT"]), ("after", compact, SYSTEM_PROMPT)):
    captured = []
    def handle(request):
        captured.append(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": '{"kind":"limitation","content":"Offline capture only.","citations":[]}'}, "finish_reason": "stop"}]})
    messages = [{"role": "system", "content": prompt + '\nTrusted server date context: {"today":"2026-11-01","timezone":"Asia/Kabul"}'},
                {"role": "user", "content": "Business Capability Map (selection metadata):\n" + json_bytes(catalog).decode("utf-8")},
                {"role": "user", "content": "What does dashboard sales mean?"}]
    with override_settings(DEEPSEEK_API_KEY="stage2-offline-key"):
        DeepSeekProvider(transport=httpx.MockTransport(handle)).complete(messages=messages, tools=[BATCH_DEFINITION],
            tool_choice="auto", limits=Limits(), timeout=20, request_id="stage2-offline", configuration=ModelConfiguration("deepseek-flash", "none"))
    result["first_requests"][variant] = {"payload_bytes": len(captured[0]), "messages_bytes": len(json_bytes(messages)),
        "payload_sha256": hashlib.sha256(captured[0]).hexdigest(), "physical_requests": len(captured)}
serialized = json.dumps(result, indent=2) + "\n"
if args.output:
    args.output.write_text(serialized, encoding="utf-8")
else:
    print(serialized)
