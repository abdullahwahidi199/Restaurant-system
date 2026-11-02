"""Stage 4 selection metadata is explicit without changing real contracts."""
import hashlib
import json
from collections import defaultdict
from pathlib import Path

from django.test import SimpleTestCase

from business_analyst.registry import json_bytes
from business_analyst.tools import definitions
from .stage4_metadata import STAGE4_METADATA_TOOL_IDS


FIXTURE = Path(__file__).with_name("fixtures") / "stage4_tool_metadata.sha256.json"


class Stage4ToolMetadataTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.tools = {tool.id: tool for tool in definitions()}

    def test_exact_reviewed_stage4_metadata(self):
        expected = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(set(expected), STAGE4_METADATA_TOOL_IDS)
        for tool_id, fields in expected.items():
            tool = self.tools[tool_id]
            for field, digest in fields.items():
                with self.subTest(tool=tool_id, field=field):
                    self.assertEqual(hashlib.sha256(json_bytes(getattr(tool, field))).hexdigest(), digest)

    def test_descriptions_are_unique_and_only_list_returns_remain_shared(self):
        self.assertEqual(len(self.tools), 155)
        by_description = defaultdict(list)
        by_returns = defaultdict(list)
        for tool in self.tools.values():
            by_description[tool.description].append(tool.id)
            by_returns[tool.returns].append(tool.id)
        self.assertEqual([ids for ids in by_description.values() if len(ids) > 1], [])
        duplicate_returns = {frozenset(ids) for ids in by_returns.values() if len(ids) > 1}
        self.assertEqual(duplicate_returns, {
            frozenset({"list_orders", "list_active_orders", "list_reservation_orders", "list_discount_card_orders"}),
            frozenset({"list_order_items", "list_cancelled_order_items"}),
        })

    def test_overlap_groups_keep_identical_schemas_and_outputs(self):
        groups = (
            ("get_menu_item_details", "get_menu_item_summary"),
            ("get_platter_details", "get_platter_summary"),
            ("get_orders_summary", "get_order_status_summary", "get_order_type_summary",
             "get_order_sales_summary", "get_order_charges_summary", "get_order_fulfillment_summary"),
            ("get_reservations_summary", "get_reservation_financial_summary", "get_reservation_guest_demand_summary"),
            ("get_staff_attendance_summary", "get_attendance_summary"),
            ("get_payroll_records_summary", "get_payroll_cost_summary",
             "get_outstanding_salaries_summary", "get_payroll_status_summary"),
        )
        for group in groups:
            parameters = [self.tools[tool_id].parameters for tool_id in group]
            outputs = [self.tools[tool_id].output for tool_id in group]
            with self.subTest(group=group):
                self.assertTrue(all(value == parameters[0] for value in parameters[1:]))
                self.assertTrue(all(value == outputs[0] for value in outputs[1:]))
                self.assertEqual(len({self.tools[tool_id].description for tool_id in group}), len(group))
                self.assertEqual(len({self.tools[tool_id].returns for tool_id in group}), len(group))
