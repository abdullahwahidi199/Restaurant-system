import json
from dataclasses import replace

from ai_assistant.model_configuration import ModelConfiguration
from ai_assistant.testing import ScriptedProvider

from business_analyst.config import Limits
from business_analyst.context import principal_for
from business_analyst.engine import Engine
from .helpers import DatabaseFixture, batch, definition, final, invocation


MAP_PREFIX = "Business Capability Map (selection metadata):\n"


class LargeReportOrchestrationTests(DatabaseFixture):
    def synthetic_tool(self):
        parameters = {
            "type": "object", "additionalProperties": False, "required": ["segment"],
            "properties": {"segment": {"type": "integer", "minimum": 0, "maximum": 100}},
        }
        output = {
            "type": "object", "additionalProperties": False,
            "required": ["report_type", "currency", "date_basis", "period", "metrics", "coverage",
                         "limitations", "pagination", "results"],
            "properties": {
                "report_type": {"type": "string"},
                "currency": {"type": "string"},
                "date_basis": {"type": "string"},
                "period": {"type": "object", "additionalProperties": False,
                           "required": ["date_from", "date_to"],
                           "properties": {"date_from": {"type": "string"}, "date_to": {"type": "string"}}},
                "metrics": {"type": "object", "additionalProperties": False,
                            "required": ["revenue", "estimated_cost"],
                            "properties": {"revenue": {"type": "string"}, "estimated_cost": {"type": ["string", "null"]}}},
                "coverage": {"type": "object", "additionalProperties": False,
                             "required": ["complete", "warning"],
                             "properties": {"complete": {"type": "boolean"}, "warning": {"type": "string"}}},
                "limitations": {"type": "array", "items": {"type": "string"}},
                "pagination": {"type": "object", "additionalProperties": False,
                               "required": ["page", "page_size", "total", "has_more"],
                               "properties": {"page": {"type": "integer"}, "page_size": {"type": "integer"},
                                              "total": {"type": "integer"}, "has_more": {"type": "boolean"}}},
                "results": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                            "required": ["rank", "amount", "unit", "label"],
                            "properties": {"rank": {"type": "integer"}, "amount": {"type": "string"},
                                           "unit": {"type": "string"}, "label": {"type": "string"}}}},
            },
        }

        def handler(context, params):
            segment = params["segment"]
            return {
                "report_type": "synthetic_comprehensive_segment",
                "currency": "AFN",
                "date_basis": "Inclusive synthetic period; current costs remain estimates.",
                "period": {"date_from": "2026-05-01", "date_to": "2026-10-31"},
                "metrics": {"revenue": f"{segment}.123456", "estimated_cost": None if segment == 3 else f"{segment}.000001"},
                "coverage": {"complete": segment != 3, "warning": "Missing cost remains missing, never zero."},
                "limitations": ["Synthetic fixture only; values preserve six-decimal strings."],
                "pagination": {"page": 1, "page_size": 50, "total": 50, "has_more": False},
                "results": [{"rank": index + 1, "amount": f"{segment}.{index:06d}", "unit": "AFN",
                             "label": (f"Segment {segment} ranked row {index} " + "x" * 120)}
                            for index in range(50)],
            }

        return definition(id="get_synthetic_comprehensive_report", domain="reporting",
                          parameters=parameters, output=output, handler=handler,
                          returns="Complete synthetic totals plus ranked detail rows.")

    def test_two_full_batches_compact_into_supported_partial_synthesis(self):
        documents = list(self.documents.catalog)
        first_tools = [invocation("get_synthetic_comprehensive_report", f"first_{index}", segment=index)
                       for index in range(16)]
        second_tools = [invocation("get_synthetic_comprehensive_report", f"second_{index}", segment=16 + index)
                        for index in range(16)]
        first = batch(documents[:13], first_tools, call_id="large_first")
        second = batch(documents[13:19], second_tools, call_id="large_second")

        def synthesis(request):
            self.assertEqual(request["tools"], [])
            self.assertEqual(request["tool_choice"], "none")
            self.assertFalse(any(message.get("content", "").startswith(MAP_PREFIX)
                                 for message in request["messages"]))
            serialized = json.dumps(request["messages"])
            self.assertIn("evidence_compaction", serialized)
            self.assertIn("remaining_operation_budget_reserved_for_synthesis", json.dumps(events))
            return final("A verified partial comprehensive report was produced; omitted work is identified.",
                         citations=["b1:0", "b2:0"])

        provider = ScriptedProvider([first, second, synthesis])
        events = []
        limits = replace(Limits(), evidence_bytes=320000, turn_seconds=120)
        answer = Engine(provider, self.documents, self.registry(self.synthetic_tool()), limits,
                        audit=lambda event, metadata: events.append((event, metadata))).run(
            user=self.admin,
            question="Produce the complete six-month cross-domain restaurant audit and report any omitted work.",
            principal=principal_for(self.admin),
            request_id="large-report-context-regression",
            configuration=ModelConfiguration("deepseek-v4-pro", "none"),
        )
        self.assertEqual(len(provider.requests), 3)
        self.assertEqual(sum(event == "operation_finished" for event, _ in events), 28)
        self.assertEqual(len(answer.sources), 2)
        budgets = [metadata for event, metadata in events if event == "context_budget"]
        self.assertEqual(len(budgets), 3)
        self.assertTrue(budgets[-1]["fits"])
        self.assertFalse(budgets[-1]["full_capability_map_included"])
        self.assertEqual(budgets[-1]["context_mode"], "compact_final_synthesis")
        truncated = [metadata for event, metadata in events if event == "batch_truncated"]
        self.assertEqual(truncated[-1]["reserved_operations"], 4)
        self.assertEqual(truncated[-1]["executed_operations"], 12)
        compacted = [metadata for event, metadata in events if event == "evidence_compacted"]
        self.assertEqual(len(compacted), 2)
        self.assertTrue(all(row["compact_result_bytes"] < row["full_result_bytes"] for row in compacted))
