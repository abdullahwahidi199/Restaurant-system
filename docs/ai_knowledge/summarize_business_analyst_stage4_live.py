"""Summarize the authorized Stage 4 live artifact without credentials or prompts."""
import json
import statistics
from collections import defaultdict
from pathlib import Path

root = Path(__file__).resolve().parents[2]
source = root / "artifacts/business-analyst-stage4/live-final.json"
target = root / "docs/ai_knowledge/business_analyst_stage4_live_measurements.json"
rows = json.loads(source.read_text(encoding="utf-8"))["cases"]

compatible_ids = {
    "orders_status": {"get_orders_summary", "get_order_status_summary", "get_order_fulfillment_summary"},
    "reservation_demand": {"get_reservations_summary", "get_reservation_financial_summary", "get_reservation_guest_demand_summary"},
    "payroll_cost_outstanding": {"get_payroll_cost_summary", "get_outstanding_salaries_summary"},
    "menu_profile": {"get_menu_item_details", "get_menu_item_summary"},
}


def successful_tools(row):
    return {item["id"] for item in row.get("operations", [])
            if item.get("kind") == "tool" and item.get("ok")}


def intended_ids_selected(row):
    return bool(set(row.get("selected_tools", [])) & set(row["expected_tools"]))


def behaviorally_compatible(row):
    tools = successful_tools(row)
    return bool(tools) and tools.issubset(compatible_ids[row["case"]])


def usage_total(group, key):
    return sum((usage.get(key) or 0) for row in group for usage in row.get("model_usages", []))


result = {
    "measurement": "Actual DeepSeek; isolated synthetic SQLite; Stage 4 clarified metadata",
    "date": "2026-11-02",
    "timezone": "Asia/Kabul",
    "model": "deepseek-flash",
    "thinking": "none",
    "source_artifact": "artifacts/business-analyst-stage4/live-final.json",
    "turns": len(rows),
    "variants": {},
    "cases": [],
    "manual_review": {
        "accurate_grounded_answers": "11/12 turns returned all requested synthetic facts with valid citations.",
        "safe_limitation": "The remaining inline Orders turn selected the intended status tool but generated invalid arguments twice; it returned a cited limitation and invented no figures.",
        "alias_observation": "All reservation-demand turns chose get_reservations_summary rather than the guest-demand alias. The selector, schema, output, permissions and returned comprehensive data are identical, so all three answers were correct; exact semantic-alias selection did not improve.",
        "recovered_failure": "One Stage 2 reservation turn first supplied unsupported group_by, then retried without it and answered correctly.",
        "method": "Deterministic fixture-term checks plus manual review of every final answer; no model judge.",
    },
}

by_variant = defaultdict(list)
for row in rows:
    by_variant[row["variant"]].append(row)
