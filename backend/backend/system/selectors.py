"""Permission-safe cross-domain financial reporting selectors.

These selectors compose the existing authoritative domain selectors.  They are
read-only and deliberately keep current liabilities separate from period
activity.  Money remains Decimal until the Business Analyst JSON adapter runs.
"""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from zoneinfo import ZoneInfo

from django.db.models import Count, DecimalField, ExpressionWrapper, F, Q, Sum, Value
from django.db.models.functions import Abs, Coalesce, TruncDate
from django.utils import timezone

from contractors.selectors import ContractorQueries, total as contractor_total
from expenses.selectors import ExpenseQueries
from inventory.models import MenuItemIngredient
from inventory.selectors import InventoryQueries, total as inventory_total
from inventory.services import get_effective_cost_per_unit
from orders.models import OrderItem
from orders.selectors import OrdersQueries, SUCCESS, SCALE
from reports.selectors import MenuSalesQueries
from restaurants.models import Branch, Restaurant
from users.selectors import HRPayrollQueries, RECOGNIZED, payroll_values


KABUL = ZoneInfo("Asia/Kabul")
ZERO = Decimal("0.00")
MONEY = DecimalField(max_digits=32, decimal_places=4)
CENT = Decimal("0.01")
PERCENT = Decimal("0.01")


class ReportingQueryError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def money(value):
    return Decimal(value or 0).quantize(CENT, rounding=ROUND_HALF_UP)


def percent(numerator, denominator):
    denominator = Decimal(denominator or 0)
    if denominator == 0:
        return None
    return (Decimal(numerator or 0) * 100 / denominator).quantize(PERCENT, rounding=ROUND_HALF_UP)


def period_key(day, group_by):
    if group_by == "day":
        return day
    if group_by == "week":
        return day - timedelta(days=day.weekday())
    return day.replace(day=1)


def period_keys(start, end, group_by):
    current = period_key(start, group_by)
    last = period_key(end, group_by)
    while current <= last:
        yield current
        if group_by == "day":
            current += timedelta(days=1)
        elif group_by == "week":
            current += timedelta(days=7)
        else:
            current = (current.replace(day=28) + timedelta(days=4)).replace(day=1)


