"""Deterministic Phase 1 financial reporting and orchestration tests."""
import json
import time
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from ai_assistant.testing import ScriptedProvider
from business_analyst.config import Limits
from business_analyst.context import ToolContext, principal_for
from business_analyst.errors import OperationError
from business_analyst.executor import BatchExecutor
from business_analyst.models import TurnAudit
from business_analyst.registry import production_registry
from business_analyst.service import ConversationService
from business_analyst.tools import definitions
from contractors.models import Contractor, ContractorInvoiceLine, ContractorPayment, ContractorInvoice
from expenses.models import Expenses
from inventory.models import (
    Ingredient, MenuItemIngredient, StockMovement, Supplier, SupplierPayment,
)
from inventory.services import create_purchase_invoice, create_supplier_payment
from menu.models import Category, MenuItem
from orders.models import Order, OrderItem
from users.models import Payroll, PayrollPayment, SalaryAdvance, Staff

from .helpers import DatabaseFixture, batch, evidence_batches, final, invocation
from .schema_helpers import expand_input_schemas


KABUL = ZoneInfo("Asia/Kabul")


class ReportingFixture(DatabaseFixture):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.actor = Staff.objects.get(user=cls.admin)
        cls.finance = cls.staff_user("report-finance", "FinanceManager", "0712222001")
        cls.inventory_manager = cls.staff_user("report-inventory", "InventoryManager", "0712222002")

        category = Category.objects.create(
            restaurant=cls.restaurant, branch=cls.branch, name="Meals"
        )
        cls.ingredient = Ingredient.objects.create(
            restaurant=cls.restaurant, branch=cls.branch, name="Rice", unit="kg",
            quantity_available="100", minimum_threshold="1", cost_per_unit="10",
        )
        cls.dish = MenuItem.objects.create(
            restaurant=cls.restaurant, branch=cls.branch, category=category,
            name="Rice Plate", price="100",
        )
        MenuItemIngredient.objects.create(
            menu_item=cls.dish, ingredient=cls.ingredient, quantity_required="2"
        )
        cls.uncosted = MenuItem.objects.create(
            restaurant=cls.restaurant, branch=cls.branch, category=category,
            name="Uncosted Tea", price="50",
        )

        def order(product, status, quantity, number, *, order_type="takeaway", fee="0", branch=None, restaurant=None):
            restaurant = restaurant or cls.restaurant
            branch = branch or cls.branch
            row = Order.objects.create(
                restaurant=restaurant, branch=branch, order_number=number,
                order_type=order_type, name=f"Synthetic {number}", status=status,
                delivery_fee=fee, discount_percent="10" if fee != "0" else "0",
            )
            OrderItem.objects.create(order=row, menu_item=product, quantity=quantity)
            return row

        cls.completed = order(cls.dish, "completed", 2, 1, order_type="delivery", fee="20")
        cls.delivered = order(cls.uncosted, "delivered", 1, 2)
        cls.pending = order(cls.dish, "pending", 9, 3)
        for row, day in ((cls.completed, 5), (cls.delivered, 20), (cls.pending, 10)):
            Order.objects.filter(pk=row.pk).update(
                created_at=datetime(2026, 1, day, 10, tzinfo=KABUL)
            )

        # Same-restaurant different-branch records and foreign-restaurant rows
        # must never enter active-branch aggregates.
        second_category = Category.objects.create(
            restaurant=cls.restaurant, branch=cls.second_branch, name="Private Two"
        )
        second_dish = MenuItem.objects.create(
            restaurant=cls.restaurant, branch=cls.second_branch,
            category=second_category, name="Private Two Dish", price="9999",
        )
        second_order = order(second_dish, "completed", 1, 4, branch=cls.second_branch)
        Order.objects.filter(pk=second_order.pk).update(
            created_at=datetime(2026, 1, 6, 10, tzinfo=KABUL)
        )

        Expenses.objects.create(
            restaurant=cls.restaurant, branch=cls.branch, name="Fuel",
            amount=Decimal("1"), currency="USD", exchange_rate=Decimal("70"), date=date(2026, 1, 15),
        )
        Expenses.objects.create(
            restaurant=cls.restaurant, branch=cls.second_branch, name="Private expense",
            amount=Decimal("9999"), currency="AFN", exchange_rate=Decimal("1"), date=date(2026, 1, 15),
        )
        Expenses.objects.create(
            restaurant=cls.foreign_restaurant, branch=cls.foreign_branch, name="Foreign expense",
            amount=Decimal("8888"), currency="AFN", exchange_rate=Decimal("1"), date=date(2026, 1, 15),
        )

        waste = StockMovement.objects.create(
            restaurant=cls.restaurant, branch=cls.branch, ingredient=cls.ingredient,
            change_quantity="-3", movement_type="waste",
        )
        StockMovement.objects.filter(pk=waste.pk).update(
            created_at=datetime(2026, 1, 12, 10, tzinfo=KABUL)
        )

        cls.supplier = Supplier.objects.create(
            restaurant=cls.restaurant, branch=cls.branch, name="Main Supplier"
        )
        cls.credit_supplier = Supplier.objects.create(
            restaurant=cls.restaurant, branch=cls.branch, name="Overpaid Supplier"
        )
        cls.purchase = create_purchase_invoice(
            {"supplier": cls.supplier.pk, "invoice_number": "P-1", "purchase_date": "2026-01-02",
             "lines": [{"ingredient": cls.ingredient.pk, "quantity": "12", "unit_price": "10"}]},
            cls.restaurant, cls.branch, cls.actor,
        )
        create_supplier_payment(
            {"supplier": cls.supplier.pk, "purchase_invoice": cls.purchase.pk,
             "date": "2026-01-10", "amount": "20", "payment_method": "bank_transfer"},
            cls.restaurant, cls.branch, cls.actor,
        )
        credit_invoice = create_purchase_invoice(
            {"supplier": cls.credit_supplier.pk, "invoice_number": "P-2", "purchase_date": "2026-01-03",
             "lines": [{"ingredient": cls.ingredient.pk, "quantity": "1", "unit_price": "10"}]},
            cls.restaurant, cls.branch, cls.actor,
        )
        SupplierPayment.objects.create(
            restaurant=cls.restaurant, branch=cls.branch, supplier=cls.credit_supplier,
            purchase_invoice=credit_invoice, date=date(2026, 1, 11), amount="20",
            payment_method="cash",
        )

        cls.contractor = Contractor.objects.create(
            restaurant=cls.restaurant, branch=cls.branch, name="Main Contractor"
        )
        cls.credit_contractor = Contractor.objects.create(
            restaurant=cls.restaurant, branch=cls.branch, name="Overpaid Contractor"
        )
        cls.contract_invoice = ContractorInvoice.objects.create(
            restaurant=cls.restaurant, branch=cls.branch, contractor=cls.contractor,
            invoice_number="C-1", invoice_date=date(2026, 1, 4), status="approved",
        )
        ContractorInvoiceLine.objects.create(
            invoice=cls.contract_invoice, service_type="Maintenance", quantity="1", unit_price="100"
        )
        cls.contract_invoice.refresh_totals_and_status()
        ContractorPayment.objects.create(
            restaurant=cls.restaurant, branch=cls.branch, contractor=cls.contractor,
            invoice=cls.contract_invoice, date=date(2026, 1, 13), amount="30", payment_method="card",
        )
        credit_contract_invoice = ContractorInvoice.objects.create(
            restaurant=cls.restaurant, branch=cls.branch, contractor=cls.credit_contractor,
            invoice_number="C-2", invoice_date=date(2026, 1, 5), status="approved",
        )
        ContractorInvoiceLine.objects.create(
            invoice=credit_contract_invoice, service_type="Repair", quantity="1", unit_price="10"
        )
        credit_contract_invoice.refresh_totals_and_status()
        ContractorPayment.objects.create(
            restaurant=cls.restaurant, branch=cls.branch, contractor=cls.credit_contractor,
            invoice=credit_contract_invoice, date=date(2026, 1, 14), amount="20", payment_method="cash",
        )

        cls.employee = Staff.objects.create(
            restaurant=cls.restaurant, active_branch=cls.branch, name="Employee",
            role="Waiter", email="employee@example.invalid", phone="0712222999",
        )
        cls.employee.branches.add(cls.branch)
        cls.payroll = Payroll.objects.create(
            restaurant=cls.restaurant, branch=cls.branch, staff=cls.employee,
            period_start=date(2026, 1, 1), period_end=date(2026, 1, 31),
            base_salary="200", deductions="20", advance_deductions="20",
            status="approved", approved_at=datetime(2026, 1, 25, 10, tzinfo=KABUL),
        )
        PayrollPayment.objects.create(
            restaurant=cls.restaurant, branch=cls.branch, staff=cls.employee,
            payroll=cls.payroll, date=date(2026, 1, 28), amount="50", payment_method="cash",
        )
        SalaryAdvance.objects.create(
            restaurant=cls.restaurant, branch=cls.branch, staff=cls.employee,
            date=date(2026, 1, 8), amount="20", reason="Synthetic advance",
            applied_to=cls.payroll,
        )

    def setUp(self):
        super().setUp()
        self.tools = production_registry(self.documents)
        self.context = ToolContext(principal_for(self.admin), time.monotonic() + 180)

    def call(self, identity, user=None, **parameters):
        tool = self.tools.get(identity)
        parameters = self.tools.validate_parameters(tool, parameters)
        context = ToolContext(principal_for(user or self.admin), time.monotonic() + 180)
        output = tool.handler(context, parameters)
        self.tools.validate_output(tool, output)
        return output

    def execute(self, calls, user=None):
        user = user or self.admin
        return BatchExecutor(self.documents, self.tools, Limits()).execute(
            {"document_ids": [], "tools": calls}, user=user,
            binding=principal_for(user).binding, deadline=time.monotonic() + 180,
        )


