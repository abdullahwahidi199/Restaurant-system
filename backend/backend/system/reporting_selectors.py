"""Phase 2 operational reporting selectors.

The Business Analyst only dispatches to this module.  Aggregates reuse the
authorized domain selectors and their calculation expressions; no AI-generated
query or write path is involved.
"""
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP

from django.contrib.auth import get_user_model
from django.db.models import Count, DecimalField, Exists, ExpressionWrapper, F, Max, Min, OuterRef, Q, Sum, Value
from django.db.models.functions import Abs, Coalesce, ExtractHour, ExtractIsoWeekDay, TruncDay, TruncMonth, TruncWeek
from django.utils import timezone

from contractors.models import ContractorInvoice, ContractorPayment
from expenses.models import Expenses
from inventory.models import MenuItemIngredient, PurchaseInvoice, StockMovement, SupplierPayment
from inventory.selectors import InventoryQueries
from inventory.services import get_effective_cost_per_unit
from menu.models import MenuItem, Platter
from orders.models import Order, OrderItem
from orders.selectors import OrdersQueries, SCALE, SUCCESS, amount, order_annotations, sum_or_zero
from reports.selectors import MenuSalesQueries
from users.models import Payroll, Staff
from users.selectors import HRPayrollQueries, RECOGNIZED, payroll_values

from .selectors import CENT, KABUL, MONEY, ZERO, FinancialReportingQueries, ReportingQueryError, money, percent


QUANTITY = DecimalField(max_digits=32, decimal_places=5)
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def rounded(value, quantum=CENT):
    return Decimal(value or 0).quantize(quantum, rounding=ROUND_HALF_UP)


def paginate(rows, page, page_size):
    total = len(rows)
    start = (page - 1) * page_size
    return {
        "results": rows[start:start + page_size],
        "pagination": {
            "page": page,
            "page_size": page_size,
            "total": total,
            "has_more": start + page_size < total,
        },
    }


def _group_date(start, end, value, group_by):
    if group_by == "day":
        return value
    if group_by == "week":
        return value - timedelta(days=value.weekday())
    return value.replace(day=1)


