"""Read-only menu sales selectors using the existing Menu Items report maths.

Unlike the UI adapter, omitted dates are unbounded and values stay Decimal until
the Business Analyst's JSON-safe serialization. No sales/business rules change.
"""
from decimal import Decimal, ROUND_HALF_UP

from django.db.models import Count, F, Q, Sum
from django.db.models.functions import TruncDay, TruncMonth, TruncWeek
from menu.selectors import KABUL, MenuQueries, MenuQueryError, dated, paginate_rows, reference
from orders.models import OrderItem
from .services.menu_items import MenuItemSalesReportService as Sales, SUCCESSFUL_ORDER_STATUSES

ZERO = Decimal("0.00")
CENT = Decimal("0.01")


def rounded(value):
    return Decimal(value or 0).quantize(CENT, rounding=ROUND_HALF_UP)


class MenuSalesQueries(MenuQueries):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._rows = None
        self._base = None
        if "category_ids" in self.p and not set(self.p["category_ids"]).issubset(self._category_ids):
            raise MenuQueryError("RECORD_NOT_AVAILABLE")
        self.requested_category_ids = None
        if self.operation == "get_menu_category_sales_summary":
            if "category_ids" in self.p:
                self.requested_category_ids = set(self.p["category_ids"])
            if "category_id" in self.p or "category_name" in self.p:
                category = self.choose(self.categories, "category")
                self.requested_category_ids = {category.pk} if self.requested_category_ids is None else self.requested_category_ids & {category.pk}

    def sales_meta(self):
        result = self.meta("Completed/Delivered orders by order creation time, inclusive Kabul dates; retained non-cancelled selling-product lines. Snapshot prices with the report's legacy current-price fallback; percentage discounts allocated to product gross. Categories/names are current, not historical snapshots. Delivery/reservation charges and platter component sales are excluded.")
        result["limitations"] = ["Deleted products cascade-delete their order lines; missing historical products/lines cannot be reconstructed.",
            "Per-product monetary rounding and discount capping match the existing Menu Items report; trend rounding differences are disclosed.",
            "Revenue shares describe the authorized filtered population, not profit contribution."]
        return result

    def base(self):
        if self._base is not None:
            return self._base
        p = dict(self.p)
        if self.operation == "get_menu_product_sales_summary":
            kind = p["product_type"]
            product = self.choose(self.dishes if kind == "dish" else self.platters, "product")
            p["product_id"] = product.pk
        dishes = self.product_queryset("dish", p)
        platters = self.product_queryset("platter", p)
        if self.p.get("category_ids"):
            dishes = dishes.filter(category_id__in=self.p["category_ids"])
            platters = platters.filter(category_id__in=self.p["category_ids"])
        if p.get("product_type") == "dish":
            platters = platters.none()
        elif p.get("product_type") == "platter":
            dishes = dishes.none()
        # Each line must represent exactly one independently sold product.
        self.dish_ids = list(dishes.values_list("pk", flat=True))
        self.platter_ids = list(platters.values_list("pk", flat=True))
        all_lines = dated(OrderItem.objects.filter(order__restaurant_id=self.restaurant_id,
            order__branch_id=self.branch_id, order__status__in=SUCCESSFUL_ORDER_STATUSES), "order__created_at", p)
        self.invalid_target_line_count = all_lines.filter(
            Q(menu_item__isnull=True, platter__isnull=True) | Q(menu_item__isnull=False, platter__isnull=False)).count()
        valid_target = Q(menu_item__isnull=False, platter__isnull=True) | Q(platter__isnull=False, menu_item__isnull=True)
        visible_target = Q(menu_item_id__in=self.dishes.values("pk"), platter__isnull=True) | Q(platter_id__in=self.platters.values("pk"), menu_item__isnull=True)
        self.inaccessible_target_line_count = all_lines.filter(valid_target).exclude(visible_target).count()
        self._base = all_lines.filter(Q(menu_item_id__in=self.dish_ids, platter__isnull=True) |
            Q(platter_id__in=self.platter_ids, menu_item__isnull=True))
        return self._base

    def category_ref(self, row):
        if row["category_id"] not in self._category_ids:
            return None
        return {"id": row["category_id"], "name": row["category_name"],
            "name_dari": row["category_name_dari"], "name_pashto": row["category_name_pashto"]}

    def sales_row(self, row, products):
        kind = "dish" if row["product_type"] == "menu_item" else "platter"
        product = products.get((kind, row["product_id"]))
        return {"product": {"id": row["product_id"], "product_type": kind, "name": row["name"],
                "name_dari": row["name_dari"], "name_pashto": row["name_pashto"]},
            "current_category": self.category_ref(row),
            "current_catalogue_price": product.get_effective_price(self.branch) if product else None,
            "units_sold": row["units_sold"], "qualifying_order_count": row["order_count"],
            "gross_sales": row["gross_sales"], "attributed_discount": row["discount"],
            "net_revenue": row["net_sales"], "average_realized_price": row["average_price"],
            "cancelled_units": row["cancelled_quantity"], "revenue_share_percent": ZERO}

    def rows(self):
        if self._rows is not None:
            return self._rows
        base = self.base()
        products = {("dish", p.pk): p for p in self.dishes.filter(pk__in=self.dish_ids)}
        products.update({("platter", p.pk): p for p in self.platters.filter(pk__in=self.platter_ids)})
        rows = []
        for kind in ("menu_item", "platter"):
            aggregated = Sales._aggregate_product_sales(base, product_type=kind)
            cancelled = Sales._aggregate_cancelled_quantities(base, product_type=kind)
            normalized = Sales._normalize_sales_rows(aggregated, kind, cancelled)
            # Use the service's zero-product merge, retaining precise money values.
            if self.p.get("include_zero_sales", False):
                model = self.dishes.model if kind == "menu_item" else self.platters.model
                zero = Sales._empty_products(model, kind, self.restaurant, self.branch, None, "")
                allowed = set(self.dish_ids if kind == "menu_item" else self.platter_ids)
                normalized = Sales._merge_zero_products(normalized, [r for r in zero if r["product_id"] in allowed])
            for row in normalized:
                if row["units_sold"] > 0 or self.p.get("include_zero_sales", False):
                    # Zero-sale catalogue products can still have cancelled lines.
                    row["cancelled_quantity"] = cancelled.get(row["product_id"], 0)
                    rows.append(self.sales_row(row, products))
        total = sum((r["net_revenue"] for r in rows), ZERO)
        for row in rows:
            row["revenue_share_percent"] = rounded(row["net_revenue"] / total * 100) if total else ZERO
        self._rows = rows
        return rows

    def lines_for(self, rows):
        dishes = [r["product"]["id"] for r in rows if r["product"]["product_type"] == "dish"]
        platters = [r["product"]["id"] for r in rows if r["product"]["product_type"] == "platter"]
        return self.base().filter(Q(menu_item_id__in=dishes) | Q(platter_id__in=platters))

    def metrics(self, rows):
        units = sum(r["units_sold"] for r in rows)
        gross = sum((r["gross_sales"] for r in rows), ZERO)
        discount = sum((r["attributed_discount"] for r in rows), ZERO)
        revenue = sum((r["net_revenue"] for r in rows), ZERO)
        selling = sum(r["units_sold"] > 0 for r in rows)
        orders = self.lines_for(rows).exclude(status="cancelled").values("order_id").distinct().count()
        return {"distinct_selling_products": selling, "matched_product_count": len(rows), "units_sold": units,
            "qualifying_order_count": orders, "gross_sales": gross, "attributed_discount": discount,
            "net_revenue": revenue, "average_realized_price": rounded(revenue / units) if units else ZERO,
            "average_revenue_per_selling_product": rounded(revenue / selling) if selling else ZERO,
            "cancelled_units": sum(r["cancelled_units"] for r in rows)}

    def order_rows(self, rows, *, reverse=None):
        sort = self.p.get("sort", "-net_revenue")
        key = sort.lstrip("-")
        descending = sort.startswith("-") if reverse is None else reverse
        def value(row):
            return (row["product"]["name"].casefold() if key == "name" else row[key],
                row["product"]["product_type"], row["product"]["id"])
        return sorted(rows, key=value, reverse=descending)

    def quality(self, rows):
        lines = self.lines_for(rows).exclude(status="cancelled")
        fallback = lines.filter(price_at_order__isnull=True)
        return {"legacy_current_price_fallback_line_count": fallback.count(),
            "legacy_current_price_fallback_units": fallback.aggregate(value=Sum("quantity"))["value"] or 0,
            "invalid_percentage_line_count": lines.filter(Q(order__discount_percent__lt=0) | Q(order__discount_percent__gt=100)).count(),
            "malformed_target_line_count_excluded_in_period": self.invalid_target_line_count,
            "inaccessible_target_line_count_excluded_in_period": self.inaccessible_target_line_count,
            "retained_line_scope_complete": not (self.invalid_target_line_count or self.inaccessible_target_line_count)}

    def sales_list(self):
        rows = self.rows()
        return {**self.sales_meta(), "totals": self.metrics(rows), "data_quality": self.quality(rows),
            **paginate_rows(self.order_rows(rows), self.p)}

    def category_groups(self, rows):
        groups = {}
        for row in rows:
            identity = row["current_category"]["id"] if row["current_category"] else None
            groups.setdefault(identity, []).append(row)
        total = sum((r["net_revenue"] for r in rows), ZERO)
        limit = self.p.get("limit", 5)
        result = []
        for selected in groups.values():
            metrics = self.metrics(selected)
            result.append({"current_category": selected[0]["current_category"], "totals": metrics,
                "revenue_share_percent": rounded(metrics["net_revenue"] / total * 100) if total else ZERO,
                "top_products": self.order_rows(selected, reverse=True)[:limit],
                "bottom_products": self.order_rows([r for r in selected if r["units_sold"] > 0], reverse=False)[:limit]})
        return sorted(result, key=lambda r: (-r["totals"]["net_revenue"], r["current_category"]["id"] if r["current_category"] else -1))

    def trends(self, rows):
        group = self.p.get("group_by", "month")
        truncator = {"day": TruncDay, "week": TruncWeek, "month": TruncMonth}[group]("order__created_at", tzinfo=KABUL)
        lines = self.lines_for(rows).exclude(status="cancelled")
        points = {}
        for product_type, relation in (("menu_item", "menu_item"), ("platter", "platter")):
            gross, discount = Sales._money_expressions(product_type)
            groups = lines.filter(**{relation + "__isnull": False}).annotate(period=truncator).values(
                "period", product_id=F(relation + "_id"), name=F(relation + "__name"),
                name_dari=F(relation + "__name_dari"), name_pashto=F(relation + "__name_pashto"),
                category_id=F(relation + "__category_id"), category_name=F(relation + "__category__name"),
                category_name_dari=F(relation + "__category__name_dari"), category_name_pashto=F(relation + "__category__name_pashto")
            ).annotate(units_sold=Sum("quantity"), order_count=Count("order_id", distinct=True), gross_sales=Sum(gross), discount=Sum(discount)).order_by("period", "product_id")
            for raw in groups:
                period = raw["period"].date().isoformat()
                normalized = Sales._normalize_sales_rows([raw], product_type, {})[0]
                point = points.setdefault(period, {"period": period, "units_sold": 0, "gross_sales": ZERO, "attributed_discount": ZERO, "net_revenue": ZERO})
                point["units_sold"] += normalized["units_sold"]
                point["gross_sales"] += normalized["gross_sales"]
                point["attributed_discount"] += normalized["discount"]
                point["net_revenue"] += normalized["net_sales"]
        ordered = [points[key] for key in sorted(points)]
        metrics = self.metrics(rows)
        reconciliation = {key: metrics[key] - sum((r[key] for r in ordered), ZERO) for key in ("gross_sales", "attributed_discount", "net_revenue")}
        return {"group_by": group, **paginate_rows(ordered, self.p, page_key="trends_page"),
            "rounding_reconciliation_difference": reconciliation}

    def sales_summary(self):
        rows = self.rows()
        limit = self.p.get("limit", 5)
        return {**self.sales_meta(), "totals": self.metrics(rows), "data_quality": self.quality(rows),
            "top_products": self.order_rows(rows, reverse=True)[:limit],
            "bottom_products": self.order_rows([r for r in rows if r["units_sold"] > 0], reverse=False)[:limit],
            "by_product_type": [{"product_type": kind, "totals": self.metrics([r for r in rows if r["product"]["product_type"] == kind])} for kind in ("dish", "platter")],
            "categories": paginate_rows(self.category_groups(rows), self.p), "trends": self.trends(rows)}

    def product_sales_summary(self):
        result = self.sales_summary()
        kind = self.p["product_type"]
        product = self.choose(self.dishes if kind == "dish" else self.platters, "product")
        # A valid never-sold product still has a useful identity with zero totals.
        result["product"] = {**reference(product), "product_type": kind}
        result["current_catalogue_price"] = product.get_effective_price(self.branch)
        return result

    def category_sales_summary(self):
        rows = self.rows()
        groups = self.category_groups(rows)
        represented = {r["current_category"]["id"] for r in groups if r["current_category"]}
        category_ids = self.requested_category_ids
        if category_ids is None and self.p.get("include_zero_sales"):
            category_ids = self._category_ids
        if category_ids is not None:
            for category in self.categories.filter(pk__in=category_ids - represented).order_by("pk"):
                groups.append({"current_category": reference(category), "totals": self.metrics([]),
                    "revenue_share_percent": ZERO, "top_products": [], "bottom_products": []})
        return {**self.sales_meta(), "totals": self.metrics(rows), "data_quality": self.quality(rows),
            "categories": paginate_rows(groups, self.p), "trends": self.trends(rows)}
