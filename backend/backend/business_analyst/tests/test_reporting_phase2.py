"""Deterministic Phase 2 operational and flexible reporting tests."""
import time
from datetime import date, datetime
from decimal import Decimal

from business_analyst.context import ToolContext, principal_for
from business_analyst.errors import OperationError
from business_analyst.tools import definitions
from expenses.models import Expenses
from inventory.models import Ingredient, PurchaseInvoice, PurchaseInvoiceLine, StockMovement
from inventory.services import create_purchase_invoice
from menu.models import Platter, PlatterItem
from orders.models import Order, OrderItem
from users.models import Attendance

from .schema_helpers import expand_input_schemas
from .test_reporting_tools import KABUL, ReportingFixture


class OperationalReportingToolTests(ReportingFixture):
    JAN = {"date_from": "2026-01-01", "date_to": "2026-01-31"}

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        Order.objects.filter(pk=cls.completed.pk).update(
            created_by=cls.employee, received_by=cls.employee, delivery_boy=cls.employee,
        )
        Order.objects.filter(pk=cls.delivered.pk).update(
            created_by=cls.employee, received_by=cls.employee, delivery_boy=cls.employee,
        )
        Attendance.objects.create(
            staff=cls.employee, restaurant=cls.restaurant, branch=cls.branch,
            date=date(2026, 1, 5), status="Present",
        )
        StockMovement.objects.create(
            restaurant=cls.restaurant, branch=cls.branch, ingredient=cls.ingredient,
            change_quantity="-4", movement_type="order",
        )
        movement = StockMovement.objects.filter(
            restaurant=cls.restaurant, branch=cls.branch, movement_type="order"
        ).latest("pk")
        StockMovement.objects.filter(pk=movement.pk).update(
            created_at=datetime(2026, 1, 9, 10, tzinfo=KABUL)
        )
        cls.second_purchase = create_purchase_invoice(
            {"supplier": cls.supplier.pk, "invoice_number": "P-3", "purchase_date": "2026-01-18",
             "lines": [{"ingredient": cls.ingredient.pk, "quantity": "2", "unit_price": "20"}]},
            cls.restaurant, cls.branch, cls.actor,
        )
        draft = PurchaseInvoice.objects.create(
            restaurant=cls.restaurant, branch=cls.branch, supplier=cls.supplier,
            invoice_number="DRAFT", purchase_date=date(2026, 1, 19), status="draft",
        )
        PurchaseInvoiceLine.objects.create(
            invoice=draft, ingredient=cls.ingredient, quantity="100", unit_price="99",
        )
        draft.refresh_totals_and_status()

    def test_nine_tools_register_and_metric_catalogue_is_initially_visible(self):
        reporting = [tool for tool in definitions() if tool.domain == "reporting"]
        self.assertEqual(len(reporting), 16)
        phase2_ids = {
            "get_order_peak_hours_report", "get_menu_profitability_estimates",
            "get_purchase_cost_intelligence_report", "get_inventory_cost_analysis_report",
            "get_staff_performance_report", "get_staff_compensation_report",
            "get_branch_comparison_report", "get_reporting_data_quality", "run_analytical_report",
        }
        self.assertTrue(phase2_ids.issubset({tool.id for tool in reporting}))
        supplied = self.documents.capability_map(principal_for(self.admin), self.tools)
        restored = expand_input_schemas(
            __import__("business_analyst.input_schemas", fromlist=["domain_input_schemas"])
            .domain_input_schemas(supplied)
        )
        analytical = next(tool for domain in restored["domains"] for tool in domain["tools"]
                          if tool["id"] == "run_analytical_report")
        metric_enum = analytical["parameters"]["properties"]["metrics"]["items"]["enum"]
        self.assertIn("successful_order_revenue", metric_enum)
        self.assertIn("current_stock_value", metric_enum)
        self.assertNotIn("raw_sql", metric_enum)

    def test_peak_hours_use_kabul_creation_time_success_rules_and_zero_buckets(self):
        report = self.call("get_order_peak_hours_report", group_by="hour_weekday", **self.JAN)
        self.assertEqual(report["totals"]["total_order_count"], 3)
        self.assertEqual(report["totals"]["successful_order_count"], 2)
        self.assertEqual(report["totals"]["successful_order_revenue"], "248.00")
        self.assertEqual(len(report["hours"]), 24)
        self.assertEqual(report["hours"][10]["total_order_count"], 3)
        self.assertEqual(report["hours"][0]["total_order_count"], 0)
        self.assertTrue(report["hour_weekday_combinations"])

    def test_menu_profitability_separates_revenue_current_cost_and_incomplete_costs(self):
        platter = Platter.objects.create(
            restaurant=self.restaurant, branch=self.branch, name="Half Rice Platter", price="120",
        )
        PlatterItem.objects.create(platter=platter, menu_item=self.dish, quantity="0.5")
        order = Order.objects.create(
            restaurant=self.restaurant, branch=self.branch, order_number=99,
            order_type="takeaway", name="Platter sale", status="completed",
        )
        OrderItem.objects.create(order=order, platter=platter, quantity=2, price_at_order="100")
        Order.objects.filter(pk=order.pk).update(created_at=datetime(2026, 1, 21, 10, tzinfo=KABUL))
        report = self.call(
            "get_menu_profitability_estimates", ranking="estimated_contribution", page_size=10, **self.JAN
        )
        self.assertEqual(report["totals"]["historical_net_attributed_revenue"], "430.00")
        self.assertEqual(report["totals"]["complete_cost_product_count"], 2)
        rows = {row["product"]["name"]: row for row in report["results"]}
        self.assertEqual(rows["Rice Plate"]["historical_net_attributed_revenue"], "180.00")
        # The later purchase updated the current ingredient cost to 20 AFN;
        # historical attributed revenue remains based on the saved sale price.
        self.assertEqual(rows["Rice Plate"]["estimated_cost_applied_to_sold_quantity"], "80.00")
        self.assertEqual(rows["Rice Plate"]["estimated_gross_profit_contribution"], "100.00")
        self.assertIsNone(rows["Uncosted Tea"]["current_estimated_unit_cost"])
        self.assertFalse(rows["Uncosted Tea"]["ranking"]["definitive"])
        self.assertEqual(rows["Half Rice Platter"]["current_estimated_unit_cost"], "20.00")
        self.assertEqual(rows["Half Rice Platter"]["estimated_cost_applied_to_sold_quantity"], "40.00")
        self.assertEqual(rows["Half Rice Platter"]["historical_net_attributed_revenue"], "200.00")

    def test_purchase_weighted_average_excludes_drafts_and_preserves_supplierless_shape(self):
        supplierless = PurchaseInvoice.objects.create(
            restaurant=self.restaurant, branch=self.branch, supplier=None,
            invoice_number="CASH", purchase_date=date(2026, 1, 20), status="unpaid",
        )
        PurchaseInvoiceLine.objects.create(
            invoice=supplierless, ingredient=self.ingredient, quantity="1", unit_price="15",
        )
        supplierless.refresh_totals_and_status()
        flour = Ingredient.objects.create(
            restaurant=self.restaurant, branch=self.branch, name="Flour", unit="g",
            quantity_available="0", minimum_threshold="0", cost_per_unit="0.10",
        )
        other = PurchaseInvoice.objects.create(
            restaurant=self.restaurant, branch=self.branch, supplier=self.supplier,
            invoice_number="GRAM", purchase_date=date(2026, 1, 21), status="unpaid",
        )
        PurchaseInvoiceLine.objects.create(invoice=other, ingredient=flour, quantity="100", unit_price="0.1")
        other.refresh_totals_and_status()
        report = self.call(
            "get_purchase_cost_intelligence_report", group_by="ingredient", ranking="charges", **self.JAN
        )
        row = next(row for row in report["results"] if row["ingredient"]["name"] == "Rice")
        self.assertEqual(row["purchased_quantity"], "16")
        self.assertEqual(row["invoice_line_charges"], "185.00")
        self.assertEqual(row["weighted_average_unit_price"], "11.5625")
        self.assertEqual(report["totals"]["invoice_line_charges"], "195.00")
        self.assertEqual({row["unit"] for row in report["totals"]["purchased_quantities_by_unit"]}, {"kg", "g"})
        suppliers = self.call("get_purchase_cost_intelligence_report", group_by="supplier", **self.JAN)
        self.assertTrue(any(row["supplier"] is None for row in suppliers["results"]))

    def test_inventory_analysis_keeps_present_state_and_historical_activity_distinct(self):
        adjustment = StockMovement.objects.create(
            restaurant=self.restaurant, branch=self.branch, ingredient=self.ingredient,
            change_quantity="2", movement_type="adjustment",
        )
        StockMovement.objects.filter(pk=adjustment.pk).update(
            created_at=datetime(2026, 1, 10, 10, tzinfo=KABUL)
        )
        report = self.call("get_inventory_cost_analysis_report", **self.JAN)
        self.assertEqual(report["current"]["stock_valuation"], "2300.00")
        row = report["results"][0]
        self.assertEqual(row["historical_purchased_quantity"], "15")
        self.assertEqual(row["recorded_consumption_quantity"], "4")
        self.assertEqual(row["recorded_waste_quantity"], "3")
        self.assertEqual(row["signed_adjustment_quantity"], "2")
        self.assertIsNone(row["recorded_historical_waste_cost"])
        self.assertEqual(row["current_cost_waste_estimate"], "60.00")

    def test_staff_roles_attendance_and_compensation_remain_distinct(self):
        activity = self.call("get_staff_performance_report", limit=20, **self.JAN)
        associations = {(row["association"], row["employee"]["id"]): row for row in activity["associations"]}
        self.assertEqual(associations[("created", self.employee.pk)]["order_count"], 2)
        self.assertEqual(associations[("delivery", self.employee.pk)]["successful_order_count"], 1)
        self.assertEqual(activity["attendance"][0]["present"], 1)

        compensation = self.call("get_staff_compensation_report", **self.JAN)
        self.assertEqual(compensation["totals"]["earned_payroll_expense"], "180.00")
        self.assertEqual(compensation["totals"]["recorded_salary_payments"], "50.00")
        self.assertEqual(compensation["totals"]["issued_advances"], "20.00")
        self.assertEqual(compensation["totals"]["applied_advances"], "20.00")
        self.assertEqual(compensation["totals"]["current_outstanding_approved_salary"], "110.00")
        with_activity = self.call(
            "get_staff_compensation_report", include_operational_activity=True, **self.JAN
        )
        self.assertIsNotNone(with_activity["operational_activity"])
        self.assertEqual(with_activity["operational_activity"]["ranking_metric"], "order_count")

    def test_branch_comparison_authorizes_every_branch_and_excludes_foreign_tenant(self):
        report = self.call(
            "get_branch_comparison_report", branch_ids=[self.branch.pk, self.second_branch.pk],
            metrics=["successful_order_revenue", "successful_order_count"],
            ranking_metric="successful_order_revenue", **self.JAN,
        )
        self.assertEqual({row["branch"]["id"] for row in report["branches"]}, {self.branch.pk, self.second_branch.pk})
        self.assertEqual(report["combined_totals"]["successful_order_count"], 3)
        self.assertNotIn("Foreign", str(report))
        incomplete = self.call(
            "get_branch_comparison_report", branch_ids=[self.branch.pk, self.second_branch.pk],
            metrics=["estimated_cogs"], **self.JAN,
        )
        self.assertIsNone(incomplete["combined_totals"]["estimated_cogs"])
        self.assertTrue(all(not row["coverage"]["estimated_cost_metrics_complete"] for row in incomplete["branches"]))
        with self.assertRaises(OperationError) as caught:
            self.call(
                "get_branch_comparison_report", user=self.branch_admin,
                branch_ids=[self.branch.pk, self.second_branch.pk],
                metrics=["successful_order_count"], **self.JAN,
            )
        self.assertEqual(caught.exception.code, "PERMISSION_DENIED")

    def test_data_quality_is_read_only_and_marks_known_cost_limitations(self):
        report = self.call("get_reporting_data_quality", **self.JAN)
        findings = {row["finding_id"]: row for row in report["findings"]}
        self.assertIn("menu_cost_incomplete", findings)
        self.assertIn("draft_purchases_excluded", findings)
        self.assertIn("historical_cost_snapshots_unavailable", findings)
        self.assertFalse(findings["draft_purchases_excluded"]["prevents_calculation"])

    def test_flexible_analytics_combines_compatible_metrics_and_rejects_unsafe_contracts(self):
        report = self.call(
            "run_analytical_report", metrics=["successful_order_revenue", "successful_order_count"],
            dimensions=["month"], sort={"metric": "successful_order_revenue", "direction": "desc"}, **self.JAN,
        )
        self.assertEqual(report["total_group_count"], 1)
        self.assertEqual(report["rows"][0]["metrics"]["successful_order_revenue"], "248.00")
        self.assertEqual(report["rows"][0]["metrics"]["successful_order_count"], 2)
        self.assertEqual(report["totals"]["successful_order_revenue"], "248.00")

        mixed = self.call(
            "run_analytical_report", metrics=["successful_order_revenue", "payroll_expense", "contractor_expense"],
            dimensions=["month"], **self.JAN,
        )
        self.assertEqual(mixed["rows"][0]["metrics"]["payroll_expense"], "180.00")
        self.assertEqual(mixed["rows"][0]["metrics"]["contractor_expense"], "110.00")
        branch = self.call(
            "run_analytical_report", metrics=["successful_order_revenue", "successful_order_count"],
            dimensions=["branch"], filters={"branch_ids": [self.branch.pk, self.second_branch.pk]}, **self.JAN,
        )
        self.assertEqual(branch["total_group_count"], 2)
        self.assertEqual(branch["totals"]["successful_order_count"], 3)
        current = self.call(
            "run_analytical_report", metrics=["current_stock_value"], dimensions=["ingredient"],
        )
        self.assertIsNone(current["period"]["date_from"])
        self.assertEqual(current["totals"]["current_stock_value"], "2300.00")
        bounded = self.call(
            "run_analytical_report", metrics=["menu_net_sales_revenue"], dimensions=["product"],
            limit=1, **self.JAN,
        )
        self.assertEqual(bounded["returned_group_count"], 1)
        self.assertEqual(bounded["total_group_count"], 2)
        self.assertEqual(bounded["totals"]["menu_net_sales_revenue"], "230.00")
        Expenses.objects.create(
            restaurant=self.restaurant, branch=self.branch, name="February fee",
            amount="5", currency="AFN", exchange_rate="1", date=date(2026, 2, 1),
        )
        zero_filled = self.call(
            "run_analytical_report",
            metrics=["successful_order_revenue", "ordinary_expense"], dimensions=["month"],
            date_from="2026-01-01", date_to="2026-02-28",
        )
        february = next(row for row in zero_filled["rows"] if row["dimensions"]["month"] == "2026-02-01")
        self.assertEqual(february["metrics"]["successful_order_revenue"], "0.00")
        self.assertEqual(zero_filled["totals"]["successful_order_revenue"], "248.00")
        for parameters in (
            {"metrics": ["unsupported_metric"], "dimensions": ["month"], **self.JAN},
            {"metrics": ["successful_order_revenue"], "dimensions": ["ingredient"], **self.JAN},
            {"metrics": ["purchased_quantity"], "dimensions": ["month"], **self.JAN},
            {"metrics": ["current_stock_value"], "dimensions": ["ingredient"], **self.JAN},
        ):
            with self.assertRaises(OperationError):
                self.call("run_analytical_report", **parameters)
        with self.assertRaises(OperationError):
            self.call(
                "run_analytical_report", metrics=["successful_order_revenue"], dimensions=["month"],
                filters={"raw_lookup": "status__in"}, **self.JAN,
            )

    def test_metric_permissions_fail_closed(self):
        tool = self.tools.get("run_analytical_report")
        parameters = self.tools.validate_parameters(tool, {
            "metrics": ["payroll_expense"], "dimensions": ["month"], **self.JAN,
        })
        context = ToolContext(principal_for(self.inventory_manager), time.monotonic() + 30)
        with self.assertRaises(OperationError) as caught:
            tool.handler(context, parameters)
        self.assertEqual(caught.exception.code, "PERMISSION_DENIED")