class OperationalReportingQueries(FinancialReportingQueries):
    """Authorized operational reports for the active branch or explicit branches."""

    def _dates(self, *, required=True):
        if "date" in self.p:
            if "date_from" in self.p or "date_to" in self.p:
                raise ReportingQueryError("INVALID_PARAMETERS")
            try:
                value = date.fromisoformat(self.p["date"])
            except (TypeError, ValueError):
                raise ReportingQueryError("INVALID_PARAMETERS") from None
            return value, value
        return self._range(required=required)

    def _period_parameters(self, start, end):
        return {"date_from": start.isoformat(), "date_to": end.isoformat()}

    def _operational_meta(self, report_type, start=None, end=None, *, basis, limitations=()):
        result = self._meta(report_type, start, end, date_basis=basis, limitations=limitations)
        result["calculation_basis"] = []
        return result

    @staticmethod
    def _order_group(row):
        count = row["order_count"]
        revenue = amount(row["revenue"])
        return {
            "total_order_count": count,
            "successful_order_count": row["successful_order_count"],
            "cancelled_order_count": row["cancelled_order_count"],
            "order_quantity": row["order_quantity"],
            "successful_order_revenue": money(revenue),
            "average_successful_order_value": money(revenue / row["successful_order_count"]) if row["successful_order_count"] else ZERO,
        }

    def peak_hours(self):
        start, end = self._dates()
        params = {**self._period_parameters(start, end)}
        for key in ("order_type", "status"):
            if key in self.p:
                params[key] = self.p[key]
        query = OrdersQueries(
            principal=self.principal,
            operation="get_orders_summary",
            parameters=params,
        )
        orders = query.order_queryset()
        metrics = query.metrics(orders)

        aggregate = {
            "order_count": Count("pk"),
            "successful_order_count": Count("pk", filter=Q(status__in=SUCCESS)),
            "cancelled_order_count": Count("pk", filter=Q(status="cancelled")),
            "order_quantity": sum_or_zero("_units"),
            "revenue": sum_or_zero("_value_units", filter=Q(status__in=SUCCESS)),
        }
        hour_rows = {
            row["hour"]: self._order_group(row)
            for row in orders.annotate(hour=ExtractHour("created_at", tzinfo=KABUL))
            .order_by().values("hour").annotate(**aggregate)
        }
        hours = [{"hour": hour, **hour_rows.get(hour, self._order_group({
            "order_count": 0, "successful_order_count": 0, "cancelled_order_count": 0,
            "order_quantity": 0, "revenue": 0,
        }))} for hour in range(24)]

        weekday_rows = {
            row["weekday"]: self._order_group(row)
            for row in orders.annotate(weekday=ExtractIsoWeekDay("created_at", tzinfo=KABUL))
            .order_by().values("weekday").annotate(**aggregate)
        }
        weekdays = [{"weekday_number": number, "weekday": WEEKDAYS[number - 1],
                     **weekday_rows.get(number, self._order_group({
                         "order_count": 0, "successful_order_count": 0,
                         "cancelled_order_count": 0, "order_quantity": 0, "revenue": 0,
                     }))} for number in range(1, 8)]

        types = []
        for row in orders.order_by().values("order_type").annotate(**aggregate):
            types.append({"order_type": row["order_type"], **self._order_group(row)})

        combinations = []
        if self.p.get("group_by") == "hour_weekday":
            rows = orders.annotate(
                hour=ExtractHour("created_at", tzinfo=KABUL),
                weekday=ExtractIsoWeekDay("created_at", tzinfo=KABUL),
            ).order_by().values("weekday", "hour").annotate(**aggregate)
            combinations = [
                {"weekday_number": row["weekday"], "weekday": WEEKDAYS[row["weekday"] - 1],
                 "hour": row["hour"], **self._order_group(row)}
                for row in rows
            ]

        ranking_limit = self.p.get("limit", 10)
        ranked = sorted(
            ({"dimension": "hour", "label": f"{row['hour']:02d}:00", **row} for row in hours if row["total_order_count"]),
            key=lambda row: (-row["total_order_count"], row["hour"]),
        )[:ranking_limit]
        return {
            **self._operational_meta(
                "order_peak_hours", start, end,
                basis="Order.created_at converted to Asia/Kabul; creation time is not preparation completion or arrival time.",
                limitations=("Cancelled and unfinished orders contribute to demand counts but never successful revenue.",),
            ),
            "filters": {"order_type": self.p.get("order_type"), "status": self.p.get("status")},
            "totals": {
                "total_order_count": metrics["order_count"],
                "successful_order_count": metrics["successful_order_count"],
                "cancelled_order_count": metrics["cancelled_order_count"],
                "order_quantity": metrics["non_cancelled_quantity"],
                "successful_order_revenue": money(metrics["successful_order_revenue"]),
                "average_successful_order_value": money(metrics["average_successful_order_value"]),
            },
            "hours": hours,
            "weekdays": weekdays,
            "order_types": types,
            "hour_weekday_combinations": combinations,
            "busiest": ranked,
        }

    def menu_profitability(self):
        start, end = self._dates()
        params = {**self._period_parameters(start, end)}
        for key in ("product_type", "product_id", "product_name", "category_id", "category_name"):
            if key in self.p:
                params[key] = self.p[key]
        sales = MenuSalesQueries(
            principal=self.principal,
            operation="get_menu_sales_summary",
            parameters=params,
        )
        sales_rows = sales.rows()
        products = {("dish", row.pk): row for row in sales.dishes}
        products.update({("platter", row.pk): row for row in sales.platters})
        rows = []
        for sale in sales_rows:
            if sale["units_sold"] < self.p.get("minimum_sales_quantity", 0):
                continue
            product_ref = sale["product"]
            key = (product_ref["product_type"], product_ref["id"])
            product = products.get(key)
            if product is None:
                continue
            cost = sales.cost(product, product_ref["product_type"])
            complete = cost["cost_complete"]
            if self.p.get("complete_cost_only") and not complete:
                continue
            applied_cost = money(Decimal(sale["units_sold"]) * cost["estimated_unit_cost"]) if complete else None
            contribution = money(sale["net_revenue"] - applied_cost) if applied_cost is not None else None
            margin = percent(contribution, sale["net_revenue"]) if contribution is not None else None
            rows.append({
                "product": {"id": product_ref["id"], "name": product_ref["name"],
                            "product_type": product_ref["product_type"]},
                "category": ({"id": sale["current_category"]["id"],
                              "name": sale["current_category"]["name"]}
                             if sale["current_category"] else None),
                "successful_sold_quantity": sale["units_sold"],
                "historical_net_attributed_revenue": money(sale["net_revenue"]),
                "current_selling_price": money(cost["selling_price"]),
                "current_estimated_unit_cost": money(cost["estimated_unit_cost"]) if complete else None,
                "estimated_cost_applied_to_sold_quantity": applied_cost,
                "estimated_gross_profit_contribution": contribution,
                "estimated_margin_percentage": margin,
                "cost_complete": complete,
                "cost_warnings": cost["warnings"],
            })

        ranking = self.p.get("ranking", "estimated_contribution")
        field = {
            "sales": "historical_net_attributed_revenue",
            "estimated_contribution": "estimated_gross_profit_contribution",
            "estimated_margin": "estimated_margin_percentage",
            "quantity": "successful_sold_quantity",
        }[ranking]
        rankable = [row for row in rows if row[field] is not None]
        ordered = sorted(rankable, key=lambda row: (-Decimal(row[field]), row["product"]["product_type"], row["product"]["id"]))
        unranked = sorted([row for row in rows if row[field] is None], key=lambda row: (row["product"]["product_type"], row["product"]["id"]))
        for index, row in enumerate(ordered, 1):
            row["ranking"] = {"metric": ranking, "position": index, "definitive": row["cost_complete"] or ranking in ("sales", "quantity")}
        for row in unranked:
            row["ranking"] = {"metric": ranking, "position": None, "definitive": False}
        population = ordered + unranked
        complete = [row for row in rows if row["cost_complete"]]
        totals = {
            "qualifying_product_count": len(rows),
            "complete_cost_product_count": len(complete),
            "incomplete_cost_product_count": len(rows) - len(complete),
            "successful_sold_quantity": sum((row["successful_sold_quantity"] for row in rows), 0),
            "historical_net_attributed_revenue": money(sum((row["historical_net_attributed_revenue"] for row in rows), ZERO)),
            "estimated_cogs_for_complete_products": money(sum((row["estimated_cost_applied_to_sold_quantity"] for row in complete), ZERO)),
            "estimated_gross_profit_for_complete_products": money(sum((row["estimated_gross_profit_contribution"] for row in complete), ZERO)),
            "cost_coverage_complete": len(complete) == len(rows),
        }
        return {
            **self._operational_meta(
                "menu_profitability_estimates", start, end,
                basis="Actual Completed/Delivered order lines by order creation date; current recipe/component costs are applied to historical sold quantities.",
                limitations=(
                    "Product margins are estimates, not audited realized profit; labor, overhead and other unallocated expenses are excluded.",
                    "Historical revenue uses saved line prices and allocated discounts; today's selling price is shown separately.",
                ),
            ),
            "ranking_metric": ranking,
            "totals": totals,
            **paginate(population, self.p.get("page", 1), self.p.get("page_size", 20)),
        }

    def purchase_cost_intelligence(self):
        start, end = self._dates()
        params = {**self._period_parameters(start, end)}
        for key in ("ingredient_id", "ingredient_name", "supplier_id", "supplier_name", "status"):
            if key in self.p:
                params[key] = self.p[key]
        query = InventoryQueries(
            principal=self.principal,
            operation="get_procurement_summary",
            parameters=params,
        )
        lines = query.filtered_lines(history=True)
        if "status" not in self.p:
            lines = lines.exclude(invoice__status="draft")
        dimensions = ["ingredient_id", "ingredient__name", "ingredient__unit"]
        group_by = self.p.get("group_by", "ingredient")
        if group_by == "supplier":
            dimensions += ["invoice__supplier_id", "invoice__supplier__name"]
        elif group_by in ("day", "month"):
            trunc = TruncDay("invoice__purchase_date") if group_by == "day" else TruncMonth("invoice__purchase_date")
            lines = lines.annotate(period=trunc)
            dimensions.append("period")
        groups = lines.order_by().values(*dimensions).annotate(
            line_count=Count("pk"),
            purchased_quantity=Sum("quantity", default=Decimal("0"), output_field=QUANTITY),
            invoice_line_charges=Sum("total_price", default=ZERO, output_field=MONEY),
            minimum_unit_price=Coalesce(Min("unit_price"), Value(ZERO), output_field=QUANTITY),
            maximum_unit_price=Coalesce(Max("unit_price"), Value(ZERO), output_field=QUANTITY),
        )
        rows = []
        for row in groups:
            quantity = Decimal(row["purchased_quantity"] or 0)
            charges = Decimal(row["invoice_line_charges"] or 0)
            rows.append({
                "ingredient": {"id": row["ingredient_id"], "name": row["ingredient__name"], "unit": row["ingredient__unit"]},
                "supplier": ({"id": row["invoice__supplier_id"], "name": row["invoice__supplier__name"]}
                             if "invoice__supplier_id" in row and row["invoice__supplier_id"] else None),
                "period": row.get("period"),
                "line_count": row["line_count"],
                "purchased_quantity": quantity,
                "invoice_line_charges": money(charges),
                "weighted_average_unit_price": rounded(charges / quantity, Decimal("0.0001")) if quantity else None,
                "minimum_unit_price": rounded(row["minimum_unit_price"], Decimal("0.0001")),
                "maximum_unit_price": rounded(row["maximum_unit_price"], Decimal("0.0001")),
            })
        ranking = self.p.get("ranking", "charges")
        sort_field = {"charges": "invoice_line_charges", "quantity": "purchased_quantity", "unit_price": "weighted_average_unit_price"}[ranking]
        rows.sort(key=lambda row: (row[sort_field] is None, -Decimal(row[sort_field] or 0), row["ingredient"]["id"], row["supplier"]["id"] if row["supplier"] else -1))
        total_quantity_by_unit = list(lines.order_by().values("ingredient__unit").annotate(quantity=Sum("quantity")))
        return {
            **self._operational_meta(
                "purchase_cost_intelligence", start, end,
                basis="PurchaseInvoice.purchase_date and saved invoice-line quantity, unit_price and total_price.",
                limitations=("Quantities remain separated by stored ingredient unit; unlike units are never normalized or compared.",
                             "Supplierless purchases remain included. A lower recorded price does not prove better specifications or terms."),
            ),
            "group_by": group_by,
            "totals": {
                "line_count": lines.count(),
                "invoice_line_charges": money(lines.aggregate(value=Sum("total_price"))["value"]),
                "purchased_quantities_by_unit": [{"unit": row["ingredient__unit"], "quantity": row["quantity"]} for row in total_quantity_by_unit],
            },
            **paginate(rows, self.p.get("page", 1), self.p.get("page_size", 20)),
        }

    def inventory_cost_analysis(self):
        start, end = self._dates()
        params = {**self._period_parameters(start, end)}
        for key in ("ingredient_id", "ingredient_name", "unit"):
            if key in self.p:
                params[key] = self.p[key]
        query = InventoryQueries(
            principal=self.principal,
            operation="get_inventory_summary",
            parameters=params,
        )
        positions = query.positions()
        movements = query.filtered_movements()
        purchases = query.filtered_lines(history=True).exclude(invoice__status="draft")
        position_rows = {row["id"]: row for row in positions.values(
            "id", "name", "unit", "available", "threshold", "cost", "stock_status", "stock_value"
        )}
        movement_rows = {
            row["ingredient_id"]: row
            for row in movements.order_by().values("ingredient_id").annotate(
                consumption=Coalesce(-Sum("change_quantity", filter=Q(movement_type__in=("order", "production", "production_adjustment"))), Value(Decimal("0")), output_field=QUANTITY),
                waste=Coalesce(-Sum("change_quantity", filter=Q(movement_type="waste")), Value(Decimal("0")), output_field=QUANTITY),
                adjustments=Coalesce(Sum("change_quantity", filter=Q(movement_type__in=("adjustment", "production_adjustment"))), Value(Decimal("0")), output_field=QUANTITY),
                transfer_in=Coalesce(Sum("change_quantity", filter=Q(movement_type="transfer_in")), Value(Decimal("0")), output_field=QUANTITY),
                transfer_out=Coalesce(Sum("change_quantity", filter=Q(movement_type="transfer_out")), Value(Decimal("0")), output_field=QUANTITY),
                recorded_waste_cost=Sum(ExpressionWrapper(Abs(F("change_quantity")) * F("unit_cost"), output_field=MONEY), filter=Q(movement_type="waste", unit_cost__isnull=False)),
                waste_without_recorded_cost=Count("pk", filter=Q(movement_type="waste", unit_cost__isnull=True)),
            )
        }
        purchase_rows = {
            row["ingredient_id"]: row
            for row in purchases.order_by().values("ingredient_id").annotate(
                quantity=Sum("quantity", default=Decimal("0"), output_field=QUANTITY),
                charges=Sum("total_price", default=ZERO, output_field=MONEY),
            )
        }
        rows = []
        for identity, position in position_rows.items():
            activity = movement_rows.get(identity, {})
            purchase = purchase_rows.get(identity, {})
            waste_quantity = Decimal(activity.get("waste") or 0)
            current_cost = position["cost"]
            current_estimate = money(waste_quantity * Decimal(current_cost or 0)) if current_cost is not None else None
            rows.append({
                "ingredient": {"id": identity, "name": position["name"], "unit": position["unit"]},
                "current_quantity": position["available"],
                "current_unit_cost": position["cost"],
                "current_stock_value": money(position["stock_value"]) if position["stock_value"] is not None else None,
                "stock_status": position["stock_status"],
                "historical_purchased_quantity": purchase.get("quantity", Decimal("0")),
                "historical_purchase_charges": money(purchase.get("charges", ZERO)),
                "recorded_consumption_quantity": activity.get("consumption", Decimal("0")),
                "recorded_waste_quantity": waste_quantity,
                "signed_adjustment_quantity": activity.get("adjustments", Decimal("0")),
                "transfer_in_quantity": activity.get("transfer_in", Decimal("0")),
                "transfer_out_quantity": activity.get("transfer_out", Decimal("0")),
                "recorded_historical_waste_cost": money(activity["recorded_waste_cost"]) if activity.get("recorded_waste_cost") is not None else None,
                "current_cost_waste_estimate": current_estimate,
                "waste_movements_without_recorded_cost": activity.get("waste_without_recorded_cost", 0),
            })
        ranking = self.p.get("ranking", "current_value")
        field = {"current_value": "current_stock_value", "waste_quantity": "recorded_waste_quantity", "purchase_charges": "historical_purchase_charges"}[ranking]
        rows.sort(key=lambda row: (row[field] is None, -Decimal(row[field] or 0), row["ingredient"]["id"]))
        current = query.inventory_summary()["current"]
        return {
            **self._operational_meta(
                "inventory_cost_analysis", start, end,
                basis="Current stock is a present-state position; purchases use invoice dates and movements use StockMovement.created_at.",
                limitations=("No historical stock snapshot is reconstructed from current balances.",
                             "Purchase invoices and their stock movements are related and are never added as independent costs.",
                             "Current-cost waste estimates are labeled separately from preserved movement unit costs."),
            ),
            "current": {
                "ingredient_count": current["ingredient_count"],
                "low_stock_count": current["low_stock"],
                "out_of_stock_count": current["out_of_stock"],
                "unknown_stock_count": current["unknown_stock"],
                "stock_valuation": money(current["valuation"]),
                "valuation_complete": current["valuation_complete"],
            },
            **paginate(rows, self.p.get("page", 1), self.p.get("page_size", 20)),
        }

    def staff_performance(self):
        start, end = self._dates()
        params = {**self._period_parameters(start, end)}
        if "employee_role" in self.p:
            params["employee_role"] = self.p["employee_role"]
        order_query = OrdersQueries(
            principal=self.principal,
            operation="get_order_staff_activity_summary",
            parameters=params,
        )
        orders = order_query.order_queryset()
        staff = order_query.staff
        if "employee_role" in self.p:
            staff = staff.filter(role=self.p["employee_role"])
        staff_ids = staff.values("pk")
        associations = []
        role_fields = (("created", "created_by_id"), ("received", "received_by_id"), ("delivery", "delivery_boy_id"))
        for association, field in role_fields:
            source = orders.filter(**{field + "__in": staff_ids})
            if association == "delivery":
                completed_filter = Q(status="delivered")
            else:
                completed_filter = Q(status__in=SUCCESS)
            grouped = source.order_by().values(field, field.removesuffix("_id") + "__name", field.removesuffix("_id") + "__role").annotate(
                order_count=Count("pk"),
                successful_order_count=Count("pk", filter=completed_filter),
                cancelled_order_count=Count("pk", filter=Q(status="cancelled")),
                associated_successful_revenue=sum_or_zero("_value_units", filter=Q(status__in=SUCCESS)),
            )
            for row in grouped:
                associations.append({
                    "association": association,
                    "employee": {"id": row[field], "name": row[field.removesuffix("_id") + "__name"],
                                 "role": row[field.removesuffix("_id") + "__role"]},
                    "order_count": row["order_count"],
                    "successful_order_count": row["successful_order_count"],
                    "cancelled_order_count": row["cancelled_order_count"],
                    "associated_successful_revenue": money(amount(row["associated_successful_revenue"])),
                })

        attendance_query = HRPayrollQueries(
            principal=self.principal,
            operation="get_attendance_summary",
            parameters=params,
        )
        attendance = attendance_query.attendance_queryset()
        if "employee_role" in self.p:
            attendance = attendance.filter(staff__role=self.p["employee_role"])
        attendance_rows = list(attendance.order_by().values("staff_id", "staff__name", "staff__role").annotate(
            record_count=Count("pk"),
            present=Count("pk", filter=Q(status="Present")),
            absent=Count("pk", filter=Q(status="Absent")),
            leave=Count("pk", filter=Q(status="Leave")),
        ))
        allowed_rankings = {
            "order_count", "successful_order_count", "cancelled_order_count",
            "associated_successful_revenue",
        }
        ranking = self.p.get("ranking", "order_count")
        if ranking not in allowed_rankings:
            ranking = "order_count"
        associations.sort(key=lambda row: (-Decimal(row[ranking]), row["association"], row["employee"]["id"]))
        limit = self.p.get("limit", 20)
        return {
            **self._operational_meta(
                "staff_performance", start, end,
                basis="Order role associations use Order.created_at; attendance uses saved Attendance.date.",
                limitations=("Created, received and delivery associations are separate and do not prove preparation, collections, commissions, wages or worked hours.",
                             "Associated order revenue is not verified cashier collection."),
            ),
            "ranking_metric": ranking,
            "associations": associations[:limit],
            "association_population_count": len(associations),
            "attendance": [{
                "employee": {"id": row["staff_id"], "name": row["staff__name"], "role": row["staff__role"]},
                "record_count": row["record_count"], "present": row["present"],
                "absent": row["absent"], "leave": row["leave"],
            } for row in attendance_rows],
        }

    def staff_compensation(self):
        start, end = self._dates()
        params = {**self._period_parameters(start, end)}
        if "employee_role" in self.p:
            params["employee_role"] = self.p["employee_role"]
        payroll_query = HRPayrollQueries(
            principal=self.principal, operation="get_payroll_cost_summary",
            parameters={**params, "date_basis": "finance_recognition"},
        )
        payrolls = payroll_query.payroll_queryset().filter(status__in=RECOGNIZED)
        payments_query = HRPayrollQueries(
            principal=self.principal, operation="get_payroll_payments_summary", parameters=params,
        )
        payments = payments_query.payment_queryset()
        advances_query = HRPayrollQueries(
            principal=self.principal, operation="get_salary_advances_summary", parameters=params,
        )
        advances = advances_query.advance_queryset()
        outstanding_query = HRPayrollQueries(
            principal=self.principal, operation="get_outstanding_salaries_summary",
            parameters={"employee_role": self.p["employee_role"]} if "employee_role" in self.p else {},
        )
        outstanding = outstanding_query.payroll_queryset().filter(status="approved", current_remaining__gt=0)

        groups = defaultdict(lambda: {
            "earned_payroll_expense": ZERO, "approved_net_salary": ZERO,
            "recorded_salary_payments": ZERO, "current_outstanding_approved_salary": ZERO,
            "issued_advances": ZERO, "applied_advances": ZERO,
        })
        identities = {}
        for row in payroll_values(payrolls).values("staff_id", "staff__name", "staff__role").annotate(
            earned=Sum("earned_cost"), net=Sum("net_salary")
        ):
            identities[row["staff_id"]] = {"id": row["staff_id"], "name": row["staff__name"], "role": row["staff__role"]}
            groups[row["staff_id"]]["earned_payroll_expense"] += Decimal(row["earned"] or 0)
            groups[row["staff_id"]]["approved_net_salary"] += Decimal(row["net"] or 0)
        for row in payments.values("staff_id", "staff__name", "staff__role").annotate(value=Sum("amount")):
            identities[row["staff_id"]] = {"id": row["staff_id"], "name": row["staff__name"], "role": row["staff__role"]}
            groups[row["staff_id"]]["recorded_salary_payments"] += Decimal(row["value"] or 0)
        for row in advances.values("staff_id", "staff__name", "staff__role").annotate(
            issued=Sum("amount"), applied=Sum("amount", filter=Q(applied_to__isnull=False))
        ):
            identities[row["staff_id"]] = {"id": row["staff_id"], "name": row["staff__name"], "role": row["staff__role"]}
            groups[row["staff_id"]]["issued_advances"] += Decimal(row["issued"] or 0)
            groups[row["staff_id"]]["applied_advances"] += Decimal(row["applied"] or 0)
        for row in outstanding.values("staff_id", "staff__name", "staff__role").annotate(value=Sum("current_remaining")):
            identities[row["staff_id"]] = {"id": row["staff_id"], "name": row["staff__name"], "role": row["staff__role"]}
            groups[row["staff_id"]]["current_outstanding_approved_salary"] += Decimal(row["value"] or 0)
        rows = []
        for identity, values in groups.items():
            rows.append({"employee": identities[identity], **{key: money(value) for key, value in values.items()}})
        ranking = self.p.get("ranking", "earned_payroll_expense")
        rows.sort(key=lambda row: (-row[ranking], row["employee"]["id"]))
        totals = {key: money(sum((row[key] for row in rows), ZERO)) for key in (
            "earned_payroll_expense", "approved_net_salary", "recorded_salary_payments",
            "current_outstanding_approved_salary", "issued_advances", "applied_advances",
        )}
        result = {
            **self._operational_meta(
                "staff_compensation", start, end,
                basis="Earned expense uses payroll finance-recognition date; payments and advances use their own dates; outstanding salary is current state.",
                limitations=("Expense, net salary, payments, advances and current liability are separate measures and are never added or subtracted twice.",
                             "Any operational activity comparison is descriptive, not a causal productivity or wage measure."),
            ),
            "totals": totals,
            "payroll_status_distribution": list(payrolls.order_by().values("status").annotate(count=Count("pk"))),
            **paginate(rows, self.p.get("page", 1), self.p.get("page_size", 20)),
            "operational_activity": None,
        }
        if self.p.get("include_operational_activity"):
            result["operational_activity"] = self.staff_performance()
        return result

    def _authorized_branches(self):
        try:
            user = get_user_model().objects.select_related("staff_profile").get(pk=self.principal.user_id)
            staff = user.staff_profile
        except (get_user_model().DoesNotExist, Staff.DoesNotExist):
            raise ReportingQueryError("PERMISSION_DENIED") from None
        requested = self.p.get("branch_ids")
        if requested is None:
            requested = list(staff.get_available_branches().filter(
                restaurant_id=self.restaurant_id, is_active=True
            ).values_list("pk", flat=True)) if self.p.get("all_branches") else [self.branch_id]
        if not requested or len(set(requested)) != len(requested):
            raise ReportingQueryError("INVALID_PARAMETERS")
        available = staff.get_available_branches().filter(
            restaurant_id=self.restaurant_id, is_active=True, pk__in=requested
        )
        if available.count() != len(requested):
            raise ReportingQueryError("PERMISSION_DENIED")
        return list(available.order_by("pk"))

    def _branch_orders(self, branch_id, start, end):
        dishes = MenuItem.objects.filter(restaurant_id=self.restaurant_id).filter(Q(branch_id=branch_id) | Q(branch__isnull=True))
        platters = Platter.objects.filter(restaurant_id=self.restaurant_id).filter(Q(branch_id=branch_id) | Q(branch__isnull=True))
        orders = Order.objects.filter(
            restaurant_id=self.restaurant_id, branch_id=branch_id,
            created_at__gte=datetime.combine(start, time.min, tzinfo=KABUL),
            created_at__lt=datetime.combine(end + timedelta(days=1), time.min, tzinfo=KABUL),
        )
        invalid_line = OrderItem.objects.filter(order_id=OuterRef("pk")).exclude(
            Q(menu_item_id__in=dishes.values("pk"), platter__isnull=True)
            | Q(platter_id__in=platters.values("pk"), menu_item__isnull=True)
        )
        orders = orders.exclude(Exists(invalid_line))
        return order_annotations(orders)

    def _branch_cogs(self, branch, successful_orders):
        lines = OrderItem.objects.filter(order_id__in=successful_orders.values("pk")).exclude(status="cancelled")
        dish_quantities = dict(lines.filter(menu_item__isnull=False, platter__isnull=True).order_by().values_list(
            "menu_item_id"
        ).annotate(quantity=Sum("quantity")))
        platter_quantities = dict(lines.filter(platter__isnull=False, menu_item__isnull=True).order_by().values_list(
            "platter_id"
        ).annotate(quantity=Sum("quantity")))
        platter_parts = defaultdict(list)
        component_ids = set()
        for platter in Platter.objects.filter(pk__in=platter_quantities).prefetch_related("items__menu_item"):
            for component in platter.items.all():
                if (component.menu_item.restaurant_id == self.restaurant_id
                        and component.menu_item.branch_id in (None, branch.pk)):
                    platter_parts[platter.pk].append(component)
                    component_ids.add(component.menu_item_id)
        dish_ids = set(dish_quantities) | component_ids
        recipes = defaultdict(list)
        for recipe in MenuItemIngredient.objects.filter(menu_item_id__in=dish_ids).select_related("ingredient"):
            if recipe.ingredient.restaurant_id == self.restaurant_id and recipe.ingredient.branch_id in (None, branch.pk):
                recipes[recipe.menu_item_id].append(recipe)
        dish_costs, incomplete = {}, set()
        for dish_id in dish_ids:
            selected = recipes.get(dish_id, [])
            if not selected:
                incomplete.add(("dish", dish_id))
            value = ZERO
            for recipe in selected:
                unit_cost = Decimal(get_effective_cost_per_unit(recipe.ingredient, branch) or 0)
                if unit_cost <= 0:
                    incomplete.add(("dish", dish_id))
                value += Decimal(recipe.quantity_required) * unit_cost
            dish_costs[dish_id] = value
        total = sum((Decimal(quantity) * dish_costs.get(identity, ZERO)
                     for identity, quantity in dish_quantities.items()), ZERO)
        for platter_id, quantity in platter_quantities.items():
            components = platter_parts.get(platter_id, [])
            if not components:
                incomplete.add(("platter", platter_id))
            unit_cost = ZERO
            for component in components:
                unit_cost += Decimal(component.quantity) * dish_costs.get(component.menu_item_id, ZERO)
                if ("dish", component.menu_item_id) in incomplete:
                    incomplete.add(("platter", platter_id))
            total += Decimal(quantity) * unit_cost
        return money(total), not incomplete, len(incomplete)

    def branch_comparison(self):
        start, end = self._dates()
        branches = self._authorized_branches()
        metrics = self.p["metrics"]
        if self.p.get("ranking_metric") and self.p["ranking_metric"] not in metrics:
            raise ReportingQueryError("INVALID_PARAMETERS")
        rows = []
        combined_order_revenue = ZERO
        combined_order_count = 0
        for branch in branches:
            orders = self._branch_orders(branch.pk, start, end)
            successful = orders.filter(status__in=SUCCESS)
            order_values = successful.aggregate(count=Count("pk"), revenue=sum_or_zero("_value_units"))
            revenue = money(amount(order_values["revenue"]))
            combined_order_revenue += revenue
            combined_order_count += order_values["count"]
            needs_cost = bool(set(metrics) & {"estimated_cogs", "estimated_gross_profit", "estimated_net_profit"})
            cogs, cogs_complete, incomplete_cost_products = (
                self._branch_cogs(branch, successful) if needs_cost else (ZERO, True, 0)
            )
            ordinary = ZERO
            if set(metrics) & {"ordinary_expense", "estimated_net_profit"}:
                ordinary = money(Expenses.objects.filter(
                    restaurant_id=self.restaurant_id, branch_id=branch.pk, date__range=(start, end)
                ).aggregate(value=Sum("amount_afn"))["value"])
            contractor_expense = ZERO
            if set(metrics) & {"contractor_expense", "estimated_net_profit"}:
                contractor_expense = money(ContractorInvoice.objects.filter(
                    restaurant_id=self.restaurant_id, branch_id=branch.pk,
                    invoice_date__range=(start, end),
                ).exclude(status="draft").aggregate(value=Sum("total_amount"))["value"])
            payroll_expense = ZERO
            if set(metrics) & {"payroll_expense", "estimated_net_profit"}:
                payrolls = payroll_values(Payroll.objects.filter(
                    restaurant_id=self.restaurant_id, branch_id=branch.pk, status__in=RECOGNIZED,
                ).filter(Q(approved_at__date__range=(start, end)) |
                         Q(approved_at__isnull=True, period_end__range=(start, end))))
                payroll_expense = money(payrolls.aggregate(value=Sum("earned_cost"))["value"])
            waste_cost = ZERO
            if set(metrics) & {"recorded_waste_cost", "estimated_net_profit"}:
                waste = StockMovement.objects.filter(
                    restaurant_id=self.restaurant_id, branch_id=branch.pk, movement_type="waste",
                    created_at__gte=datetime.combine(start, time.min, tzinfo=KABUL),
                    created_at__lt=datetime.combine(end + timedelta(days=1), time.min, tzinfo=KABUL),
                )
                waste_expression = ExpressionWrapper(
                    Abs(F("change_quantity")) * Coalesce(F("unit_cost"), F("ingredient__cost_per_unit")),
                    output_field=MONEY,
                )
                waste_cost = money(waste.aggregate(value=Sum(waste_expression))["value"])
            values = {}
            if "successful_order_revenue" in metrics:
                values["successful_order_revenue"] = revenue
            if "successful_order_count" in metrics:
                values["successful_order_count"] = order_values["count"]
            if "average_successful_order_value" in metrics:
                values["average_successful_order_value"] = money(revenue / order_values["count"]) if order_values["count"] else ZERO
            if "ordinary_expense" in metrics:
                values["ordinary_expense"] = ordinary
            if "contractor_expense" in metrics:
                values["contractor_expense"] = contractor_expense
            if "payroll_expense" in metrics:
                values["payroll_expense"] = payroll_expense
            if "estimated_cogs" in metrics:
                values["estimated_cogs"] = cogs if cogs_complete else None
            if "estimated_gross_profit" in metrics:
                values["estimated_gross_profit"] = money(revenue - cogs) if cogs_complete else None
            if "estimated_net_profit" in metrics:
                values["estimated_net_profit"] = money(
                    revenue - cogs - ordinary - contractor_expense - payroll_expense - waste_cost
                ) if cogs_complete else None
            if "current_stock_value" in metrics:
                inventory = InventoryQueries(
                    principal=self.principal, operation="get_inventory_summary", parameters={}
                )
                position = inventory.positions(branch.pk)
                values["current_stock_value"] = money(position.aggregate(value=Sum("stock_value"))["value"])
            if "recorded_waste_cost" in metrics:
                values["recorded_waste_cost"] = waste_cost
            if "current_supplier_liabilities" in metrics:
                charges = PurchaseInvoice.objects.filter(
                    restaurant_id=self.restaurant_id, branch_id=branch.pk, supplier__isnull=False,
                    supplier__restaurant_id=self.restaurant_id, supplier__branch_id=branch.pk,
                ).exclude(status="draft").aggregate(value=Sum("total_amount"))["value"] or ZERO
                paid = SupplierPayment.objects.filter(
                    restaurant_id=self.restaurant_id, branch_id=branch.pk,
                    supplier__restaurant_id=self.restaurant_id, supplier__branch_id=branch.pk,
                ).aggregate(value=Sum("amount"))["value"] or ZERO
                values["current_supplier_liabilities"] = money(max(Decimal(charges) - Decimal(paid), ZERO))
            if "current_contractor_liabilities" in metrics:
                charges = ContractorInvoice.objects.filter(
                    restaurant_id=self.restaurant_id, branch_id=branch.pk,
                    contractor__restaurant_id=self.restaurant_id, contractor__branch_id=branch.pk,
                ).exclude(status="draft").aggregate(value=Sum("total_amount"))["value"] or ZERO
                paid = ContractorPayment.objects.filter(
                    restaurant_id=self.restaurant_id, branch_id=branch.pk,
                    contractor__restaurant_id=self.restaurant_id, contractor__branch_id=branch.pk,
                ).aggregate(value=Sum("amount"))["value"] or ZERO
                values["current_contractor_liabilities"] = money(max(Decimal(charges) - Decimal(paid), ZERO))
            if "current_outstanding_salaries" in metrics:
                current_payroll = payroll_values(Payroll.objects.filter(
                    restaurant_id=self.restaurant_id, branch_id=branch.pk, status="approved"
                ))
                values["current_outstanding_salaries"] = money(
                    current_payroll.aggregate(value=Sum("current_remaining"))["value"]
                )
            rows.append({"branch": {"id": branch.pk, "name": branch.name}, "metrics": values,
                         "coverage": {"estimated_cost_metrics_complete": cogs_complete,
                                      "incomplete_cost_product_count": incomplete_cost_products}})
        ranking_metric = self.p.get("ranking_metric", metrics[0])
        rows.sort(key=lambda row: (row["metrics"].get(ranking_metric) is None,
                                  -Decimal(row["metrics"].get(ranking_metric) or 0), row["branch"]["id"]))
        combined = {}
        for metric_id in metrics:
            available = [row["metrics"].get(metric_id) for row in rows]
            if any(value is None for value in available):
                combined[metric_id] = None
            elif metric_id == "successful_order_count":
                combined[metric_id] = sum((int(value) for value in available), 0)
            elif metric_id == "average_successful_order_value":
                combined[metric_id] = money(combined_order_revenue / combined_order_count) if combined_order_count else ZERO
            else:
                combined[metric_id] = money(sum((Decimal(value) for value in available), ZERO))
        return {
            **self._operational_meta(
                "branch_comparison", start, end,
                basis="Each activity metric keeps its own source date; current stock is a present-state metric.",
                limitations=("Only explicitly authorized branches are returned; current-state values remain distinct from period activity.",),
            ),
            "selected_metrics": metrics,
            "ranking_metric": ranking_metric,
            "branches": rows,
            "combined_totals": combined,
        }

    def data_quality(self):
        start, end = self._dates(required=False)
        params = self._period_parameters(start, end) if start else {}
        menu = MenuSalesQueries(
            principal=self.principal, operation="get_menu_sales_summary", parameters=params
        )
        products = list(menu.dishes) + list(menu.platters)
        cost_rows = []
        for product in products:
            kind = "dish" if isinstance(product, MenuItem) else "platter"
            cost_rows.append((product, kind, menu.cost(product, kind)))
        inventory = InventoryQueries(
            principal=self.principal, operation="get_inventory_summary", parameters=params
        )
        unknown = inventory.positions().filter(available__isnull=True)
        zero_cost = inventory.positions().filter(Q(cost__isnull=True) | Q(cost__lte=0))
        drafts = inventory.filtered_invoices().filter(status="draft")
        supplierless = inventory.filtered_invoices().exclude(status="draft").filter(supplier__isnull=True)
        waste_without_cost = inventory.filtered_movements().filter(
            movement_type="waste", unit_cost__isnull=True
        )
        order_query = OrdersQueries(
            principal=self.principal, operation="get_order_sales_summary", parameters=params
        )
        successful_orders = order_query.order_queryset().filter(status__in=SUCCESS)
        missing_collection_evidence = successful_orders.filter(paid_at__isnull=True)
        missing_receiver = successful_orders.filter(received_by__isnull=True)
        findings = []
        incomplete = [(product, kind, cost) for product, kind, cost in cost_rows if not cost["cost_complete"]]
        if incomplete:
            findings.append({
                "finding_id": "menu_cost_incomplete", "domain": "menu", "severity": "estimate_incomplete",
                "affected_record_count": len(incomplete),
                "explanation": "Products without a complete current recipe/component cost are excluded from definitive profitability rankings.",
                "affected_metrics": ["estimated_cogs", "menu_estimated_gross_profit", "estimated_net_profit"],
                "prevents_calculation": False,
                "examples": [{"id": product.pk, "name": product.name, "product_type": kind} for product, kind, _ in incomplete[:self.p.get("example_limit", 10)]],
            })
        if zero_cost.exists():
            findings.append({
                "finding_id": "ingredient_cost_missing_or_nonpositive", "domain": "inventory", "severity": "estimate_incomplete",
                "affected_record_count": zero_cost.count(),
                "explanation": "Authorized ingredients with missing or nonpositive current costs make dependent recipe estimates incomplete.",
                "affected_metrics": ["estimated_cogs", "current_stock_value"], "prevents_calculation": False,
                "examples": [{"id": row.pk, "name": row.name} for row in zero_cost[:self.p.get("example_limit", 10)]],
            })
        if unknown.exists():
            findings.append({
                "finding_id": "unknown_branch_stock_position", "domain": "inventory", "severity": "calculation_unavailable",
                "affected_record_count": unknown.count(),
                "explanation": "Shared ingredients without a branch stock row are unknown, never treated as zero stock.",
                "affected_metrics": ["current_stock_value", "stock_quantity"], "prevents_calculation": True,
                "examples": [{"id": row.pk, "name": row.name} for row in unknown[:self.p.get("example_limit", 10)]],
            })
        if drafts.exists():
            findings.append({
                "finding_id": "draft_purchases_excluded", "domain": "procurement", "severity": "expected_exclusion",
                "affected_record_count": drafts.count(),
                "explanation": "Draft purchase invoices are legitimate unfinished records and are excluded from recognized purchase metrics.",
                "affected_metrics": ["purchase_charges", "purchased_quantity", "supplier_liability"],
                "prevents_calculation": False, "examples": [],
            })
        if missing_collection_evidence.exists():
            findings.append({
                "finding_id": "successful_orders_without_payment_timestamp", "domain": "orders",
                "severity": "known_limitation", "affected_record_count": missing_collection_evidence.count(),
                "explanation": "Successful order value is recognized revenue but a missing paid_at timestamp means it is not verified cash collection evidence.",
                "affected_metrics": ["cash_inflow", "successful_order_revenue"],
                "prevents_calculation": False, "examples": [],
            })
        if missing_receiver.exists():
            findings.append({
                "finding_id": "successful_orders_without_receiver_association", "domain": "staff",
                "severity": "association_missing", "affected_record_count": missing_receiver.count(),
                "explanation": "Successful orders without a received_by association cannot be attributed to a receiving/cashier role.",
                "affected_metrics": ["staff_received_order_count"],
                "prevents_calculation": True, "examples": [],
            })
        if waste_without_cost.exists():
            findings.append({
                "finding_id": "waste_without_historical_unit_cost", "domain": "inventory",
                "severity": "estimate_incomplete", "affected_record_count": waste_without_cost.count(),
                "explanation": "Waste quantity is recorded, but historical waste value is unavailable where movement unit_cost is missing.",
                "affected_metrics": ["recorded_waste_cost"], "prevents_calculation": False,
                "examples": [],
            })
        if supplierless.exists():
            findings.append({
                "finding_id": "recognized_supplierless_purchase", "domain": "procurement",
                "severity": "known_limitation", "affected_record_count": supplierless.count(),
                "explanation": "Recognized supplierless invoices remain in purchase activity but cannot support supplier comparison or supplier-account liability attribution.",
                "affected_metrics": ["supplier_comparison", "current_supplier_liabilities"],
                "prevents_calculation": False, "examples": [],
            })
        findings.append({
            "finding_id": "historical_cost_snapshots_unavailable", "domain": "finance", "severity": "known_limitation",
            "affected_record_count": 0,
            "explanation": "The current schema does not preserve complete recipe-cost snapshots for every historical sale; product and profit COGS are current-cost estimates.",
            "affected_metrics": ["estimated_cogs", "estimated_gross_profit", "estimated_net_profit"],
            "prevents_calculation": False, "examples": [],
        })
        return {
            **self._operational_meta(
                "reporting_data_quality", start, end,
                basis="Current authorized configuration plus optional period records.",
                limitations=("Findings are established reporting limitations, not automatic claims of database corruption; no records are modified.",),
            ),
            "finding_count": len(findings),
            "findings": findings,
        }