class FinancialReportingToolTests(ReportingFixture):
    JAN = {"date_from": "2026-01-01", "date_to": "2026-01-31"}

    def test_seven_tools_register_in_initial_compact_map_with_valid_arguments(self):
        reporting = [tool for tool in definitions() if tool.domain == "reporting"]
        self.assertEqual(len(reporting), 16)
        supplied = self.documents.capability_map(principal_for(self.admin), self.tools)
        domain = next(row for row in supplied["domains"] if row["id"] == "reporting")
        self.assertEqual({row["id"] for row in domain["tools"]}, {tool.id for tool in reporting})
        restored = expand_input_schemas(
            __import__("business_analyst.input_schemas", fromlist=["domain_input_schemas"])
            .domain_input_schemas(supplied)
        )
        self.assertEqual(
            {row["id"] for row in next(d for d in restored["domains"] if d["id"] == "reporting")["tools"]},
            {tool.id for tool in reporting},
        )
        with self.assertRaises(OperationError) as caught:
            self.call("get_financial_performance_report")
        self.assertEqual(caught.exception.code, "INVALID_PARAMETERS")
        with self.assertRaises(OperationError) as caught:
            self.call("get_financial_performance_report", date_from="2026-13-01", date_to="2026-13-31")
        self.assertEqual(caught.exception.code, "INVALID_PARAMETERS")

    def test_performance_costs_and_missing_recipe_coverage(self):
        report = self.call("get_financial_performance_report", **self.JAN)
        metrics = report["metrics"]
        self.assertEqual(metrics["successful_order_revenue"], "248.00")
        self.assertEqual(metrics["estimated_cogs"], "40.00")
        self.assertEqual(metrics["estimated_gross_profit"], "208.00")
        self.assertEqual(metrics["estimated_waste_cost"], "30.00")
        self.assertEqual(metrics["ordinary_operating_expenses"], "70.00")
        self.assertEqual(metrics["contractor_service_expense"], "110.00")
        self.assertEqual(metrics["payroll_expense"], "180.00")
        self.assertEqual(metrics["total_report_defined_costs"], "430.00")
        self.assertEqual(metrics["estimated_net_profit"], "-182.00")
        self.assertFalse(report["coverage"]["cogs_complete"])
        self.assertEqual(report["coverage"]["missing_recipe_product_count"], 1)
        self.assertNotIn("9999", json.dumps(report))

        costs = self.call("get_financial_cost_breakdown", detail_limit=2, **self.JAN)
        self.assertEqual(costs["total_available_report_defined_costs"], metrics["total_report_defined_costs"])
        self.assertEqual(
            {row["category"]: row["amount_afn"] for row in costs["categories"]}["payroll_expense"],
            metrics["payroll_expense"],
        )
        self.assertEqual(costs["breakdowns"]["ordinary_expenses"]["total_groups"], 1)

    def test_performance_and_cost_breakdown_support_empty_period(self):
        period = {"date_from": "2035-01-01", "date_to": "2035-01-31"}
        performance = self.call("get_financial_performance_report", **period)
        for key in (
            "successful_order_revenue", "estimated_cogs", "estimated_gross_profit",
            "estimated_waste_cost", "ordinary_operating_expenses",
            "contractor_service_expense", "payroll_expense",
            "total_report_defined_costs", "estimated_net_profit",
        ):
            self.assertEqual(Decimal(performance["metrics"][key]), Decimal("0"))
        costs = self.call("get_financial_cost_breakdown", **period)
        self.assertEqual(Decimal(costs["total_available_report_defined_costs"]), Decimal("0"))
        self.assertTrue(all(Decimal(row["amount_afn"]) == 0 for row in costs["categories"]))

    def test_single_day_year_boundary_and_payroll_period_end_fallback(self):
        single = self.call(
            "get_financial_performance_report", date_from="2026-01-05", date_to="2026-01-05"
        )
        self.assertEqual(single["metrics"]["successful_order_revenue"], "198.00")
        self.assertEqual(single["metrics"]["estimated_cogs"], "40.00")
        boundary = self.call(
            "get_financial_performance_report", date_from="2025-12-31", date_to="2026-01-01"
        )
        self.assertEqual(boundary["metrics"]["successful_order_revenue"], "0.00")

        fallback_staff = Staff.objects.create(
            restaurant=self.restaurant, active_branch=self.branch, name="Fallback Employee",
            role="Waiter", email="fallback@example.invalid", phone="0712222888",
        )
        fallback_staff.branches.add(self.branch)
        Payroll.objects.create(
            restaurant=self.restaurant, branch=self.branch, staff=fallback_staff,
            period_start=date(2026, 1, 20), period_end=date(2026, 1, 31),
            base_salary="40", status="approved", approved_at=None,
        )
        report = self.call("get_financial_performance_report", **self.JAN)
        self.assertEqual(report["metrics"]["payroll_expense"], "220.00")
        self.assertEqual(report["metrics"]["estimated_net_profit"], "-222.00")

    def test_current_obligations_keep_representations_separate(self):
        report = self.call("get_financial_obligations_report", include_details=True, detail_limit=5)
        by_name = {row["category"]: row for row in report["categories"]}
        self.assertEqual(by_name["supplier_payables"]["amount_afn"], "90.00")
        self.assertEqual(by_name["supplier_payables"]["sum_positive_account_balances_afn"], "100.00")
        self.assertEqual(by_name["contractor_payables"]["amount_afn"], "60.00")
        self.assertEqual(by_name["contractor_payables"]["positive_invoice_remaining_afn"], "70.00")
        self.assertEqual(by_name["approved_net_salaries"]["amount_afn"], "110.00")
        self.assertEqual(report["combined_current_outstanding_obligations"], "260.00")
        self.assertIsNone(report["period"]["date_from"])
        with self.assertRaises(OperationError):
            self.call("get_financial_obligations_report", date_from="2026-01-01")

    def test_cash_activity_does_not_double_count_expenses_or_settlements(self):
        report = self.call("get_financial_cash_activity_report", group_by="month", **self.JAN)
        out = {row["category"]: row["amount_afn"] for row in report["outflows"]}
        self.assertEqual(report["sales_based_inflow_proxy"], "248.00")
        self.assertEqual(out, {
            "supplier_payments": "40.00",
            "contractor_payments": "50.00",
            "salary_payments": "50.00",
            "salary_advances": "20.00",
            "ordinary_expenses_assumed_paid": "70.00",
        })
        self.assertEqual(report["total_known_or_assumed_outflows"], "230.00")
        self.assertEqual(report["inflow_proxy_less_outflows"], "18.00")
        self.assertEqual(len(report["trends"]), 1)
        self.assertIn("not a verified cash-flow", " ".join(report["limitations"]))

    def test_zero_filled_trends_reconcile_and_comparison_handles_zero_baseline(self):
        report = self.call(
            "get_profit_trend_report", date_from="2026-01-01", date_to="2026-02-28", group_by="month"
        )
        self.assertEqual([row["period_start"] for row in report["groups"]], ["2026-01-01", "2026-02-01"])
        self.assertEqual(report["groups"][1]["successful_order_revenue"], "0.00")
        for metric in (
            "successful_order_revenue", "estimated_cogs", "ordinary_operating_expenses",
            "contractor_service_expense", "payroll_expense", "estimated_waste_cost",
        ):
            self.assertEqual(
                sum((Decimal(row[metric]) for row in report["groups"]), Decimal("0")),
                Decimal(report["totals"][metric]),
            )

        comparison = self.call(
            "compare_reporting_periods",
            period_a_date_from="2026-02-01", period_a_date_to="2026-02-28",
            period_b_date_from="2026-01-01", period_b_date_to="2026-01-31",
            metrics=["successful_order_revenue", "successful_order_count",
                     "average_successful_order_value", "payroll_expense", "estimated_net_profit"],
        )
        revenue = next(row for row in comparison["comparisons"] if row["metric"] == "successful_order_revenue")
        self.assertEqual(revenue["period_a_value"], "0.00")
        self.assertEqual(revenue["absolute_difference"], "248.00")
        self.assertIsNone(revenue["percentage_change"])
        self.assertEqual(revenue["direction"], "increase")
        count = next(row for row in comparison["comparisons"] if row["metric"] == "successful_order_count")
        average = next(row for row in comparison["comparisons"] if row["metric"] == "average_successful_order_value")
        self.assertEqual((count["period_a_value"], count["period_b_value"], count["unit"]), (0, 2, "count"))
        self.assertIsNone(count["percentage_change"])
        self.assertEqual((average["period_a_value"], average["period_b_value"]), ("0.00", "124.00"))
        self.assertIsNone(average["percentage_change"])

    def test_september_october_order_comparison_uses_authoritative_sales_metrics(self):
        def create_order(number, product, status, created_at, quantity=1):
            order = Order.objects.create(
                restaurant=self.restaurant, branch=self.branch, order_number=number,
                order_type="takeaway", name="Synthetic comparison", status=status,
            )
            OrderItem.objects.create(order=order, menu_item=product, quantity=quantity)
            Order.objects.filter(pk=order.pk).update(created_at=created_at)

        create_order(901, self.dish, "completed", datetime(2026, 9, 10, 12, tzinfo=KABUL), 2)
        create_order(902, self.dish, "completed", datetime(2026, 10, 10, 12, tzinfo=KABUL))
        create_order(903, self.uncosted, "delivered", datetime(2026, 10, 20, 12, tzinfo=KABUL))
        parameters = {
            "period_a_date_from": "2026-09-01", "period_a_date_to": "2026-09-30",
            "period_b_date_from": "2026-10-01", "period_b_date_to": "2026-10-31",
            "metrics": ["successful_order_revenue", "successful_order_count",
                        "average_successful_order_value"],
        }
        tool = self.tools.get("compare_reporting_periods")
        self.assertEqual(self.tools.validate_parameters(tool, parameters), parameters)
        with self.assertRaises(OperationError) as caught:
            self.tools.validate_parameters(tool, {**parameters, "metrics": ["successful_orders"]})
        self.assertEqual(caught.exception.code, "INVALID_PARAMETERS")

        comparison = self.call("compare_reporting_periods", **parameters)
        rows = {row["metric"]: row for row in comparison["comparisons"]}
        self.assertEqual(
            (rows["successful_order_revenue"]["period_a_value"],
             rows["successful_order_revenue"]["period_b_value"],
             rows["successful_order_revenue"]["absolute_difference"],
             rows["successful_order_revenue"]["percentage_change"]),
            ("200.00", "150.00", "-50.00", "-25.00"),
        )
        self.assertEqual(
            (rows["successful_order_count"]["period_a_value"],
             rows["successful_order_count"]["period_b_value"],
             rows["successful_order_count"]["absolute_difference"],
             rows["successful_order_count"]["percentage_change"]),
            (1, 2, 1, "100.00"),
        )
        self.assertEqual(
            (rows["average_successful_order_value"]["period_a_value"],
             rows["average_successful_order_value"]["period_b_value"],
             rows["average_successful_order_value"]["absolute_difference"],
             rows["average_successful_order_value"]["percentage_change"]),
            ("200.00", "75.00", "-125.00", "-62.50"),
        )

    def test_original_comparison_question_uses_two_calls_one_batch_and_one_citation(self):
        parameters = {
            "period_a_date_from": "2026-09-01", "period_a_date_to": "2026-09-30",
            "period_b_date_from": "2026-10-01", "period_b_date_to": "2026-10-31",
            "metrics": ["successful_order_revenue", "successful_order_count",
                        "average_successful_order_value"],
        }

        def select(request):
            catalog = expand_input_schemas(json.loads(request["messages"][1]["content"].split("\n", 1)[1]))
            tool = next(tool for domain in catalog["domains"] for tool in domain["tools"]
                        if tool["id"] == "compare_reporting_periods")
            metric_ids = tool["parameters"]["properties"]["metrics"]["items"]["enum"]
            self.assertTrue(set(parameters["metrics"]).issubset(metric_ids))
            self.assertIn("period_a_date_from", tool["parameters"]["required"])
            self.assertIn("backend-calculated percentage change", tool["returns"])
            return batch([], [invocation("compare_reporting_periods", "comparison", **parameters)])

        def answer(request):
            self.assertFalse(any(
                isinstance(message.get("content"), str)
                and message["content"].startswith("Business Capability Map")
                for message in request["messages"]
            ))
            result = evidence_batches(request)[-1]["results"][0]
            self.assertTrue(result["ok"], result)
            self.assertEqual(
                {row["metric"] for row in result["data"]["output"]["comparisons"]},
                set(parameters["metrics"]),
            )
            return final("The requested comparison is complete.", citations=[result["evidence_id"]])

        provider = ScriptedProvider([select, answer])
        result = ConversationService(provider=provider, documents=self.documents, limits=Limits()).reply(
            user=self.admin,
            question=("For Main Branch, compare September and October 2026. Show total successful "
                      "order revenue, successful order count, average successful order value, and "
                      "the percentage change for each metric. Present the results in a table."),
        )
        audit = TurnAudit.objects.get(pk=result["request_id"])
        self.assertEqual((audit.model_calls, audit.batches, audit.operations), (2, 1, 1))
        self.assertEqual(len(provider.requests), 2)
        self.assertEqual(result["message"]["sources"][0]["tool_id"], "compare_reporting_periods")

    def test_successful_comparison_recovery_moves_directly_to_synthesis(self):
        valid = {
            "period_a_date_from": "2026-02-01", "period_a_date_to": "2026-02-28",
            "period_b_date_from": "2026-01-01", "period_b_date_to": "2026-01-31",
            "metrics": ["successful_order_revenue"],
        }
        invalid = {**valid, "metrics": ["successful_orders"]}

        def recover(request):
            self.assertTrue(any(
                isinstance(message.get("content"), str)
                and message["content"].startswith("Business Capability Map")
                for message in request["messages"]
            ))
            failed = json.loads(request["messages"][-1]["content"])["results"][0]
            self.assertEqual(failed["error"]["code"], "INVALID_PARAMETERS")
            return batch([], [invocation("compare_reporting_periods", "valid", **valid)], call_id="retry")

        def answer(request):
            self.assertFalse(any(
                isinstance(message.get("content"), str)
                and message["content"].startswith("Business Capability Map")
                for message in request["messages"]
            ))
            result = evidence_batches(request)[-1]["results"][0]
            self.assertTrue(result["ok"], result)
            return final("Recovered comparison.", citations=[result["evidence_id"]])

        provider = ScriptedProvider([
            batch([], [invocation("compare_reporting_periods", "invalid", **invalid)]),
            recover, answer,
        ])
        response = ConversationService(provider=provider, documents=self.documents, limits=Limits()).reply(
            user=self.admin, question="Compare two reporting periods."
        )
        audit = TurnAudit.objects.get(pk=response["request_id"])
        self.assertEqual((audit.model_calls, audit.batches, audit.operations), (3, 2, 2))

    def test_focused_reconciliations_explain_expected_differences(self):
        orders = self.call(
            "get_business_reconciliation_report",
            reconciliation_type="order_revenue_vs_menu_sales", **self.JAN,
        )
        values = {row["name"]: row["value"] for row in orders["measures"]}
        self.assertEqual(values["successful_order_revenue"], "248.00")
        self.assertEqual(values["net_menu_item_sales"], "230.00")
        self.assertEqual(values["discounted_delivery_charges"], "18.00")
        self.assertEqual(orders["comparisons"][0]["remaining_unexplained_difference"], "0.00")

        supplier = self.call(
            "get_business_reconciliation_report", reconciliation_type="supplier_liabilities"
        )
        self.assertFalse(supplier["comparisons"][0]["expected_to_match"])
        self.assertEqual(supplier["comparisons"][0]["difference"], "-10.00")

        purchases = self.call(
            "get_business_reconciliation_report",
            reconciliation_type="purchases_vs_inventory_movements", **self.JAN,
        )
        invariant = purchases["comparisons"][0]
        self.assertTrue(invariant["expected_to_match"])
        self.assertEqual(invariant["remaining_unexplained_difference"], "0.00")

    def test_permissions_fail_closed_for_missing_cross_domain_access(self):
        for user in (self.waiter, self.inventory_manager, self.finance):
            result = self.execute([
                invocation("get_financial_performance_report", "denied", **self.JAN)
            ], user=user)
            self.assertEqual(result["results"][0]["error"]["code"], "PERMISSION_DENIED")
            sales = self.execute([invocation(
                "get_order_sales_summary", "sales_permission", **self.JAN
            )], user=user)
            comparison = self.execute([invocation(
                "compare_reporting_periods", "comparison_denied",
                period_a_date_from="2026-02-01", period_a_date_to="2026-02-28",
                period_b_date_from="2026-01-01", period_b_date_to="2026-01-31",
                metrics=["successful_order_revenue", "successful_order_count",
                         "average_successful_order_value"],
            )], user=user)
            self.assertEqual(
                comparison["results"][0]["ok"], sales["results"][0]["ok"],
                "Sales-only comparison must use the same operation policy as its authoritative source.",
            )
        allowed = self.execute([
            invocation("get_financial_performance_report", "allowed", **self.JAN)
        ], user=self.branch_admin)
        self.assertTrue(allowed["results"][0]["ok"], allowed)
        comparison_allowed = self.execute([invocation(
            "compare_reporting_periods", "comparison_allowed",
            period_a_date_from="2026-02-01", period_a_date_to="2026-02-28",
            period_b_date_from="2026-01-01", period_b_date_to="2026-01-31",
            metrics=["successful_order_revenue", "successful_order_count",
                     "average_successful_order_value"],
        )], user=self.branch_admin)
        self.assertTrue(comparison_allowed["results"][0]["ok"], comparison_allowed)

    def test_two_call_one_batch_ai_workflow_is_grounded_without_live_provider(self):
        def select(request):
            catalog = expand_input_schemas(json.loads(request["messages"][1]["content"].split("\n", 1)[1]))
            reporting = next(domain for domain in catalog["domains"] if domain["id"] == "reporting")
            self.assertEqual(len(reporting["tools"]), 16)
            return batch([], [invocation(
                "get_financial_performance_report", "report", **self.JAN
            )])

        def answer(request):
            evidence = evidence_batches(request)[-1]
            self.assertEqual(len(evidence["results"]), 1)
            self.assertTrue(evidence["results"][0]["ok"], evidence)
            self.assertEqual(
                evidence["results"][0]["data"]["output"]["metrics"]["successful_order_revenue"],
                "248.00",
            )
            return final(
                "January successful revenue was AFN 248.00; estimated profit is coverage-limited.",
                citations=[evidence["results"][0]["evidence_id"]],
            )

        provider = ScriptedProvider([select, answer])
        result = ConversationService(provider=provider, documents=self.documents, limits=Limits()).reply(
            user=self.admin, question="Give me the complete financial performance report for January 2026."
        )
        audit = TurnAudit.objects.get(pk=result["request_id"])
        self.assertEqual((audit.model_calls, audit.batches, audit.operations), (2, 1, 1))
        self.assertEqual(len(provider.requests), 2)
        self.assertIn("AFN 248.00", result["message"]["content"])