class FinancialReportingQueries:
    """Compose complete authorized aggregates without invoking the AI layer."""

    METRICS = (
        "successful_order_revenue",
        "estimated_cogs",
        "estimated_gross_profit",
        "gross_profit_margin",
        "estimated_waste_cost",
        "ordinary_operating_expenses",
        "contractor_service_expense",
        "payroll_expense",
        "total_report_defined_costs",
        "estimated_net_profit",
        "estimated_net_profit_margin",
    )
    ORDER_COMPARISON_METRICS = (
        "successful_order_count",
        "average_successful_order_value",
    )
    SALES_COMPARISON_METRICS = (
        "successful_order_revenue",
        *ORDER_COMPARISON_METRICS,
    )
    COMPARISON_METRICS = METRICS + ORDER_COMPARISON_METRICS

    def __init__(self, *, principal, operation, parameters):
        self.principal = principal
        self.operation = operation
        self.p = dict(parameters)
        try:
            self.restaurant_id = int(principal.restaurant_id)
            self.branch_id = int(principal.branch_id)
            self.restaurant = Restaurant.objects.get(pk=self.restaurant_id)
            self.branch = Branch.objects.get(
                pk=self.branch_id, restaurant_id=self.restaurant_id, is_active=True
            )
        except (TypeError, ValueError, Restaurant.DoesNotExist, Branch.DoesNotExist):
            raise ReportingQueryError("PERMISSION_DENIED") from None

    def _range(self, prefix="", *, required=True):
        low = prefix + "date_from"
        high = prefix + "date_to"
        if required and (low not in self.p or high not in self.p):
            raise ReportingQueryError("INVALID_PARAMETERS")
        if (low in self.p) != (high in self.p):
            raise ReportingQueryError("INVALID_PARAMETERS")
        if low not in self.p:
            return None, None
        try:
            start, end = date.fromisoformat(self.p[low]), date.fromisoformat(self.p[high])
        except (TypeError, ValueError):
            raise ReportingQueryError("INVALID_PARAMETERS") from None
        if start > end or (end - start).days > 36525:
            raise ReportingQueryError("INVALID_PARAMETERS")
        return start, end

    def _params(self, start, end, **extra):
        return {"date_from": start.isoformat(), "date_to": end.isoformat(), **extra}

    @staticmethod
    def _validate_group_range(start, end, group_by):
        # Complete rows are returned (not a first page masquerading as totals),
        # so bound the number of materialized periods to the operation budget.
        if sum(1 for _ in period_keys(start, end, group_by)) > 120:
            raise ReportingQueryError("INVALID_PARAMETERS")

    def _scope(self):
        return {
            "mode": "trusted_active_branch",
            "restaurant_id": self.restaurant_id,
            "branch": {"id": self.branch_id, "name": self.branch.name},
        }

    def _meta(self, report_type, start=None, end=None, *, date_basis, limitations=()):
        return {
            "report_type": report_type,
            "scope": self._scope(),
            "currency": "AFN",
            "timezone": "Asia/Kabul",
            "as_of": timezone.now(),
            "period": {
                "date_from": start.isoformat() if start else None,
                "date_to": end.isoformat() if end else None,
            },
            "date_basis": date_basis,
            "calculation_basis": [
                "Successful revenue uses Completed/Delivered orders and current order charge rules.",
                "COGS and waste are estimates using current effective recipe/ingredient costs.",
                "Ordinary expenses use the saved AFN-equivalent amount once.",
                "Contractor expense uses non-draft invoices by invoice date.",
                "Payroll expense uses Approved/Paid earned cost by approval date, falling back to period end.",
            ],
            "limitations": list(limitations),
        }

    @staticmethod
    def _top_groups(rows, *, key, value, limit):
        ordered = sorted(rows, key=lambda row: (-Decimal(row[value] or 0), str(row[key])))
        top = ordered[:limit]
        return {
            "groups": [
                {"label": str(row[key] or "Unspecified"), "amount_afn": money(row[value])}
                for row in top
            ],
            "total_groups": len(ordered),
            "other_amount_afn": money(
                sum((Decimal(row[value] or 0) for row in ordered[len(top):]), ZERO)
            ),
        }

    def _order_costs(self, order_query, group_by=None):
        """Current recipe estimate for the exact safe successful order cohort."""
        orders = order_query.order_queryset().filter(status__in=SUCCESS)
        order_ids = orders.values("pk")
        items = list(
            OrderItem.objects.filter(order_id__in=order_ids)
            .exclude(status="cancelled")
            .select_related("order", "menu_item", "platter")
            .prefetch_related("platter__items__menu_item")
        )

        menu_ids = {item.menu_item_id for item in items if item.menu_item_id}
        platter_components = {}
        invalid_platter_component_count = 0
        for item in items:
            if not item.platter_id:
                continue
            components = []
            for component in item.platter.items.all():
                product = component.menu_item
                if (
                    product.restaurant_id != self.restaurant_id
                    or product.branch_id not in (None, self.branch_id)
                ):
                    invalid_platter_component_count += 1
                    components.append((component, False))
                    continue
                menu_ids.add(component.menu_item_id)
                components.append((component, True))
            platter_components[item.pk] = components

        recipes = defaultdict(list)
        inconsistent_recipe_count = 0
        raw_recipes = MenuItemIngredient.objects.filter(menu_item_id__in=menu_ids).select_related(
            "ingredient"
        )
        for recipe in raw_recipes:
            ingredient = recipe.ingredient
            if (
                ingredient.restaurant_id != self.restaurant_id
                or ingredient.branch_id not in (None, self.branch_id)
            ):
                inconsistent_recipe_count += 1
                continue
            recipes[recipe.menu_item_id].append(recipe)

        costs = {}
        missing_products = set()
        for menu_id in menu_ids:
            selected = recipes.get(menu_id, [])
            if not selected:
                missing_products.add(menu_id)
            costs[menu_id] = sum(
                (
                    Decimal(recipe.quantity_required)
                    * Decimal(get_effective_cost_per_unit(recipe.ingredient, self.branch) or 0)
                    for recipe in selected
                ),
                ZERO,
            )

        grouped = defaultdict(lambda: ZERO)
        total_cost = ZERO
        uncosted_line_count = 0
        for item in items:
            complete = True
            if item.menu_item_id:
                unit_cost = costs.get(item.menu_item_id, ZERO)
                complete = item.menu_item_id not in missing_products
            else:
                unit_cost = ZERO
                components = platter_components.get(item.pk, [])
                if not components:
                    complete = False
                for component, valid in components:
                    if not valid:
                        complete = False
                        continue
                    unit_cost += Decimal(component.quantity) * costs.get(component.menu_item_id, ZERO)
                    if component.menu_item_id in missing_products:
                        complete = False
            value = Decimal(item.quantity) * unit_cost
            total_cost += value
            if not complete:
                uncosted_line_count += 1
            if group_by:
                day = timezone.localtime(item.order.created_at, KABUL).date()
                grouped[period_key(day, group_by)] += value

        return money(total_cost), {key: money(value) for key, value in grouped.items()}, {
            "sold_line_count": len(items),
            "uncosted_sold_line_count": uncosted_line_count,
            "missing_recipe_product_count": len(missing_products),
            "inconsistent_recipe_count": inconsistent_recipe_count,
            "invalid_platter_component_count": invalid_platter_component_count,
        }

    def _financial_metrics(self, start, end, *, group_by=None, breakdown_limit=10):
        params = self._params(start, end)
        order_query = OrdersQueries(
            principal=self.principal, operation="get_order_sales_summary", parameters=params
        )
        orders = order_query.order_queryset().filter(status__in=SUCCESS)
        order_metrics = order_query.metrics(orders)
        revenue = money(order_metrics["successful_order_revenue"])
        cogs, cogs_groups, cost_quality = self._order_costs(order_query, group_by)

        expenses = ExpenseQueries(
            restaurant_id=self.restaurant_id, branch_id=self.branch_id, parameters=params
        ).filtered()
        ordinary = money(expenses.aggregate(value=Sum("amount_afn"))["value"])

        contractors = ContractorQueries(
            restaurant_id=self.restaurant_id, branch_id=self.branch_id, parameters=params
        )
        contractor_invoices = contractors.filter_invoices().exclude(status="draft")
        contractor_expense = money(contractor_total(contractor_invoices, "total_amount"))

        payroll_query = HRPayrollQueries(
            principal=self.principal,
            operation="get_payroll_cost_summary",
            parameters={**params, "date_basis": "finance_recognition"},
        )
        payrolls = payroll_query.payroll_queryset().filter(status__in=RECOGNIZED)
        payroll_raw = payroll_query.payroll_totals(payrolls)
        payroll_expense = money(payroll_raw["recognized_expense"])

        inventory = InventoryQueries(
            principal=self.principal,
            operation="get_waste_summary",
            parameters={**params, "movement_type": "waste"},
        )
        waste_rows = inventory.filtered_movements().filter(movement_type="waste")
        waste_cost_expression = ExpressionWrapper(
            Abs(F("change_quantity"))
            * Coalesce(F("unit_cost"), F("ingredient__cost_per_unit")),
            output_field=MONEY,
        )
        waste_cost = money(waste_rows.aggregate(value=Sum(waste_cost_expression))["value"])

        total_costs = cogs + waste_cost + ordinary + contractor_expense + payroll_expense
        gross_profit = revenue - cogs
        net_profit = revenue - total_costs
        cogs_complete = not any(cost_quality[key] for key in (
            "uncosted_sold_line_count", "inconsistent_recipe_count", "invalid_platter_component_count"
        ))
        excluded_orders = order_query.raw_orders.filter(
            created_at__date__gte=start, created_at__date__lte=end
        ).exclude(pk__in=order_query.orders.values("pk")).count()
        coverage = {
            **cost_quality,
            "cogs_complete": cogs_complete,
            "waste_cost_complete": True,
            "profit_estimate_complete": cogs_complete,
            "excluded_unsafe_order_count": excluded_orders,
            "legacy_price_fallback_line_count": order_metrics["legacy_price_fallback_line_count"],
            "warnings": [],
        }
        if not cogs_complete:
            coverage["warnings"].append(
                "Estimated COGS is incomplete because one or more sold products lack a complete authorized recipe/cost path."
            )
        if excluded_orders:
            coverage["warnings"].append(
                "Unsafe cross-scope order relations were excluded from every order-derived amount."
            )
        coverage["warnings"].append(
            "Profit is a management estimate using current recipe costs, not audited historical inventory cost."
        )

        metrics = {
            "successful_order_revenue": revenue,
            "estimated_cogs": cogs,
            "estimated_gross_profit": money(gross_profit),
            "gross_profit_margin": percent(gross_profit, revenue),
            "estimated_waste_cost": waste_cost,
            "ordinary_operating_expenses": ordinary,
            "contractor_service_expense": contractor_expense,
            "payroll_expense": payroll_expense,
            "total_report_defined_costs": money(total_costs),
            "estimated_net_profit": money(net_profit),
            "estimated_net_profit_margin": percent(net_profit, revenue),
        }

        breakdowns = None
        if breakdown_limit:
            expense_groups = list(
                expenses.order_by().values("name").annotate(value=Sum("amount_afn"))
            )
            contractor_groups = list(
                contractor_invoices.order_by().values("contractor__name").annotate(
                    value=Sum("total_amount")
                )
            )
            payroll_groups = list(
                payroll_values(payrolls).order_by().values("staff__role").annotate(
                    value=Sum("earned_cost")
                )
            )
            waste_groups = list(
                waste_rows.order_by().values("ingredient__name").annotate(
                    value=Sum(waste_cost_expression)
                )
            )
            breakdowns = {
                "ordinary_expenses": self._top_groups(
                    expense_groups, key="name", value="value", limit=breakdown_limit
                ),
                "contractor_services": self._top_groups(
                    contractor_groups,
                    key="contractor__name",
                    value="value",
                    limit=breakdown_limit,
                ),
                "payroll_by_role": self._top_groups(
                    payroll_groups,
                    key="staff__role",
                    value="value",
                    limit=breakdown_limit,
                ),
                "waste_by_ingredient": self._top_groups(
                    waste_groups,
                    key="ingredient__name",
                    value="value",
                    limit=breakdown_limit,
                ),
            }

        groups = None
        if group_by:
            days = list(period_keys(start, end, group_by))
            groups = {
                day: {
                    "period_start": day,
                    "successful_order_revenue": ZERO,
                    "estimated_cogs": cogs_groups.get(day, ZERO),
                    "ordinary_operating_expenses": ZERO,
                    "contractor_service_expense": ZERO,
                    "payroll_expense": ZERO,
                    "estimated_waste_cost": ZERO,
                }
                for day in days
            }

            for created_at, value_units in orders.values_list("created_at", "_value_units"):
                day = timezone.localtime(created_at, KABUL).date()
                groups[period_key(day, group_by)]["successful_order_revenue"] += (
                    Decimal(value_units or 0) / SCALE
                )
            for row in expenses.order_by().values("date").annotate(value=Sum("amount_afn")):
                groups[period_key(row["date"], group_by)]["ordinary_operating_expenses"] += Decimal(row["value"] or 0)
            for row in contractor_invoices.order_by().values("invoice_date").annotate(value=Sum("total_amount")):
                groups[period_key(row["invoice_date"], group_by)]["contractor_service_expense"] += Decimal(row["value"] or 0)
            for row in payrolls.values("approved_at", "period_end", "earned_cost"):
                recognized = (
                    timezone.localtime(row["approved_at"], KABUL).date()
                    if row["approved_at"]
                    else row["period_end"]
                )
                groups[period_key(recognized, group_by)]["payroll_expense"] += Decimal(row["earned_cost"] or 0)
            for row in waste_rows.annotate(day=TruncDate("created_at", tzinfo=KABUL)).values("day").annotate(value=Sum(waste_cost_expression)):
                groups[period_key(row["day"], group_by)]["estimated_waste_cost"] += Decimal(row["value"] or 0)

            rows = []
            for day in days:
                row = groups[day]
                for key in tuple(row):
                    if key != "period_start":
                        row[key] = money(row[key])
                rows.append(row)

            # Per-group cent rounding must not make the visible complete trend
            # disagree with the report total. Apply any cent residual to the
            # final bucket, then derive gross/net values from reconciled parts.
            base_metrics = (
                "successful_order_revenue", "estimated_cogs", "estimated_waste_cost",
                "ordinary_operating_expenses", "contractor_service_expense", "payroll_expense",
            )
            for key in base_metrics:
                delta = money(metrics[key] - sum((row[key] for row in rows), ZERO))
                rows[-1][key] = money(rows[-1][key] + delta)
            for row in rows:
                row["estimated_gross_profit"] = money(
                    row["successful_order_revenue"] - row["estimated_cogs"]
                )
                costs = sum(
                    (row[key] for key in (
                        "estimated_cogs", "estimated_waste_cost", "ordinary_operating_expenses",
                        "contractor_service_expense", "payroll_expense"
                    )), ZERO
                )
                row["estimated_net_profit"] = money(row["successful_order_revenue"] - costs)
                row["profit_margin"] = percent(
                    row["estimated_net_profit"], row["successful_order_revenue"]
                )
                row["cost_complete"] = cogs_complete
            groups = rows

        return {
            "metrics": metrics,
            # Internal authoritative Orders values used by period comparison.
            # Keep them separate so the financial-performance output contract
            # does not acquire unrelated count/average fields.
            "order_metrics": {
                "successful_order_revenue": revenue,
                "successful_order_count": order_metrics["successful_order_count"],
                "average_successful_order_value": money(
                    order_metrics["average_successful_order_value"]
                ),
            },
            "coverage": coverage,
            "breakdowns": breakdowns,
            "groups": groups,
        }

    def _order_comparison_metrics(self, start, end):
        """Return only authoritative Orders values for a sales-only comparison."""
        parameters = self._params(start, end)
        query = OrdersQueries(
            principal=self.principal,
            operation="get_order_sales_summary",
            parameters=parameters,
        )
        rows = query.order_queryset().filter(status__in=SUCCESS)
        metrics = query.metrics(rows)
        excluded = query.raw_orders.filter(
            created_at__date__gte=start, created_at__date__lte=end
        ).exclude(pk__in=query.orders.values("pk")).count()
        warnings = [
            "Cost and profit coverage was not evaluated because only successful-order sales metrics were requested."
        ]
        if excluded:
            warnings.append(
                "Unsafe cross-scope order relations were excluded from every order-derived value."
            )
        return {
            "metrics": {},
            "order_metrics": {
                "successful_order_revenue": money(metrics["successful_order_revenue"]),
                "successful_order_count": metrics["successful_order_count"],
                "average_successful_order_value": money(
                    metrics["average_successful_order_value"]
                ),
            },
            "coverage": {
                "sold_line_count": metrics["non_cancelled_line_count"],
                "uncosted_sold_line_count": None,
                "missing_recipe_product_count": None,
                "inconsistent_recipe_count": None,
                "invalid_platter_component_count": None,
                "cogs_complete": None,
                "waste_cost_complete": None,
                "profit_estimate_complete": None,
                "excluded_unsafe_order_count": excluded,
                "legacy_price_fallback_line_count": metrics["legacy_price_fallback_line_count"],
                "warnings": warnings,
            },
        }

    def performance(self):
        start, end = self._range()
        result = self._financial_metrics(start, end, breakdown_limit=0)
        return {
            **self._meta(
                "financial_performance",
                start,
                end,
                date_basis="Source-specific dates within inclusive Kabul business dates.",
                limitations=(
                    "Estimated profit is not audited accounting profit and excludes taxes, depreciation, financing and unrecorded activity.",
                    "Supplier purchases and settlement payments are not added to report-defined costs.",
                ),
            ),
            "metrics": result["metrics"],
            "coverage": result["coverage"],
        }

    def cost_breakdown(self):
        start, end = self._range()
        result = self._financial_metrics(
            start, end, breakdown_limit=self.p.get("detail_limit", 10)
        )
        m = result["metrics"]
        total = m["total_report_defined_costs"]
        revenue = m["successful_order_revenue"]
        categories = []
        for name, key, complete in (
            ("estimated_cogs", "estimated_cogs", result["coverage"]["cogs_complete"]),
            ("estimated_waste_cost", "estimated_waste_cost", result["coverage"]["waste_cost_complete"]),
            ("ordinary_expenses", "ordinary_operating_expenses", True),
            ("contractor_service_expense", "contractor_service_expense", True),
            ("payroll_expense", "payroll_expense", True),
        ):
            value = m[key]
            categories.append({
                "category": name,
                "amount_afn": value,
                "percent_of_available_report_defined_costs": percent(value, total),
                "percent_of_successful_revenue": percent(value, revenue),
                "complete": complete,
            })
        return {
            **self._meta(
                "financial_cost_breakdown", start, end,
                date_basis="The same source-specific recognition dates as the financial performance report.",
                limitations=("Percentages use available report-defined estimates; incomplete COGS remains explicitly flagged.",),
            ),
            "categories": categories,
            "total_available_report_defined_costs": total,
            "successful_order_revenue": revenue,
            "breakdowns": result["breakdowns"],
            "coverage": result["coverage"],
        }

    def obligations(self):
        limit = self.p.get("detail_limit", 10)
        include = self.p.get("include_details", False)
        inventory = InventoryQueries(
            principal=self.principal, operation="get_suppliers_summary", parameters={}
        )
        suppliers = inventory.financial_suppliers(inventory.suppliers)
        supplier_current = inventory.current_suppliers()

        contractors = ContractorQueries(
            restaurant_id=self.restaurant_id, branch_id=self.branch_id, parameters={}
        )
        contractor_current = contractors.summary()["current"]
        providers = contractors.financial_contractors(contractors.contractors)

        payroll = HRPayrollQueries(
            principal=self.principal,
            operation="get_outstanding_salaries_summary",
            parameters={},
        )
        payrolls = payroll_values(payroll.payrolls.filter(status="approved"))
        payroll_current = payroll.payroll_totals(payrolls)

        supplier_payable = money(supplier_current["aggregate_net_first_balance"])
        contractor_payable = money(contractor_current["outstanding_balance"])
        salary_payable = money(payroll_current["approved_outstanding"])

        details = {"suppliers": [], "contractors": [], "staff": []}
        if include:
            details["suppliers"] = [
                {"id": row["id"], "name": row["name"], "amount_afn": money(row["balance"])}
                for row in suppliers.filter(balance__gt=0).order_by("-balance", "pk").values("id", "name", "balance")[:limit]
            ]
            details["contractors"] = [
                {"id": row["id"], "name": row["name"], "amount_afn": money(row["balance"])}
                for row in providers.filter(balance__gt=0).order_by("-balance", "pk").values("id", "name", "balance")[:limit]
            ]
            details["staff"] = [
                {"id": row["staff_id"], "name": row["staff__name"], "amount_afn": money(row["amount"])}
                for row in payrolls.filter(current_remaining__gt=0).order_by().values("staff_id", "staff__name").annotate(amount=Sum("current_remaining")).order_by("-amount", "staff_id")[:limit]
            ]

        categories = [
            {
                "category": "supplier_payables",
                "amount_afn": supplier_payable,
                "positive_account_count": suppliers.filter(balance__gt=0).count(),
                "net_account_balance_afn": supplier_payable,
                "sum_positive_account_balances_afn": money(supplier_current["sum_supplier_balances"]),
                "positive_invoice_remaining_afn": money(supplier_current["recognized_invoice_remaining"]),
            },
            {
                "category": "contractor_payables",
                "amount_afn": contractor_payable,
                "positive_account_count": providers.filter(balance__gt=0).count(),
                "net_account_balance_afn": contractor_payable,
                "sum_positive_account_balances_afn": money(contractor_current["sum_contractor_balances"]),
                "positive_invoice_remaining_afn": money(contractor_current["recognized_invoice_balances"]),
            },
            {
                "category": "approved_net_salaries",
                "amount_afn": salary_payable,
                "positive_account_count": payroll_current["outstanding_employee_count"],
                "net_account_balance_afn": salary_payable,
                "sum_positive_account_balances_afn": salary_payable,
                "positive_invoice_remaining_afn": salary_payable,
            },
        ]
        return {
            **self._meta(
                "financial_obligations",
                date_basis="Current stored balances after all recorded settlements; not a historical period-end snapshot.",
                limitations=(
                    "Alternative account-level and invoice-level representations are shown for reconciliation and are not added together.",
                    "Draft supplier and contractor invoices and draft payroll records are excluded.",
                ),
            ),
            "categories": categories,
            "combined_current_outstanding_obligations": money(
                supplier_payable + contractor_payable + salary_payable
            ),
            "details_included": include,
            "detail_limit": limit,
            "details": details,
        }

    @staticmethod
    def _payment_methods(qs):
        return [
            {
                "payment_method": row["payment_method"],
                "transaction_count": row["count"],
                "amount_afn": money(row["amount"]),
            }
            for row in qs.order_by().values("payment_method").annotate(
                count=Count("pk"), amount=Sum("amount")
            ).order_by("payment_method")
        ]

    def cash_activity(self):
        start, end = self._range()
        params = self._params(start, end)
        group_by = self.p.get("group_by", "month")
        self._validate_group_range(start, end, group_by)
        order_query = OrdersQueries(
            principal=self.principal, operation="get_order_sales_summary", parameters=params
        )
        orders = order_query.order_queryset().filter(status__in=SUCCESS)
        inflow = money(order_query.metrics(orders)["successful_order_revenue"])

        inventory = InventoryQueries(
            principal=self.principal,
            operation="get_supplier_payments_summary",
            parameters=params,
        )
        supplier_payments = inventory.filtered_payments()
        contractors = ContractorQueries(
            restaurant_id=self.restaurant_id, branch_id=self.branch_id, parameters=params
        )
        contractor_payments = contractors.filter_payments()
        payroll = HRPayrollQueries(
            principal=self.principal,
            operation="get_payroll_payments_summary",
            parameters=params,
        )
        payroll_payments = payroll.payment_queryset()
        advances_query = HRPayrollQueries(
            principal=self.principal,
            operation="get_salary_advances_summary",
            parameters=params,
        )
        advances = advances_query.advance_queryset()
        expenses = ExpenseQueries(
            restaurant_id=self.restaurant_id, branch_id=self.branch_id, parameters=params
        ).filtered()

        categories = {
            "supplier_payments": money(inventory_total(supplier_payments, "amount")),
            "contractor_payments": money(contractor_total(contractor_payments, "amount")),
            "salary_payments": money(payroll.payment_totals(payroll_payments)["amount"]),
            "salary_advances": money(advances_query.advance_totals(advances)["amount"]),
            "ordinary_expenses_assumed_paid": money(expenses.aggregate(value=Sum("amount_afn"))["value"]),
        }
        total_out = money(sum(categories.values(), ZERO))

        trend = {
            key: {"period_start": key, "sales_based_inflow_proxy": ZERO, **{name: ZERO for name in categories}}
            for key in period_keys(start, end, group_by)
        }
        for created_at, units in orders.values_list("created_at", "_value_units"):
            day = timezone.localtime(created_at, KABUL).date()
            trend[period_key(day, group_by)]["sales_based_inflow_proxy"] += Decimal(units or 0) / SCALE
        for name, qs, field in (
            ("supplier_payments", supplier_payments, "date"),
            ("contractor_payments", contractor_payments, "date"),
            ("salary_payments", payroll_payments, "date"),
            ("salary_advances", advances, "date"),
        ):
            for row in qs.order_by().values(field).annotate(value=Sum("amount")):
                trend[period_key(row[field], group_by)][name] += Decimal(row["value"] or 0)
        for row in expenses.order_by().values("date").annotate(value=Sum("amount_afn")):
            trend[period_key(row["date"], group_by)]["ordinary_expenses_assumed_paid"] += Decimal(row["value"] or 0)
        trends = []
        for row in trend.values():
            for key in tuple(row):
                if key != "period_start":
                    row[key] = money(row[key])
            trends.append(row)
        for key, expected in (("sales_based_inflow_proxy", inflow), *categories.items()):
            delta = money(expected - sum((row[key] for row in trends), ZERO))
            trends[-1][key] = money(trends[-1][key] + delta)
        for row in trends:
            row["known_or_assumed_outflows"] = money(sum((row[key] for key in categories), ZERO))
            row["inflow_proxy_less_outflows"] = money(row["sales_based_inflow_proxy"] - row["known_or_assumed_outflows"])

        return {
            **self._meta(
                "financial_cash_activity", start, end,
                date_basis="Order creation for the sales proxy; payment/advance/expense transaction dates for outflows.",
                limitations=(
                    "This is not a verified cash-flow statement or a measure of cash on hand or bank balances.",
                    "Customer collection transactions are unavailable; successful-order revenue is only a sales-based inflow proxy.",
                    "Ordinary expenses are treated as paid on their saved expense date under the existing Finance assumption.",
                ),
            ),
            "sales_based_inflow_proxy": inflow,
            "outflows": [
                {"category": key, "amount_afn": value} for key, value in categories.items()
            ],
            "total_known_or_assumed_outflows": total_out,
            "inflow_proxy_less_outflows": money(inflow - total_out),
            "payment_method_breakdowns": {
                "supplier_payments": self._payment_methods(supplier_payments),
                "contractor_payments": self._payment_methods(contractor_payments),
                "salary_payments": self._payment_methods(payroll_payments),
            },
            "group_by": group_by,
            "trends": trends,
        }

    def profit_trend(self):
        start, end = self._range()
        group_by = self.p.get("group_by", "month")
        self._validate_group_range(start, end, group_by)
        result = self._financial_metrics(start, end, group_by=group_by, breakdown_limit=0)
        return {
            **self._meta(
                "profit_trend", start, end,
                date_basis="Inclusive Kabul dates; Monday-based weeks; each source retains its own recognition date.",
                limitations=("Historical COGS and waste are estimates using current ingredient cost inputs.",),
            ),
            "group_by": group_by,
            "totals": result["metrics"],
            "groups": result["groups"],
            "coverage": result["coverage"],
        }

    def compare_periods(self):
        a_start, a_end = self._range("period_a_")
        b_start, b_end = self._range("period_b_")
        selected = self.p.get("metrics") or list(self.METRICS)
        if any(key not in self.COMPARISON_METRICS for key in selected):
            raise ReportingQueryError("INVALID_PARAMETERS")
        sales_only = all(key in self.SALES_COMPARISON_METRICS for key in selected)
        fetch = self._order_comparison_metrics if sales_only else (
            lambda start, end: self._financial_metrics(start, end, breakdown_limit=0)
        )
        a, b = fetch(a_start, a_end), fetch(b_start, b_end)
        rows = []
        for key in selected:
            source = "order_metrics" if key in self.SALES_COMPARISON_METRICS else "metrics"
            av, bv = a[source][key], b[source][key]
            if av is None or bv is None:
                difference = None
            elif key == "successful_order_count":
                difference = bv - av
            else:
                difference = money(bv - av)
            change = None if difference is None or av == 0 else percent(difference, abs(av))
            direction = "undefined" if difference is None else "increase" if difference > 0 else "decrease" if difference < 0 else "unchanged"
            notes = []
            if "cogs" in key or "profit" in key:
                if not a["coverage"]["profit_estimate_complete"] or not b["coverage"]["profit_estimate_complete"]:
                    notes.append("At least one period has incomplete recipe-cost coverage.")
                notes.append("Profit/COGS uses current cost inputs and is an estimate.")
            if av == 0:
                notes.append("Percentage change is undefined because Period A is zero.")
            rows.append({
                "metric": key,
                "unit": "count" if key == "successful_order_count" else "percent" if "margin" in key else "AFN",
                "period_a_value": av,
                "period_b_value": bv,
                "absolute_difference": difference,
                "percentage_change": change,
                "direction": direction,
                "coverage_notes": notes,
            })
        limitations = [
            "Current outstanding liabilities are intentionally not comparable period metrics."
        ]
        if sales_only:
            limitations.append(
                "Cost and profit sources were not queried for this sales-only comparison."
            )
        metadata = self._meta(
                "period_comparison",
                date_basis="Two independent inclusive Kabul periods using identical source-specific recognition rules.",
                limitations=limitations,
            )
        if sales_only:
            metadata["calculation_basis"] = [metadata["calculation_basis"][0]]
        return {
            **metadata,
            "period_a": {"date_from": a_start, "date_to": a_end},
            "period_b": {"date_from": b_start, "date_to": b_end},
            "comparisons": rows,
            "period_a_coverage": a["coverage"],
            "period_b_coverage": b["coverage"],
        }

    @staticmethod
    def _measure(name, value, date_basis, unit="AFN"):
        return {"name": name, "value": value, "unit": unit, "date_basis": date_basis}

    @staticmethod
    def _comparison(left, right, left_value, right_value, explanation, expected=False, remaining=None):
        return {
            "left_measure": left,
            "right_measure": right,
            "difference": money(Decimal(left_value or 0) - Decimal(right_value or 0)),
            "expected_to_match": expected,
            "explained_difference": explanation,
            "remaining_unexplained_difference": remaining,
        }

    def reconciliation(self):
        kind = self.p["reconciliation_type"]
        start, end = self._range(required=False)
        if start is None and kind in {
            "order_revenue_vs_menu_sales", "payroll", "purchases_vs_inventory_movements"
        }:
            end = timezone.localdate(timezone=KABUL)
            start = end - timedelta(days=29)
        params = self._params(start, end) if start else {}
        measures, comparisons, supporting, warnings = [], [], [], []

        if kind == "order_revenue_vs_menu_sales":
            orders = OrdersQueries(
                principal=self.principal, operation="get_order_sales_summary", parameters=params
            )
            order_rows = orders.order_queryset().filter(status__in=SUCCESS)
            order_values = orders.metrics(order_rows)
            menu = MenuSalesQueries(
                principal=self.principal, operation="get_menu_sales_summary", parameters=params
            ).sales_summary()
            order_revenue = money(order_values["successful_order_revenue"])
            menu_revenue = money(menu["totals"]["net_revenue"])
            delivery = money(order_values["successful_delivery_revenue"])
            reservation = money(order_values["successful_reservation_revenue"])
            explained = delivery + reservation
            remainder = money(order_revenue - menu_revenue - explained)
            measures = [
                self._measure("successful_order_revenue", order_revenue, "Order.created_at"),
                self._measure("net_menu_item_sales", menu_revenue, "Order.created_at / retained product lines"),
                self._measure("discounted_delivery_charges", delivery, "Order.created_at"),
                self._measure("discounted_eligible_reservation_charges", reservation, "Order.created_at"),
            ]
            comparisons = [self._comparison(
                "successful_order_revenue", "net_menu_item_sales", order_revenue, menu_revenue,
                "Eligible delivery and reservation charges explain the expected non-menu portion; line discount allocation and rounding can add small differences.",
                remaining=remainder,
            )]
            supporting.append({"label": "explained_non_menu_charges", "amount_afn": money(explained)})
            if remainder:
                warnings.append("A residual remains after known charge components; inspect legacy price fallbacks and rounding before treating it as a defect.")

        elif kind == "supplier_liabilities":
            query = InventoryQueries(
                principal=self.principal, operation="get_suppliers_summary", parameters={}
            )
            current = query.current_suppliers()
            net = money(current["aggregate_net_first_balance"])
            per_supplier = money(current["sum_supplier_balances"])
            invoices = money(current["recognized_invoice_remaining"])
            measures = [
                self._measure("net_supplier_account_liability", net, "All current non-draft charges less all payments"),
                self._measure("sum_floored_supplier_balances", per_supplier, "Current per-supplier floor"),
                self._measure("sum_positive_invoice_remaining", invoices, "Current per-invoice floor"),
            ]
            comparisons = [
                self._comparison("net_supplier_account_liability", "sum_floored_supplier_balances", net, per_supplier,
                    "Supplier-level overpayments/corrections are floored separately in the second measure."),
                self._comparison("net_supplier_account_liability", "sum_positive_invoice_remaining", net, invoices,
                    "Invoice-level floors and payment allocation can differ from net account debt."),
            ]
            supporting.append({"label": "positive_supplier_accounts", "count": query.financial_suppliers(query.suppliers).filter(balance__gt=0).count()})

        elif kind == "contractor_liabilities":
            query = ContractorQueries(
                restaurant_id=self.restaurant_id, branch_id=self.branch_id, parameters={}
            )
            current = query.summary()["current"]
            net = money(current["outstanding_balance"])
            providers = money(current["sum_contractor_balances"])
            invoices = money(current["recognized_invoice_balances"])
            measures = [
                self._measure("net_contractor_account_liability", net, "All current non-draft invoice charges less all payments"),
                self._measure("sum_floored_provider_balances", providers, "Current per-provider floor"),
                self._measure("sum_positive_invoice_remaining", invoices, "Current per-invoice floor"),
            ]
            comparisons = [
                self._comparison("net_contractor_account_liability", "sum_floored_provider_balances", net, providers,
                    "Provider-level overpayments are floored independently."),
                self._comparison("net_contractor_account_liability", "sum_positive_invoice_remaining", net, invoices,
                    "Invoice-level settlement floors can differ from account-level net debt; unbilled contract value is excluded."),
            ]

        elif kind == "payroll":
            cost = HRPayrollQueries(
                principal=self.principal, operation="get_payroll_cost_summary",
                parameters={**params, "date_basis": "finance_recognition"},
            )
            earned = money(cost.payroll_totals(cost.payroll_queryset().filter(status__in=RECOGNIZED))["recognized_expense"])
            approved = HRPayrollQueries(
                principal=self.principal, operation="get_outstanding_salaries_summary", parameters={}
            )
            approved_rows = payroll_values(approved.payrolls.filter(status="approved"))
            approved_net = money(approved.payroll_totals(approved_rows)["recognized_net"])
            outstanding = money(approved.payroll_totals(approved_rows)["approved_outstanding"])
            payments = HRPayrollQueries(
                principal=self.principal, operation="get_payroll_payments_summary", parameters=params
            )
            paid = money(payments.payment_totals(payments.payment_queryset())["amount"])
            advances = HRPayrollQueries(
                principal=self.principal, operation="get_salary_advances_summary", parameters=params
            )
            advance_rows = advances.advance_queryset()
            advance_totals = advances.advance_totals(advance_rows)
            issued = money(advance_totals["amount"])
            applied = money(advance_totals["applied_amount"])
            measures = [
                self._measure("earned_payroll_expense", earned, "Approval date; period-end fallback"),
                self._measure("current_approved_net_salaries", approved_net, "Current approved records"),
                self._measure("salary_payments", paid, "Payment date"),
                self._measure("salary_advances_issued", issued, "Advance issue date"),
                self._measure("salary_advances_currently_applied", applied, "Issue-date cohort with current linkage"),
                self._measure("current_outstanding_approved_salaries", outstanding, "Current balance after settlements"),
            ]
            comparisons = [self._comparison(
                "earned_payroll_expense", "salary_payments", earned, paid,
                "Expense recognition, net salary, payments, advances and current balances use different definitions and dates; equality is not an invariant."
            )]

        elif kind == "purchases_vs_inventory_movements":
            query = InventoryQueries(
                principal=self.principal, operation="get_procurement_summary", parameters=params
            )
            invoices = query.filtered_invoices().exclude(status="draft")
            invoice_value = money(inventory_total(invoices, "total_amount"))
            movements = query.filtered_movements().filter(movement_type="purchase")
            movement_cost = ExpressionWrapper(
                F("change_quantity") * Coalesce(F("unit_cost"), F("ingredient__cost_per_unit")),
                output_field=MONEY,
            )
            movement_value = money(movements.aggregate(value=Sum(movement_cost))["value"])
            unlinked = movements.filter(purchase_invoice_line__isnull=True)
            unlinked_value = money(unlinked.aggregate(value=Sum(movement_cost))["value"])
            finance_value = money(invoice_value + unlinked_value)
            measures = [
                self._measure("finance_purchase_value", finance_value, "Invoice purchase date plus unlinked movement creation date"),
                self._measure("procurement_non_draft_invoice_charges", invoice_value, "PurchaseInvoice.purchase_date"),
                self._measure("inventory_purchase_movement_value", movement_value, "StockMovement.created_at"),
                self._measure("unlinked_purchase_movement_value", unlinked_value, "StockMovement.created_at"),
            ]
            comparisons = [
                self._comparison("finance_purchase_value", "procurement_non_draft_invoice_charges", finance_value, invoice_value,
                    "The Finance measure adds only purchase movements with no invoice line; linked invoice movements are not counted twice.", expected=True, remaining=money(finance_value - invoice_value - unlinked_value)),
                self._comparison("procurement_non_draft_invoice_charges", "inventory_purchase_movement_value", invoice_value, movement_value,
                    "The populations and event dates differ; invoice charges and inventory movements are not expected to match for every period."),
            ]
            supporting.append({"label": "unlinked_purchase_movement_count", "count": unlinked.count()})

        else:
            raise ReportingQueryError("INVALID_PARAMETERS")

        return {
            **self._meta(
                "business_reconciliation", start, end,
                date_basis="Measure-specific dates shown on every compared value; current balances are not historical snapshots.",
                limitations=(
                    "A difference is not labeled a data defect unless an invariant is expected and the remaining difference is computable.",
                    "This report never modifies source records.",
                ),
            ),
            "reconciliation_type": kind,
            "measures": measures,
            "comparisons": comparisons,
            "supporting_breakdowns": supporting,
            "data_quality_warnings": warnings,
        }
