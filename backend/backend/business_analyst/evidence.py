"""Deterministic structured evidence projection for model context."""
import copy

from .registry import json_bytes


TOOL_DETAIL_PATHS = {
    "get_menu_sales_summary": (("categories", "results"),),
    "get_menu_profitability_estimates": (("results",),),
    "get_purchase_cost_intelligence_report": (("results",),),
    "get_inventory_cost_analysis_report": (("results",),),
    "get_staff_performance_report": (("associations",), ("attendance",)),
    "get_staff_compensation_report": (("results",),),
    "get_suppliers_summary": (("purchases", "ingredients", "results"),
                              ("supplier_ranking", "results")),
}

MINIMAL_DROP_PATHS = {
    "get_menu_sales_summary": (("categories",),),
    "get_order_peak_hours_report": (("hours",), ("hour_weekday_combinations",)),
    "get_suppliers_summary": (("purchases", "ingredients"),),
}


def _get_path(value, path):
    current = value
    for key in path:
        if not isinstance(current, dict) or key not in current:
            return None
        current = current[key]
    return current


def _drop_path(value, path):
    current = value
    for key in path[:-1]:
        if not isinstance(current, dict) or key not in current:
            return
        current = current[key]
    if isinstance(current, dict):
        current.pop(path[-1], None)


def compact_tool_output(tool_id, output, parameters, *, detail_rows, minimal=False):
    """Project validated structured output without recomputing any values."""
    compact = copy.deepcopy(output)
    disclosures = []
    requested_page_size = parameters.get("page_size") if isinstance(parameters, dict) else None
    row_limit = min(detail_rows, requested_page_size) if type(requested_page_size) is int else detail_rows
    row_limit = max(1, row_limit)
    paths = list(TOOL_DETAIL_PATHS.get(tool_id, ()))
    if isinstance(compact, dict) and isinstance(compact.get("results"), list) and ("results",) not in paths:
        paths.append(("results",))
    for path in paths:
        rows = _get_path(compact, path)
        if isinstance(rows, list) and len(rows) > row_limit:
            available = len(rows)
            parent = compact
            for key in path[:-1]:
                parent = parent[key]
            parent[path[-1]] = rows[:row_limit]
            disclosures.append({
                "path": ".".join(path),
                "available_rows_in_tool_result": available,
                "included_rows": row_limit,
                "omitted_rows": available - row_limit,
                "selection": "first rows in the validated tool's requested ranking/order",
            })
    if minimal:
        for path in MINIMAL_DROP_PATHS.get(tool_id, ()):
            value = _get_path(compact, path)
            if value is not None:
                count = len(value) if isinstance(value, list) else (
                    len(value.get("results", [])) if isinstance(value, dict) else None)
                _drop_path(compact, path)
                disclosures.append({
                    "path": ".".join(path),
                    "available_rows_in_tool_result": count,
                    "included_rows": 0,
                    "omitted_rows": count,
                    "selection": "omitted from minimal model evidence; authoritative totals retained",
                })
    if disclosures:
        compact["evidence_compaction"] = {
            "totals_preserved": True,
            "financial_values_recomputed": False,
            "detail_rows": disclosures,
        }
    return compact


def compact_batch_result(result, parameters_by_invocation, *, detail_rows, minimal=False):
    compact = {key: copy.deepcopy(value) for key, value in result.items() if key != "results"}
    compact["results"] = []
    for item in result.get("results", []):
        projected = copy.deepcopy(item)
        if item.get("ok") and item.get("kind") == "tool":
            data = projected.get("data", {})
            invocation_id = data.get("invocation_id")
            parameters = parameters_by_invocation.get(invocation_id, {})
            data["output"] = compact_tool_output(
                data.get("tool_id", item.get("id")), data.get("output"), parameters,
                detail_rows=detail_rows, minimal=minimal,
            )
        compact["results"].append(projected)
    return compact


def evidence_metrics(full, compact):
    document_bytes = tool_bytes = successful = 0
    for item in full.get("results", []):
        if not item.get("ok"):
            continue
        successful += 1
        data = item.get("data", {})
        if item.get("kind") == "document":
            document_bytes += len((data.get("content") or "").encode("utf-8"))
        elif item.get("kind") == "tool":
            tool_bytes += len(json_bytes(data.get("output")))
    return {
        "full_result_bytes": len(json_bytes(full)),
        "compact_result_bytes": len(json_bytes(compact)),
        "document_content_bytes": document_bytes,
        "tool_output_bytes": tool_bytes,
        "successful_evidence_count": successful,
        "failed_operation_count": sum(not item.get("ok") for item in full.get("results", [])),
        "omitted_operation_count": len(full.get("omitted_operations", [])),
        "deduplicated_operation_count": len(full.get("deduplicated_operations", [])),
    }


def essential_tool_projection(output):
    """Small exact-value projection for the no-model emergency fallback."""
    keys = (
        "report_type", "reconciliation_type", "period", "currency", "date_basis",
        "metrics", "totals", "current", "categories",
        "combined_current_outstanding_obligations", "sales_based_inflow_proxy",
        "outflows", "inflow_proxy_less_outflows", "coverage", "data_quality",
        "data_quality_warnings", "limitations", "pagination",
    )
    return {key: copy.deepcopy(output[key]) for key in keys if key in output}
