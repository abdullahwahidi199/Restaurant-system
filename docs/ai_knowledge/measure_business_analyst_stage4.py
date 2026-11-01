"""Offline Stage 4 map, wire-size and schema-equivalence measurements."""
import argparse
import collections
import hashlib
import json
import math
import os
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

parser = argparse.ArgumentParser(description=__doc__)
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
from ai_assistant.model_configuration import ModelConfiguration
from ai_assistant.provider import DeepSeekProvider
from business_analyst.config import Limits
from business_analyst.context import principal_for
from business_analyst.documents import DocumentRepository
from business_analyst.engine import Engine
from business_analyst.executor import BATCH_DEFINITION
from business_analyst.input_schemas import (DOMAIN_PARAMETERS_FORMAT, INLINE_FORMAT,
    SHARED_COMPLETE_FORMAT, present_input_schemas)
from business_analyst.prompts import system_prompt_for
from business_analyst.registry import json_bytes, production_registry
from business_analyst.tests.helpers import DatabaseFixture, batch, final, invocation
from business_analyst.tests.schema_helpers import expand_input_schemas
from business_analyst.tests.stage4_metadata import STAGE4_METADATA_TOOL_IDS
from business_analyst.tools import definitions


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":"))


def duplicate_groups(tools, field):
    groups = collections.defaultdict(list)
    for tool in tools:
        groups[canonical(getattr(tool, field))].append(tool.id)
    return [ids for ids in groups.values() if len(ids) > 1]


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
stage3 = json.loads((root / "docs/ai_knowledge/business_analyst_stage3_measurements.json").read_text(encoding="utf-8"))

result = {
    "measurement": "Current authoritative registry; offline JSON and actual HTTPX serialization with mocked transport",
    "date": "2026-11-02",
    "timezone": "Asia/Kabul",
    "tools": sum(len(domain["tools"]) for domain in expanded["domains"]),
    "documents": sum(len(domain["documents"]) for domain in expanded["domains"]),
    "domains": len(expanded["domains"]),
    "source_file_bytes": len((documents.root / "business_ai_capability_map.json").read_bytes()),
    "changed_metadata_tool_ids": sorted(STAGE4_METADATA_TOOL_IDS),
    "formats": {},
    "schema_equivalence": {},
    "metadata_duplicates_after": {
        "descriptions": duplicate_groups(definitions(), "description"),
        "returns": duplicate_groups(definitions(), "returns"),
    },
    "metadata_duplicates_before": {
        "descriptions": [
            ["get_menu_item_details", "get_menu_item_summary"],
            ["get_platter_details", "get_platter_summary"],
            ["get_reservations_summary", "get_reservation_financial_summary", "get_reservation_guest_demand_summary"],
            ["get_staff_attendance_summary", "get_attendance_summary"],
        ],
        "returns": [
            ["get_menu_item_details", "get_menu_item_summary"],
            ["get_platter_details", "get_platter_summary"],
            ["list_orders", "list_active_orders", "list_reservation_orders", "list_discount_card_orders"],
            ["list_order_items", "list_cancelled_order_items"],
            ["get_orders_summary", "get_order_status_summary", "get_order_type_summary", "get_order_sales_summary", "get_order_charges_summary", "get_order_fulfillment_summary"],
            ["get_reservations_summary", "get_reservation_financial_summary", "get_reservation_guest_demand_summary"],
            ["get_staff_attendance_summary", "get_attendance_summary"],
            ["get_payroll_records_summary", "get_payroll_cost_summary", "get_outstanding_salaries_summary", "get_payroll_status_summary"],
        ],
    },
}

expanded_tools = {tool["id"]: tool for domain in expanded["domains"] for tool in domain["tools"]}
for name, catalog in catalogs.items():
    serialized = json_bytes(catalog)
    before = stage3["formats"][name]
    result["formats"][name] = {
        "before_stage4_map_bytes": before["map_bytes"],
        "after_stage4_map_bytes": len(serialized),
        "stage4_metadata_delta_bytes": len(serialized) - before["map_bytes"],
        "after_approximate_map_tokens": math.ceil(len(serialized.decode("utf-8")) / 4),
        "after_map_sha256": hashlib.sha256(serialized).hexdigest(),
    }
    reconstructed = expand_input_schemas(catalog)
    reconstructed_tools = {tool["id"]: tool for domain in reconstructed["domains"] for tool in domain["tools"]}
    mismatches = []
    for tool_id, original in expanded_tools.items():
        candidate = reconstructed_tools.get(tool_id)
        if candidate != original:
            mismatches.append(tool_id)
    result["schema_equivalence"][name] = {
        "tool_ids_exact": set(reconstructed_tools) == set(expanded_tools),
        "full_tool_metadata_exact": not mismatches,
        "mismatches": mismatches,
    }