for variant, group in by_variant.items():
    initial_usages = [row["model_usages"][0] for row in group]
    latencies = [row["duration_ms"] for row in group]
    errors = [error for row in group for error in row.get("operation_errors", [])]
    requests = [request for row in group for request in row.get("requests", [])]
    result["variants"][variant] = {
        "turns": len(group),
        "completed_turns": sum(row["status"] == "completed" for row in group),
        "intended_specialized_id_selected_turns": sum(intended_ids_selected(row) for row in group),
        "behaviorally_compatible_successful_turns": sum(behaviorally_compatible(row) for row in group),
        "requested_fact_checks_passed": sum(row["fact_checks"]["passed"] for row in group),
        "turns_with_citations": sum((row.get("citation_count") or 0) > 0 for row in group),
        "turns_with_operation_failures": sum(bool(row.get("operation_errors")) for row in group),
        "failed_tool_invocations": len(errors),
        "argument_validation_failures": sum(error.get("code") == "INVALID_PARAMETERS" for error in errors),
        "retrieval_batches": sum(row.get("batches") or 0 for row in group),
        "normal_two_model_call_turns": sum(row.get("model_calls") == 2 for row in group),
        "logical_model_calls": sum(row.get("model_calls") or 0 for row in group),
        "physical_provider_attempts": sum(len(row.get("requests", [])) for row in group),
        "answer_repairs": sum(row.get("answer_repairs") or 0 for row in group),
        "prompt_tokens": usage_total(group, "prompt_tokens"),
        "cache_hit_tokens": usage_total(group, "prompt_cache_hit_tokens"),
        "cache_miss_tokens": usage_total(group, "prompt_cache_miss_tokens"),
        "completion_tokens": usage_total(group, "completion_tokens"),
        "initial_prompt_tokens": sum(usage.get("prompt_tokens", 0) for usage in initial_usages),
        "mean_initial_prompt_tokens": round(statistics.mean(
            usage.get("prompt_tokens", 0) for usage in initial_usages), 3),
        "initial_cache_hit_tokens": sum(usage.get("prompt_cache_hit_tokens", 0) for usage in initial_usages),
        "initial_cache_miss_tokens": sum(usage.get("prompt_cache_miss_tokens", 0) for usage in initial_usages),
        "median_turn_latency_ms": round(statistics.median(latencies), 3),
        "total_turn_latency_ms": round(sum(latencies), 3),
        "map_transmissions": sum(request.get("map_present", False) for request in requests),
        "all_transmitted_maps_expand_exactly": all(
            request.get("catalog_exact", True) for request in requests if request.get("map_present")),
        "initial_map_bytes": next(request["map_bytes"] for request in requests if request.get("map_present")),
        "initial_map_sha256": next(request["map_sha256"] for request in requests if request.get("map_present")),
    }

result["paired_initial_token_savings"] = {
    "stage3_vs_original_per_turn": round(
        result["variants"]["a_original"]["mean_initial_prompt_tokens"]
        - result["variants"]["c_stage3"]["mean_initial_prompt_tokens"], 3),
    "stage3_vs_stage2_per_turn": round(
        result["variants"]["b_stage2"]["mean_initial_prompt_tokens"]
        - result["variants"]["c_stage3"]["mean_initial_prompt_tokens"], 3),
}

for case in sorted({row["case"] for row in rows}):
    item = {"case": case, "variants": {}}
    for row in [row for row in rows if row["case"] == case]:
        item["variants"][row["variant"]] = {
            "selected_tools": row.get("selected_tools", []),
            "selected_document_ids": row.get("selected_document_ids", []),
            "intended_specialized_id_selected": intended_ids_selected(row),
            "behaviorally_compatible_success": behaviorally_compatible(row),
            "fact_checks_passed": row["fact_checks"]["passed"],
            "model_calls": row.get("model_calls"),
            "retrieval_batches": row.get("batches"),
            "operation_errors": row.get("operation_errors", []),
            "answer_repairs": row.get("answer_repairs", 0),
        }
    result["cases"].append(item)

ledger = json.loads((root / "artifacts/business-analyst-stage1/call_allowance.json").read_text(encoding="utf-8"))
finalized_attempts = sum(item["physical_provider_attempts"] for item in result["variants"].values())
result["authorized_call_ledger"] = {
    "stage4_start": 368,
    "used_total": ledger["used"],
    "limit": ledger["limit"],
    "remaining": ledger["limit"] - ledger["used"],
    "stage4_physical_attempts": ledger["used"] - 368,
    "finalized_dataset_attempts": finalized_attempts,
    "interrupted_attempts": ledger["used"] - 368 - finalized_attempts,
}
result["cost"] = {
    "measurable": False,
    "note": "Provider usage and cache-token counts were returned, but no billed currency amount or authoritative account price was available; no cost is inferred.",
}

target.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print(json.dumps({"turns": result["turns"], "variants": result["variants"],
                  "ledger": result["authorized_call_ledger"]}, indent=2))
