from django.test import SimpleTestCase

from business_analyst.evidence import compact_batch_result, compact_tool_output, evidence_metrics
from business_analyst.registry import json_bytes


class EvidenceCompactionTests(SimpleTestCase):
    def test_ranked_rows_are_bounded_without_changing_totals_precision_or_missing_costs(self):
        rows = [{
            "ranking": index + 1,
            "product": {"id": index + 1, "name": f"Product {index + 1}", "type": "dish"},
            "successful_sold_quantity": index + 1,
            "historical_net_attributed_revenue": f"{index + 1}.123456",
            "estimated_gross_profit_contribution": None if index == 3 else f"{index}.000001",
            "estimated_margin_percentage": None if index == 3 else "12.345678",
            "cost_complete": index != 3,
            "cost_warnings": ["missing recipe cost"] if index == 3 else [],
        } for index in range(20)]
        output = {
            "report_type": "menu_profitability_estimates",
            "currency": "AFN",
            "date_basis": "Inclusive Kabul order creation dates; current recipe costs.",
            "period": {"date_from": "2026-10-01", "date_to": "2026-10-31"},
            "pagination": {"page": 1, "page_size": 20, "total": 200, "has_more": True},
            "totals": {
                "historical_net_attributed_revenue": "999999.123456",
                "estimated_cogs_for_complete_products": "456789.000001",
                "cost_coverage_complete": False,
                "incomplete_cost_product_count": 1,
            },
            "limitations": ["Missing costs are not treated as zero."],
            "results": rows,
        }
        compact = compact_tool_output(
            "get_menu_profitability_estimates", output, {"page_size": 20}, detail_rows=10)
        self.assertEqual(compact["totals"], output["totals"])
        self.assertEqual(compact["period"], output["period"])
        self.assertEqual(compact["date_basis"], output["date_basis"])
        self.assertEqual(compact["pagination"], output["pagination"])
        self.assertEqual(len(compact["results"]), 10)
        self.assertEqual([row["ranking"] for row in compact["results"]], list(range(1, 11)))
        self.assertIsNone(compact["results"][3]["estimated_gross_profit_contribution"])
        self.assertEqual(compact["results"][0]["historical_net_attributed_revenue"], "1.123456")
        disclosure = compact["evidence_compaction"]["detail_rows"][0]
        self.assertEqual((disclosure["available_rows_in_tool_result"], disclosure["included_rows"],
                          disclosure["omitted_rows"]), (20, 10, 10))

    def test_nested_rows_and_incompatible_units_remain_structured(self):
        output = {
            "report_type": "purchase_cost_intelligence",
            "currency": "AFN",
            "period": {"date_from": "2026-09-01", "date_to": "2026-10-31"},
            "totals": {"invoice_line_charges": "700.000000", "purchased_quantities_by_unit": [
                {"unit": "kg", "quantity": "3.500000"},
                {"unit": "pcs", "quantity": "9.000000"},
            ]},
            "pagination": {"page": 1, "page_size": 20, "total": 40, "has_more": True},
            "results": [{"ingredient": {"id": i}, "weighted_average_unit_price": f"{i}.000001",
                         "purchased_quantity": {"unit": "kg", "quantity": f"{i}.500000"}}
                        for i in range(20)],
            "limitations": ["Units are never combined without compatible conversion."],
        }
        result = {"batch_id": "b1", "results": [{
            "evidence_id": "b1:0", "kind": "tool", "id": "get_purchase_cost_intelligence_report", "ok": True,
            "data": {"tool_id": "get_purchase_cost_intelligence_report", "invocation_id": "purchase",
                     "knowledge_ids": ["admin_reports_shared_period_rules"], "executed_at": "2026-11-02T00:00:00Z",
                     "output": output},
        }]}
        compact = compact_batch_result(result, {"purchase": {"page_size": 20}}, detail_rows=5)
        projected = compact["results"][0]["data"]["output"]
        self.assertEqual(projected["totals"]["purchased_quantities_by_unit"], output["totals"]["purchased_quantities_by_unit"])
        self.assertEqual(len(projected["results"]), 5)
        self.assertEqual(compact["results"][0]["evidence_id"], "b1:0")
        metrics = evidence_metrics(result, compact)
        self.assertLess(metrics["compact_result_bytes"], metrics["full_result_bytes"])
        self.assertEqual(metrics["successful_evidence_count"], 1)
        self.assertEqual(json_bytes(projected["totals"]), json_bytes(output["totals"]))