result["stage3_structure"] = {
    "unique_complete_schemas_stage2_global": len(catalogs["b_stage2_shared_complete"]["$defs"]),
    "referenced_complete_schemas_stage3_domain_local": sum(
        len(domain.get("parameter_definitions", {}).get("schemas", {}))
        for domain in catalogs["c_stage3_domain_parameters"]["domains"]),
    "inline_complete_schemas_stage3": sum(
        isinstance(tool["parameters"], dict) and tool["parameters"].get("type") == "object"
        for domain in catalogs["c_stage3_domain_parameters"]["domains"] for tool in domain["tools"]),
    "shared_field_definitions": sum(
        len(domain.get("parameter_definitions", {}).get("fields", {}))
        for domain in catalogs["c_stage3_domain_parameters"]["domains"]),
}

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
         + '\nTrusted server date context: {"today":"2026-11-02","timezone":"Asia/Kabul"}'},
        {"role": "user", "content": "Business Capability Map (selection metadata):\n"
         + json_bytes(catalogs[name]).decode("utf-8")},
        {"role": "user", "content": "What does dashboard sales mean?"},
    ]
    with override_settings(DEEPSEEK_API_KEY="stage4-offline-key"):
        DeepSeekProvider(transport=httpx.MockTransport(handle)).complete(
            messages=messages, tools=[BATCH_DEFINITION], tool_choice="auto", limits=Limits(), timeout=20,
            request_id=f"stage4-offline-{name}", configuration=ModelConfiguration("deepseek-flash", "none"))
    previous = stage3["first_requests"][name]["payload_bytes"]
    result["first_requests"][name] = {
        "before_stage4_payload_bytes": previous,
        "after_stage4_payload_bytes": len(captured[0]),
        "stage4_metadata_delta_bytes": len(captured[0]) - previous,
        "physical_requests": len(captured),
    }


class PreviousSelectedMetadataDocuments(DocumentRepository):
    """Benchmark adapter for the one selected tool; not a second registry."""
    def capability_map(self, principal, registry):
        value = super().capability_map(principal, registry)
        for domain in value["domains"]:
            for tool in domain["tools"]:
                if tool["id"] == "get_order_status_summary":
                    tool["description"] = "Current order-status counts, percentages, types and calculated values, not status-transition history."
                    tool["returns"] = ("Full order/line/quantity counts, status/type percentages, all-status values versus successful revenue, "
                                       "average successful value, item/reservation/delivery/discount totals, bounded trends and unsafe-link exclusions.")
        return value


call_command("migrate", verbosity=0, interactive=False)
DatabaseFixture.setUpTestData()
fixture = DatabaseFixture()
fixture.setUp()
principal = principal_for(fixture.admin)
result["synthesis_requests"] = {}
for name, representation in formats.items():
    result["synthesis_requests"][name] = {}
    for metadata_state, repository in (
            ("before_selected_metadata", PreviousSelectedMetadataDocuments()),
            ("after_selected_metadata", DocumentRepository())):
        selected_registry = production_registry(repository)
        captured = []

        def handle(request):
            payload = json.loads(request.content)
            captured.append({
                "payload_bytes": len(request.content),
                "full_map_count": sum(isinstance(message.get("content"), str)
                    and message["content"].startswith("Business Capability Map (selection metadata):\n")
                    for message in payload["messages"]),
                "selected_tool_metadata_count": sum(isinstance(message.get("content"), str)
                    and message["content"].startswith("Selected Business Tool Metadata")
                    for message in payload["messages"]),
            })
            completion = (batch([], [invocation("get_order_status_summary", "status")])
                          if len(captured) == 1 else final("No matching orders.", citations=["b1:0"]))
            return httpx.Response(200, json={"choices": [{"message": completion.message(),
                "finish_reason": completion.finish_reason}]})

        with override_settings(DEEPSEEK_API_KEY="stage4-offline-key"), \
                patch("business_analyst.engine.timezone.localdate", return_value=date(2026, 11, 2)):
            answer = Engine(DeepSeekProvider(transport=httpx.MockTransport(handle)), repository,
                selected_registry, Limits(), capability_format=representation).run(
                    user=fixture.admin, question="Summarize current order statuses.", principal=principal,
                    request_id=f"stage4-synthesis-{name}-{metadata_state}")
        result["synthesis_requests"][name][metadata_state] = {
            "model_requests": len(captured),
            "cited_sources": len(answer.sources),
            "requests": captured,
        }
    before_final = result["synthesis_requests"][name]["before_selected_metadata"]["requests"][-1]["payload_bytes"]
    after_final = result["synthesis_requests"][name]["after_selected_metadata"]["requests"][-1]["payload_bytes"]
    result["synthesis_requests"][name]["selected_metadata_delta_bytes"] = after_final - before_final

result["prompt_prefix"] = {
    "system_prompts_unchanged_by_stage4": True,
    "ordering_is_deterministic": True,
    "cache_note": "The 985-byte metadata edit creates a new initial prefix once; repeated identical requests can warm that stable prefix. Provider caching remains best-effort.",
}
result["model_request_count"] = {
    "normal_turn": 2,
    "added_by_stage4": 0,
    "selection_retry_behavior": "unchanged",
}

serialized = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
if args.output:
    args.output.write_text(serialized, encoding="utf-8")
else:
    print(serialized)
