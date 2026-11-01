"""Reproduce Stage 1 wire sizes offline. No network or project-database access.

Run with the project's Python from the repository root. The baseline is read
from Git; the current implementation runs unchanged against isolated fixtures.
"""
import argparse
import hashlib
import importlib.util
import json
import math
import os
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--baseline-ref", default="f52ee1d9")
parser.add_argument("--output", type=Path)
args = parser.parse_args()
root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / "backend/backend"))
os.environ["DJANGO_SETTINGS_MODULE"] = "business_analyst.tests.settings"
import django
django.setup()
import httpx
from django.core.management import call_command
from django.test import override_settings
from ai_assistant.provider import DeepSeekProvider
from business_analyst.config import Limits
from business_analyst.context import principal_for
from business_analyst.engine import Engine
from business_analyst.registry import json_bytes, production_registry
from business_analyst.tests.contractor_data import create_data
from business_analyst.tests.helpers import DatabaseFixture, batch, final, invocation
from users.models import Staff


def baseline_source(path):
    return subprocess.check_output(["git", "show", f"{args.baseline_ref}:{path}"], cwd=root).decode("utf-8")


module_name = "business_analyst._stage1_baseline"
spec = importlib.util.spec_from_loader(module_name, loader=None)
baseline = importlib.util.module_from_spec(spec)
sys.modules[module_name] = baseline
exec(compile(baseline_source("backend/backend/business_analyst/engine.py"), "baseline_engine.py", "exec"), baseline.__dict__)
namespace = {}
exec(compile(baseline_source("backend/backend/business_analyst/prompts.py"), "baseline_prompts.py", "exec"), namespace)
baseline.SYSTEM_PROMPT = namespace["SYSTEM_PROMPT"]

call_command("migrate", verbosity=0, interactive=False)
with patch("business_analyst.engine.timezone.now", return_value=datetime(2026, 11, 1, tzinfo=timezone.utc)):
    DatabaseFixture.setUpTestData()
    fixture = DatabaseFixture()
    fixture.setUp()
    create_data(fixture.restaurant, fixture.branch, Staff.objects.get(user=fixture.admin))
    principal = principal_for(fixture.admin)
documents = fixture.documents
registry = production_registry(documents)
catalog = documents.capability_map(principal, registry)
raw = (documents.root / "business_ai_capability_map.json").read_bytes()
result = {"measurement": "offline real HTTPX serialization, mocked transport, isolated SQLite",
    "baseline_ref": args.baseline_ref, "date": "2026-11-01", "timezone": "Asia/Kabul",
    "model": "deepseek-flash", "thinking": "disabled", "map": {
        "file_bytes": len(raw), "compact_file_bytes": len(json_bytes(json.loads(raw))),
        "runtime_bytes": len(json_bytes(catalog)),
        "runtime_sha256": hashlib.sha256(json_bytes(catalog)).hexdigest(),
        "approximate_tokens": math.ceil(len(json_bytes(catalog).decode("utf-8")) / 4),
        "token_estimator": "ceil(decoded character count / 4), not the provider tokenizer",
        "domains": len(catalog["domains"]), "documents": sum(len(d["documents"]) for d in catalog["domains"]),
        "tools": sum(len(d["tools"]) for d in catalog["domains"])}, "cases": []}

for name, question, selection, citations in (
    ("documentation", "What does dashboard sales mean?", batch(), ["b1:0"]),
    ("mixed", "Explain contractor costs, payments and current debt.",
     batch(["admin_contractors_shared_financial_meaning"], [invocation("get_contractor_summary", "summary")]), ["b1:0", "b1:1"]),
):
    row = {"case": name, "question": question}
    for variant, engine in (("before", baseline.Engine), ("after", Engine)):
        captured = []
        def handle(request):
            payload = json.loads(request.content)
            captured.append({"payload_bytes": len(request.content), "messages_bytes": len(json_bytes(payload["messages"])),
                "full_map_count": sum(isinstance(m.get("content"), str) and m["content"].startswith("Business Capability Map (selection metadata):\n") for m in payload["messages"]),
                "selected_tool_metadata_count": sum(isinstance(m.get("content"), str) and m["content"].startswith("Selected Business Tool Metadata") for m in payload["messages"])})
            completion = selection if len(captured) == 1 else final(citations=citations)
            return httpx.Response(200, json={"choices": [{"message": completion.message(), "finish_reason": completion.finish_reason}]})
        with override_settings(DEEPSEEK_API_KEY="stage1-offline-key", DEEPSEEK_MODEL="deepseek-flash", DEEPSEEK_REASONING_EFFORT="none"), \
                patch("business_analyst.engine.timezone.localdate", return_value=date(2026, 11, 1)), \
                patch("business_analyst.engine.timezone.now", return_value=datetime(2026, 11, 1, tzinfo=timezone.utc)):
            answer = engine(DeepSeekProvider(transport=httpx.MockTransport(handle)), documents, registry, Limits()).run(
                user=fixture.admin, question=question, principal=principal, request_id="stage1-offline")
        row[variant] = {"model_requests": len(captured), "cited_sources": len(answer.sources), "requests": captured}
    row["final_payload_reduction_bytes"] = row["before"]["requests"][-1]["payload_bytes"] - row["after"]["requests"][-1]["payload_bytes"]
    row["final_payload_reduction_percent"] = round(100 * row["final_payload_reduction_bytes"] / row["before"]["requests"][-1]["payload_bytes"], 2)
    result["cases"].append(row)

serialized = json.dumps(result, indent=2) + "\n"
if args.output:
    args.output.write_text(serialized, encoding="utf-8")
else:
    print(serialized)
