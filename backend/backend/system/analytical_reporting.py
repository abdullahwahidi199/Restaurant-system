"""Allowlisted metric catalogue and deterministic Phase 2 analytical planner."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDay, TruncMonth, TruncWeek

from contractors.selectors import ContractorQueries
from expenses.selectors import ExpenseQueries
from inventory.selectors import InventoryQueries
from orders.selectors import OrdersQueries, SUCCESS, amount, sum_or_zero
from reports.selectors import MenuSalesQueries
from users.selectors import HRPayrollQueries, RECOGNIZED, payroll_values

from .reporting_selectors import OperationalReportingQueries
from .selectors import KABUL, ZERO, ReportingQueryError, money


TIME_DIMENSIONS = frozenset({"day", "week", "month"})
ALL_DIMENSIONS = (
    "day", "week", "month", "branch", "order_type", "order_status",
    "product", "product_category", "ingredient", "supplier", "contractor", "employee_role",
)
@dataclass(frozen=True)
class MetricDefinition:
    description: str
    source: str
    value_type: str
    unit: str
    date_basis: str
    dimensions: tuple[str, ...]
    filters: tuple[str, ...]
    aggregation: str
    permission_source: str
    limitations: str = ""
    current_state: bool = False


ORDER_DIMS = ("day", "week", "month", "branch", "order_type", "order_status")
ORDER_FILTERS = ("order_type", "order_status", "branch_ids")
MENU_DIMS = ("product", "product_category")
MENU_FILTERS = ("product_type", "product_id", "product_name", "category_id")
PURCHASE_DIMS = ("ingredient", "supplier", "day", "month")
PURCHASE_FILTERS = ("ingredient_id", "ingredient_name", "supplier_id", "supplier_name")
MOVEMENT_DIMS = ("ingredient", "day", "month")
MOVEMENT_FILTERS = ("ingredient_id", "ingredient_name")
PAYROLL_DIMS = ("employee_role", "month")
PAYROLL_FILTERS = ("employee_role",)


def metric(description, source, unit, date_basis, dimensions, filters, aggregation,
           permission_source, *, value_type="decimal", limitations="", current_state=False):
    return MetricDefinition(description, source, value_type, unit, date_basis, tuple(dimensions),
                            tuple(filters), aggregation, permission_source, limitations, current_state)


METRIC_REGISTRY = {
    "successful_order_revenue": metric("Completed/Delivered calculated order revenue.", "orders", "AFN", "Order.created_at",
        ORDER_DIMS, ORDER_FILTERS, "sum", "get_order_sales_summary"),
    "successful_order_count": metric("Completed/Delivered order count.", "orders", "count", "Order.created_at",
        ORDER_DIMS, ORDER_FILTERS, "count", "get_order_sales_summary", value_type="integer"),
    "total_order_count": metric("All current-status orders in the period.", "orders", "count", "Order.created_at",
        ORDER_DIMS, ORDER_FILTERS, "count", "get_orders_summary", value_type="integer"),
    "cancelled_order_count": metric("Currently cancelled order count.", "orders", "count", "Order.created_at",
        ORDER_DIMS, ORDER_FILTERS, "count", "get_orders_summary", value_type="integer"),
    "average_successful_order_value": metric("Successful revenue divided by successful order count.", "orders", "AFN", "Order.created_at",
        ORDER_DIMS, ORDER_FILTERS, "ratio", "get_order_sales_summary"),
    "successful_items_quantity": metric("Non-cancelled item quantity on successful orders.", "orders", "quantity", "Order.created_at",
        ORDER_DIMS, ORDER_FILTERS, "sum", "get_order_items_summary"),
    "menu_net_sales_revenue": metric("Attributed historical menu net sales.", "menu", "AFN", "Order.created_at",
        MENU_DIMS, MENU_FILTERS, "sum", "get_menu_sales_summary"),
    "menu_sold_quantity": metric("Successful sold menu quantity.", "menu", "quantity", "Order.created_at",
        MENU_DIMS, MENU_FILTERS, "sum", "get_menu_sales_summary"),
    "menu_estimated_cogs": metric("Current complete recipe cost applied to historical sold quantity.", "menu", "AFN", "Order.created_at",
        MENU_DIMS, MENU_FILTERS, "sum", "get_menu_cost_estimates", limitations="Incomplete-cost products return null, never zero."),
    "menu_estimated_gross_profit": metric("Attributed revenue less current complete-cost estimate.", "menu", "AFN", "Order.created_at",
        MENU_DIMS, MENU_FILTERS, "sum", "get_menu_cost_estimates", limitations="Excludes labor and overhead; incomplete-cost products return null."),
    "ordinary_expense": metric("Saved AFN-equivalent ordinary expense.", "financial", "AFN", "Expenses.date",
        TIME_DIMENSIONS, (), "sum", "get_expense_summary"),
    "contractor_expense": metric("Recognized non-draft contractor invoice charges.", "financial", "AFN", "ContractorInvoice.invoice_date",
        (*TIME_DIMENSIONS, "contractor"), ("contractor_id", "contractor_name"), "sum", "get_service_invoices_summary"),
    "payroll_expense": metric("Recognized earned payroll expense.", "financial", "AFN", "approval date; fallback period_end",
        (*TIME_DIMENSIONS, "employee_role"), PAYROLL_FILTERS, "sum", "get_payroll_cost_summary"),
    "estimated_gross_profit": metric("Successful revenue less current-cost estimated COGS.", "financial", "AFN", "source-specific period dates",
        TIME_DIMENSIONS, (), "derived", "get_financial_performance_report", limitations="Management estimate using current recipe costs."),
    "estimated_net_profit": metric("Revenue less report-defined current-cost COGS, waste and recognized expenses.", "financial", "AFN", "source-specific period dates",
        TIME_DIMENSIONS, (), "derived", "get_financial_performance_report", limitations="Management estimate, not audited accounting profit."),
    "purchase_charges": metric("Recognized historical purchase line charges.", "procurement", "AFN", "PurchaseInvoice.purchase_date",
        PURCHASE_DIMS, PURCHASE_FILTERS, "sum", "get_procurement_summary"),
    "purchased_quantity": metric("Recognized historical purchased quantity, kept in ingredient units.", "procurement", "quantity", "PurchaseInvoice.purchase_date",
        PURCHASE_DIMS, PURCHASE_FILTERS, "sum", "get_procurement_summary", limitations="Ingredient dimension is required to avoid mixing units."),
    "supplier_payment_amount": metric("Recorded supplier payment amount.", "supplier_payments", "AFN", "SupplierPayment.date",
        ("supplier", "day", "month"), ("supplier_id", "supplier_name"), "sum", "get_supplier_payments_summary"),
    "recorded_consumption_quantity": metric("Recorded order/production inventory decrease quantity.", "movements", "quantity", "StockMovement.created_at",
        MOVEMENT_DIMS, MOVEMENT_FILTERS, "sum", "get_consumption_summary", limitations="Ingredient dimension is required to preserve units."),
    "recorded_waste_quantity": metric("Recorded waste decrease quantity.", "movements", "quantity", "StockMovement.created_at",
        MOVEMENT_DIMS, MOVEMENT_FILTERS, "sum", "get_waste_summary", limitations="Ingredient dimension is required to preserve units."),
    "current_stock_value": metric("Present stock quantity times current effective stored unit cost.", "current_stock", "AFN", "current state",
        ("ingredient", "branch"), ("ingredient_id", "ingredient_name", "branch_ids"), "sum", "get_inventory_summary",
        current_state=True, limitations="Not a historical series; unknown branch positions are excluded and disclosed."),
    "attendance_record_count": metric("Count of saved attendance records.", "attendance", "count", "Attendance.date",
        ("employee_role", "day", "month"), PAYROLL_FILTERS, "count", "get_attendance_summary", value_type="integer",
        limitations="Does not prove worked hours."),
    "salary_payment_amount": metric("Recorded salary disbursement amount.", "salary_payments", "AFN", "PayrollPayment.date",
        PAYROLL_DIMS, PAYROLL_FILTERS, "sum", "get_payroll_payments_summary"),
    "salary_advance_amount": metric("Recorded salary advance issue amount.", "salary_advances", "AFN", "SalaryAdvance.date",
        PAYROLL_DIMS, PAYROLL_FILTERS, "sum", "get_salary_advances_summary"),
}


def metric_catalogue():
    """Single source for capability documentation and planner validation."""
    return [{
        "metric_id": identity,
        "description": definition.description,
        "value_type": definition.value_type,
        "unit": definition.unit,
        "date_basis": definition.date_basis,
        "supported_dimensions": list(definition.dimensions),
        "supported_filters": list(definition.filters),
        "aggregation": definition.aggregation,
        "required_permission_source": definition.permission_source,
        "limitations": definition.limitations,
        "current_state": definition.current_state,
    } for identity, definition in METRIC_REGISTRY.items()]


class AnalyticalReportQueries(OperationalReportingQueries):
    MAX_METRICS = 6
    MAX_DIMENSIONS = 2
    MAX_GROUPS = 200

    def _validate(self):
        metrics = self.p.get("metrics", [])
        dimensions = self.p.get("dimensions", [])
        filters = self.p.get("filters", {})
        if (not metrics or len(metrics) > self.MAX_METRICS or len(set(metrics)) != len(metrics)
                or len(dimensions) > self.MAX_DIMENSIONS or len(set(dimensions)) != len(dimensions)):
            raise ReportingQueryError("INVALID_PARAMETERS")
        if any(metric_id not in METRIC_REGISTRY for metric_id in metrics):
            raise ReportingQueryError("INVALID_PARAMETERS")
        if any(dimension not in ALL_DIMENSIONS for dimension in dimensions):
            raise ReportingQueryError("INVALID_PARAMETERS")
        if self.p.get("sort", {}).get("metric") not in (None, *metrics):
            raise ReportingQueryError("INVALID_PARAMETERS")
        if sum(dimension in TIME_DIMENSIONS for dimension in dimensions) > 1:
            raise ReportingQueryError("INVALID_PARAMETERS")
        for metric_id in metrics:
            definition = METRIC_REGISTRY[metric_id]
            if not set(dimensions).issubset(definition.dimensions):
                raise ReportingQueryError("INVALID_PARAMETERS")
            unsupported = set(filters) - set(definition.filters)
            if unsupported:
                raise ReportingQueryError("INVALID_PARAMETERS")
        if any(metric_id in {"purchased_quantity", "recorded_consumption_quantity", "recorded_waste_quantity"} for metric_id in metrics):
            if "ingredient" not in dimensions and "ingredient_id" not in filters:
                raise ReportingQueryError("INVALID_PARAMETERS")
        current = [metric_id for metric_id in metrics if METRIC_REGISTRY[metric_id].current_state]
        if current and (len(current) != len(metrics) or set(dimensions) & TIME_DIMENSIONS
                        or "date" in self.p or "date_from" in self.p or "date_to" in self.p):
            raise ReportingQueryError("INVALID_PARAMETERS")
        if filters.get("branch_ids") and "branch" not in dimensions and len(filters["branch_ids"]) > 1:
            raise ReportingQueryError("INVALID_PARAMETERS")
        return metrics, dimensions, filters

    @staticmethod
    def _time_annotation(dimension, field, *, date_field=False):
        truncator = {"day": TruncDay, "week": TruncWeek, "month": TruncMonth}[dimension]
        return truncator(field) if date_field else truncator(field, tzinfo=KABUL)

    @staticmethod
    def _key(dimensions, values):
        return tuple(values.get(dimension) for dimension in dimensions)

    @staticmethod
    def _dimension_value(dimension, raw):
        if hasattr(raw, "date"):
            raw = raw.date()
        return raw.isoformat() if hasattr(raw, "isoformat") else raw

    def _order_data(self, requested, dimensions, filters, start, end):
        params = self._period_parameters(start, end)
        if "order_type" in filters:
            params["order_type"] = filters["order_type"]
        if "order_status" in filters:
            params["status"] = filters["order_status"]
        result = {}

        branch_rows = [(None, None)]
        if "branch" in dimensions:
            requested_ids = filters.get("branch_ids", [self.branch_id])
            saved = self.p.get("branch_ids")
            self.p["branch_ids"] = requested_ids
            branches = self._authorized_branches()
            if saved is None:
                self.p.pop("branch_ids", None)
            else:
                self.p["branch_ids"] = saved
            branch_rows = [(branch, self._branch_orders(branch.pk, start, end)) for branch in branches]
        else:
            query = OrdersQueries(principal=self.principal, operation="get_orders_summary", parameters=params)
            branch_rows = [(None, query.order_queryset())]

        for branch, qs in branch_rows:
            if "order_type" in filters:
                qs = qs.filter(order_type=filters["order_type"])
            if "order_status" in filters:
                qs = qs.filter(status=filters["order_status"])
            annotations, fields = {}, []
            for dimension in dimensions:
                if dimension in TIME_DIMENSIONS:
                    annotations[dimension] = self._time_annotation(dimension, "created_at")
                    fields.append(dimension)
                elif dimension == "order_type":
                    fields.append("order_type")
                elif dimension == "order_status":
                    fields.append("status")
            if annotations:
                qs = qs.annotate(**annotations)
            aggregates = {
                "total": Count("pk"), "successful": Count("pk", filter=Q(status__in=SUCCESS)),
                "cancelled": Count("pk", filter=Q(status="cancelled")),
                "revenue": sum_or_zero("_value_units", filter=Q(status__in=SUCCESS)),
                "quantity": sum_or_zero("_units", filter=Q(status__in=SUCCESS)),
            }
            groups = qs.order_by().values(*fields).annotate(**aggregates) if fields else [qs.aggregate(**aggregates)]
            for row in groups:
                dimension_values = {}
                for dimension in dimensions:
                    if dimension == "branch":
                        dimension_values[dimension] = f"{branch.pk}:{branch.name}"
                    else:
                        source = "status" if dimension == "order_status" else dimension
                        dimension_values[dimension] = self._dimension_value(dimension, row[source])
                revenue = money(amount(row["revenue"]))
                mapping = {
                    "successful_order_revenue": revenue,
                    "successful_order_count": row["successful"],
                    "total_order_count": row["total"],
                    "cancelled_order_count": row["cancelled"],
                    "average_successful_order_value": money(revenue / row["successful"]) if row["successful"] else ZERO,
                    "successful_items_quantity": row["quantity"],
                }
                values = {metric_id: mapping[metric_id] for metric_id in requested if metric_id in mapping}
                values["__successful_revenue"] = revenue
                values["__successful_count"] = row["successful"]
                result[self._key(dimensions, dimension_values)] = (dimension_values, values)
        return result

    def _menu_data(self, requested, dimensions, filters, start, end):
        params = self._period_parameters(start, end)
        for key in ("product_type", "product_id", "product_name", "category_id"):
            if key in filters:
                params[key] = filters[key]
        query = MenuSalesQueries(principal=self.principal, operation="get_menu_sales_summary", parameters=params)
        products = {("dish", row.pk): row for row in query.dishes}
        products.update({("platter", row.pk): row for row in query.platters})
        result = {}
        for row in query.rows():
            ref = row["product"]
            product = products[(ref["product_type"], ref["id"])]
            cost = query.cost(product, ref["product_type"])
            cogs = money(Decimal(row["units_sold"]) * cost["estimated_unit_cost"]) if cost["cost_complete"] else None
            dimension_values = {}
            if "product" in dimensions:
                dimension_values["product"] = f"{ref['product_type']}:{ref['id']}:{ref['name']}"
            if "product_category" in dimensions:
                category = row["current_category"]
                dimension_values["product_category"] = f"{category['id']}:{category['name']}" if category else "uncategorized"
            mapping = {
                "menu_net_sales_revenue": money(row["net_revenue"]),
                "menu_sold_quantity": row["units_sold"],
                "menu_estimated_cogs": cogs,
                "menu_estimated_gross_profit": money(row["net_revenue"] - cogs) if cogs is not None else None,
            }
            key = self._key(dimensions, dimension_values)
            selected = {metric_id: mapping[metric_id] for metric_id in requested if metric_id in mapping}
            if key not in result:
                result[key] = (dimension_values, selected)
            else:
                existing = result[key][1]
                for metric_id, value in selected.items():
                    existing[metric_id] = (None if existing[metric_id] is None or value is None
                                           else existing[metric_id] + value)
        return result

    def _financial_data(self, requested, dimensions, filters, start, end):
        time_dimension = next((item for item in dimensions if item in TIME_DIMENSIONS), None)
        result = {}
        field_map = {
            "ordinary_expense": "ordinary_operating_expenses",
            "contractor_expense": "contractor_service_expense",
            "payroll_expense": "payroll_expense",
            "estimated_gross_profit": "estimated_gross_profit",
            "estimated_net_profit": "estimated_net_profit",
        }
        if not time_dimension:
            if dimensions == ["contractor"] and set(requested) <= {"contractor_expense"}:
                query = ContractorQueries(
                    restaurant_id=self.restaurant_id, branch_id=self.branch_id,
                    parameters={**self._period_parameters(start, end), **filters},
                )
                groups = query.filter_invoices().exclude(status="draft").order_by().values(
                    "contractor_id", "contractor__name"
                ).annotate(value=Sum("total_amount"))
                for row in groups:
                    values = {"contractor": f"{row['contractor_id']}:{row['contractor__name']}"}
                    result[self._key(dimensions, values)] = (values, {"contractor_expense": money(row["value"])})
                return result
            if dimensions == ["employee_role"] and set(requested) <= {"payroll_expense"}:
                query = HRPayrollQueries(
                    principal=self.principal, operation="get_payroll_cost_summary",
                    parameters={**self._period_parameters(start, end), "date_basis": "finance_recognition", **filters},
                )
                groups = payroll_values(query.payroll_queryset().filter(status__in=RECOGNIZED)).order_by().values(
                    "staff__role"
                ).annotate(value=Sum("earned_cost"))
                for row in groups:
                    values = {"employee_role": row["staff__role"]}
                    result[self._key(dimensions, values)] = (values, {"payroll_expense": money(row["value"])})
                return result
            if dimensions:
                raise ReportingQueryError("INVALID_PARAMETERS")
            values = {}
            if set(requested) & {"estimated_gross_profit", "estimated_net_profit"}:
                calculation = self._financial_metrics(start, end, breakdown_limit=0)
                values.update({metric_id: calculation["metrics"][field_map[metric_id]] for metric_id in requested})
            else:
                if "ordinary_expense" in requested:
                    query = ExpenseQueries(
                        restaurant_id=self.restaurant_id, branch_id=self.branch_id,
                        parameters=self._period_parameters(start, end),
                    )
                    values["ordinary_expense"] = money(query.filtered().aggregate(value=Sum("amount_afn"))["value"])
                if "contractor_expense" in requested:
                    query = ContractorQueries(
                        restaurant_id=self.restaurant_id, branch_id=self.branch_id,
                        parameters=self._period_parameters(start, end),
                    )
                    values["contractor_expense"] = money(
                        query.filter_invoices().exclude(status="draft").aggregate(value=Sum("total_amount"))["value"]
                    )
                if "payroll_expense" in requested:
                    query = HRPayrollQueries(
                        principal=self.principal, operation="get_payroll_cost_summary",
                        parameters={**self._period_parameters(start, end), "date_basis": "finance_recognition"},
                    )
                    payrolls = payroll_values(query.payroll_queryset().filter(status__in=RECOGNIZED))
                    values["payroll_expense"] = money(payrolls.aggregate(value=Sum("earned_cost"))["value"])
            return {(): ({}, values)}
        simple = not (set(dimensions) - {time_dimension})
        profit_metrics = set(requested) & {"estimated_gross_profit", "estimated_net_profit"}
        if simple and profit_metrics:
            calculation = self._financial_metrics(start, end, group_by=time_dimension, breakdown_limit=0)
            for group in calculation["groups"]:
                dimensions_values = {time_dimension: group["period_start"].isoformat()}
                result[self._key(dimensions, dimensions_values)] = (
                    dimensions_values,
                    {metric_id: group[field_map[metric_id]] for metric_id in requested if metric_id in field_map},
                )
            return result
        if simple:
            buckets = defaultdict(dict)
            if "ordinary_expense" in requested:
                query = ExpenseQueries(
                    restaurant_id=self.restaurant_id, branch_id=self.branch_id,
                    parameters=self._period_parameters(start, end),
                )
                qs = query.filtered().annotate(period=self._time_annotation(time_dimension, "date", date_field=True))
                for row in qs.order_by().values("period").annotate(value=Sum("amount_afn")):
                    buckets[self._dimension_value(time_dimension, row["period"])]["ordinary_expense"] = money(row["value"])
            if "contractor_expense" in requested:
                query = ContractorQueries(
                    restaurant_id=self.restaurant_id, branch_id=self.branch_id,
                    parameters=self._period_parameters(start, end),
                )
                qs = query.filter_invoices().exclude(status="draft").annotate(
                    period=self._time_annotation(time_dimension, "invoice_date", date_field=True)
                )
                for row in qs.order_by().values("period").annotate(value=Sum("total_amount")):
                    buckets[self._dimension_value(time_dimension, row["period"])]["contractor_expense"] = money(row["value"])
            if "payroll_expense" in requested:
                query = HRPayrollQueries(
                    principal=self.principal, operation="get_payroll_cost_summary",
                    parameters={**self._period_parameters(start, end), "date_basis": "finance_recognition"},
                )
                qs = payroll_values(query.payroll_queryset().filter(status__in=RECOGNIZED))
                payroll_buckets = defaultdict(lambda: ZERO)
                for row in qs.values("approved_at", "period_end", "earned_cost"):
                    day = row["approved_at"].astimezone(KABUL).date() if row["approved_at"] else row["period_end"]
                    if time_dimension == "week":
                        day -= timedelta(days=day.weekday())
                    elif time_dimension == "month":
                        day = day.replace(day=1)
                    payroll_buckets[day.isoformat()] += Decimal(row["earned_cost"] or 0)
                for key, value in payroll_buckets.items():
                    buckets[key]["payroll_expense"] = money(value)
            for key, values in buckets.items():
                dimensions_values = {time_dimension: key}
                result[self._key(dimensions, dimensions_values)] = (dimensions_values, values)
            return result
        # Contractor/role dimensions use their authoritative independent source.
        if "contractor" in dimensions and set(requested) <= {"contractor_expense"}:
            query = ContractorQueries(
                restaurant_id=self.restaurant_id, branch_id=self.branch_id,
                parameters={**self._period_parameters(start, end), **filters},
            )
            qs = query.filter_invoices().exclude(status="draft").annotate(
                period=self._time_annotation(time_dimension, "invoice_date", date_field=True)
            ).order_by().values("period", "contractor_id", "contractor__name").annotate(value=Sum("total_amount"))
            for row in qs:
                values = {time_dimension: self._dimension_value(time_dimension, row["period"]),
                          "contractor": f"{row['contractor_id']}:{row['contractor__name']}"}
                result[self._key(dimensions, values)] = (values, {"contractor_expense": money(row["value"])})
            return result
        if "employee_role" in dimensions and set(requested) <= {"payroll_expense"}:
            query = HRPayrollQueries(
                principal=self.principal, operation="get_payroll_cost_summary",
                parameters={**self._period_parameters(start, end), "date_basis": "finance_recognition", **filters},
            )
            qs = payroll_values(query.payroll_queryset().filter(status__in=RECOGNIZED))
            # Finance recognition can use approval datetime or period_end; normalize in compact Python rows.
            buckets = defaultdict(lambda: ZERO)
            for row in qs.values("approved_at", "period_end", "staff__role", "earned_cost"):
                day = row["approved_at"].astimezone(KABUL).date() if row["approved_at"] else row["period_end"]
                if time_dimension == "week":
                    day -= timedelta(days=day.weekday())
                elif time_dimension == "month":
                    day = day.replace(day=1)
                buckets[(day, row["staff__role"])] += Decimal(row["earned_cost"] or 0)
            for (day, role), value in buckets.items():
                values = {time_dimension: day.isoformat(), "employee_role": role}
                result[self._key(dimensions, values)] = (values, {"payroll_expense": money(value)})
            return result
        raise ReportingQueryError("INVALID_PARAMETERS")

    def _procurement_data(self, requested, dimensions, filters, start, end):
        params = {**self._period_parameters(start, end), **filters}
        query = InventoryQueries(principal=self.principal, operation="get_procurement_summary", parameters=params)
        lines = query.filtered_lines(history=True).exclude(invoice__status="draft")
        annotations, fields = {}, []
        for dimension in dimensions:
            if dimension == "ingredient":
                fields += ["ingredient_id", "ingredient__name", "ingredient__unit"]
            elif dimension == "supplier":
                fields += ["invoice__supplier_id", "invoice__supplier__name"]
            elif dimension in ("day", "month"):
                annotations[dimension] = (TruncDay if dimension == "day" else TruncMonth)("invoice__purchase_date")
                fields.append(dimension)
        if annotations:
            lines = lines.annotate(**annotations)
        aggregates = {"charges": Sum("total_price"), "quantity": Sum("quantity")}
        groups = lines.order_by().values(*fields).annotate(**aggregates) if fields else [lines.aggregate(**aggregates)]
        result = {}
        for row in groups:
            values = {}
            if "ingredient" in dimensions:
                values["ingredient"] = f"{row['ingredient_id']}:{row['ingredient__name']}:{row['ingredient__unit']}"
            if "supplier" in dimensions:
                values["supplier"] = (f"{row['invoice__supplier_id']}:{row['invoice__supplier__name']}"
                                      if row["invoice__supplier_id"] else "supplierless")
            for dimension in set(dimensions) & {"day", "month"}:
                values[dimension] = self._dimension_value(dimension, row[dimension])
            mapping = {"purchase_charges": money(row["charges"]), "purchased_quantity": row["quantity"]}
            key = self._key(dimensions, values)
            selected = {metric_id: mapping[metric_id] for metric_id in requested}
            if key not in result:
                result[key] = (values, selected)
            else:
                for metric_id, value in selected.items():
                    result[key][1][metric_id] += value
        return result

    def _movement_data(self, requested, dimensions, filters, start, end):
        params = {**self._period_parameters(start, end), **filters}
        query = InventoryQueries(principal=self.principal, operation="get_stock_movements_summary", parameters=params)
        qs = query.filtered_movements()
        annotations, fields = {}, ["ingredient_id", "ingredient__name", "ingredient__unit"]
        for dimension in set(dimensions) & {"day", "month"}:
            annotations[dimension] = (TruncDay if dimension == "day" else TruncMonth)("created_at", tzinfo=KABUL)
            fields.append(dimension)
        if annotations:
            qs = qs.annotate(**annotations)
        groups = qs.order_by().values(*fields).annotate(
            consumption=-Sum("change_quantity", filter=Q(movement_type__in=("order", "production", "production_adjustment")), default=Decimal("0")),
            waste=-Sum("change_quantity", filter=Q(movement_type="waste"), default=Decimal("0")),
        )
        result = {}
        for row in groups:
            values = {"ingredient": f"{row['ingredient_id']}:{row['ingredient__name']}:{row['ingredient__unit']}"}
            for dimension in set(dimensions) & {"day", "month"}:
                values[dimension] = self._dimension_value(dimension, row[dimension])
            mapping = {"recorded_consumption_quantity": row["consumption"], "recorded_waste_quantity": row["waste"]}
            result[self._key(dimensions, values)] = (values, {metric_id: mapping[metric_id] for metric_id in requested})
        return result

    def _hr_activity_data(self, source, requested, dimensions, filters, start, end):
        operation = {
            "attendance": "get_attendance_summary", "salary_payments": "get_payroll_payments_summary",
            "salary_advances": "get_salary_advances_summary",
        }[source]
        query = HRPayrollQueries(principal=self.principal, operation=operation,
                                 parameters={**self._period_parameters(start, end), **filters})
        qs = {"attendance": query.attendance_queryset, "salary_payments": query.payment_queryset,
              "salary_advances": query.advance_queryset}[source]()
        date_field = "date"
        annotations, fields = {}, []
        if "employee_role" in dimensions:
            fields.append("staff__role")
        for dimension in set(dimensions) & {"day", "month"}:
            annotations[dimension] = (TruncDay if dimension == "day" else TruncMonth)(date_field)
            fields.append(dimension)
        if annotations:
            qs = qs.annotate(**annotations)
        metric_id = requested[0]
        aggregate = Count("pk") if source == "attendance" else Sum("amount")
        groups = qs.order_by().values(*fields).annotate(value=aggregate) if fields else [qs.aggregate(value=aggregate)]
        result = {}
        for row in groups:
            values = {}
            if "employee_role" in dimensions:
                values["employee_role"] = row["staff__role"]
            for dimension in set(dimensions) & {"day", "month"}:
                values[dimension] = self._dimension_value(dimension, row[dimension])
            result[self._key(dimensions, values)] = (values, {metric_id: money(row["value"]) if source != "attendance" else row["value"]})
        return result

    def _supplier_payments_data(self, requested, dimensions, filters, start, end):
        query = InventoryQueries(principal=self.principal, operation="get_supplier_payments_summary",
                                 parameters={**self._period_parameters(start, end), **filters})
        qs = query.filtered_payments()
        annotations, fields = {}, []
        if "supplier" in dimensions:
            fields += ["supplier_id", "supplier__name"]
        for dimension in set(dimensions) & {"day", "month"}:
            annotations[dimension] = (TruncDay if dimension == "day" else TruncMonth)("date")
            fields.append(dimension)
        if annotations:
            qs = qs.annotate(**annotations)
        result = {}
        groups = qs.order_by().values(*fields).annotate(value=Sum("amount")) if fields else [qs.aggregate(value=Sum("amount"))]
        for row in groups:
            values = {}
            if "supplier" in dimensions:
                values["supplier"] = f"{row['supplier_id']}:{row['supplier__name']}"
            for dimension in set(dimensions) & {"day", "month"}:
                values[dimension] = self._dimension_value(dimension, row[dimension])
            result[self._key(dimensions, values)] = (values, {"supplier_payment_amount": money(row["value"])})
        return result

    def _current_stock_data(self, requested, dimensions, filters):
        query = InventoryQueries(principal=self.principal, operation="get_inventory_summary", parameters=filters)
        branch_ids = filters.get("branch_ids", [self.branch_id])
        if "branch" in dimensions:
            self.p["branch_ids"] = branch_ids
            self._authorized_branches()
        result = {}
        for branch_id in branch_ids:
            qs = query.positions(branch_id)
            fields = ["id", "name", "unit"] if "ingredient" in dimensions else []
            groups = (qs.order_by().values(*fields).annotate(value=Sum("stock_value"))
                      if fields else [qs.aggregate(value=Sum("stock_value"))])
            for row in groups:
                values = {}
                if "ingredient" in dimensions:
                    values["ingredient"] = f"{row['id']}:{row['name']}:{row['unit']}"
                if "branch" in dimensions:
                    values["branch"] = branch_id
                key = self._key(dimensions, values)
                amount_value = money(row["value"])
                if key not in result:
                    result[key] = (values, {"current_stock_value": amount_value})
                else:
                    result[key][1]["current_stock_value"] += amount_value
        return result

    def run(self):
        metrics, dimensions, filters = self._validate()
        current_only = all(METRIC_REGISTRY[metric_id].current_state for metric_id in metrics)
        start, end = (None, None) if current_only else self._dates()
        by_source = defaultdict(list)
        for metric_id in metrics:
            by_source[METRIC_REGISTRY[metric_id].source].append(metric_id)
        datasets = []
        for source, selected in by_source.items():
            if source == "orders":
                datasets.append(self._order_data(selected, dimensions, filters, start, end))
            elif source == "menu":
                datasets.append(self._menu_data(selected, dimensions, filters, start, end))
            elif source == "financial":
                datasets.append(self._financial_data(selected, dimensions, filters, start, end))
            elif source == "procurement":
                datasets.append(self._procurement_data(selected, dimensions, filters, start, end))
            elif source == "movements":
                datasets.append(self._movement_data(selected, dimensions, filters, start, end))
            elif source in {"attendance", "salary_payments", "salary_advances"}:
                datasets.append(self._hr_activity_data(source, selected, dimensions, filters, start, end))
            elif source == "supplier_payments":
                datasets.append(self._supplier_payments_data(selected, dimensions, filters, start, end))
            elif source == "current_stock":
                datasets.append(self._current_stock_data(selected, dimensions, filters))
            else:
                raise ReportingQueryError("INVALID_PARAMETERS")

        combined = {}
        for dataset in datasets:
            for key, (dimension_values, values) in dataset.items():
                row = combined.setdefault(key, {"dimensions": dimension_values, "metrics": {}})
                row["metrics"].update(values)
        for row in combined.values():
            for metric_id in metrics:
                if metric_id not in row["metrics"]:
                    definition = METRIC_REGISTRY[metric_id]
                    row["metrics"][metric_id] = 0 if definition.value_type == "integer" else ZERO
        rows = list(combined.values())
        sort = self.p.get("sort", {})
        sort_metric = sort.get("metric", metrics[0])
        reverse = sort.get("direction", "desc") == "desc"
        rows.sort(key=lambda row: (
            row["metrics"].get(sort_metric) is None,
            (-Decimal(row["metrics"].get(sort_metric) or 0) if reverse
             else Decimal(row["metrics"].get(sort_metric) or 0)),
            tuple(str(row["dimensions"].get(dimension, "")) for dimension in dimensions),
        ))
        totals = {}
        for metric_id in metrics:
            values = [row["metrics"][metric_id] for row in rows if row["metrics"][metric_id] is not None]
            definition = METRIC_REGISTRY[metric_id]
            if definition.aggregation == "ratio" and metric_id == "average_successful_order_value":
                revenue = sum((Decimal(row["metrics"].get("__successful_revenue") or 0) for row in rows), ZERO)
                count = sum((int(row["metrics"].get("__successful_count") or 0) for row in rows), 0)
                totals[metric_id] = money(revenue / count) if count else ZERO
            elif definition.value_type == "integer":
                totals[metric_id] = sum((int(value) for value in values), 0)
            elif any(value is None for value in (row["metrics"][metric_id] for row in rows)):
                totals[metric_id] = None
            else:
                totals[metric_id] = money(sum((Decimal(value) for value in values), ZERO))
        for row in rows:
            row["metrics"] = {key: value for key, value in row["metrics"].items() if not key.startswith("__")}
        limit = self.p.get("limit", 50)
        return {
            **self._operational_meta(
                "analytical_report", start, end,
                basis="Metric-specific date bases are disclosed in metric_metadata.",
                limitations=("Independent domain aggregates are combined only on explicit approved grouping keys; no cross-domain raw-row join is used.",),
            ),
            "requested_metrics": metrics,
            "dimensions": dimensions,
            "filters": filters,
            "metric_metadata": [row for row in metric_catalogue() if row["metric_id"] in metrics],
            "totals": totals,
            "rows": rows[:limit],
            "total_group_count": len(rows),
            "returned_group_count": min(len(rows), limit),
            "truncated": len(rows) > limit,
        }
