"""Authorized, read-only Orders reporting. No lifecycle or payment writes.

Money aggregates use integer millionths of AFN. This is a database adapter of
Order.get_total(), not a new price policy; parity with the model and Reports
helpers is tested. Existing Menu sales expressions supply the line-price basis.
"""
from datetime import datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.db.models import (
    Avg, BigIntegerField, BooleanField, Case, Count, DateTimeField, DurationField, Exists, ExpressionWrapper, F, IntegerField,
    Max, Min, OuterRef, Prefetch, Q, Subquery, Sum, Value, When,
)
from django.db.models.functions import Cast, Coalesce, ExtractHour, Round, TruncDay, TruncMonth, TruncWeek
from django.utils import timezone
from knowledge.access import resolve_principal
from knowledge.errors import GatewayError
from menu.models import Category, MenuItem, Platter, Station
from menu.selectors import KABUL, activity_dates, dated, named, policies_allow, scoped
from reports.services.menu_items import MenuItemSalesReportService
from users.models import Staff
from .models import DiscountCard, DiscountRequest, FINALIZED_ORDER_STATUSES, Order, OrderItem, Reservation, Table

SUCCESS = ("completed", "delivered")
ACTIVE = tuple(value for value, _ in Order.STATUS_CHOICES if value not in FINALIZED_ORDER_STATUSES)
SCALE = Decimal("1000000")
ZERO = Decimal("0.00")


class OrdersQueryError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def orders_operation_views(operation):
    from . import views as v
    from reports.views import generate_report
    from users.views import staffApi
    records = (v.order_list_create.cls,)
    detail = (v.OrderRetrieveDestroyView,)
    reports = records + (generate_report.cls,)
    table = (v.table_list_create.cls,)
    reservations = (v.reservation_list_create.cls,)
    requests = (v.all_discount_requests.cls,)
    cards = (v.discount_cards.cls,)
    return {
        **{key: records for key in ("list_orders", "list_order_items", "list_active_orders", "list_cancelled_order_items")},
        **{key: detail for key in ("get_order_details", "get_order_item_details", "get_order_summary")},
        **{key: reports for key in ("get_orders_summary", "get_order_status_summary", "get_order_type_summary",
            "get_order_sales_summary", "get_order_charges_summary", "get_order_preparation_summary", "get_order_fulfillment_summary",
            "get_order_cancellations_summary", "get_order_items_summary", "get_delivery_orders_summary", "get_order_discounts_summary")},
        "get_order_staff_activity_summary": reports + (staffApi.cls,),
        "list_tables": table, "get_table_details": (v.TableRetrieveUpdateDestroyView,), "get_tables_summary": table,
        "get_table_reservation_schedule": table + reservations,
        "list_reservations": reservations,
        **{key: reservations + records for key in ("get_reservations_summary", "get_reservation_financial_summary", "get_reservation_guest_demand_summary")},
        "get_reservation_details": (v.ReservationRetrieveUpdateDestroyView,) + records,
        "list_reservation_orders": reservations + records,
        **{key: requests for key in ("list_discount_requests", "get_discount_request_details", "get_discount_requests_summary")},
        "list_discount_cards": cards, "get_discount_card_details": (v.discount_card_details.cls,),
        "list_discount_card_orders": cards + records, "get_discount_cards_summary": cards,
    }.get(operation, ())


def authorize_orders(principal, operation):
    try:
        user = get_user_model().objects.select_related("staff_profile__restaurant__subscription", "staff_profile__active_branch").get(pk=principal.user_id)
        if not principal.staff_id or resolve_principal(user).binding != principal.binding:
            raise OrdersQueryError("PERMISSION_DENIED")
    except (get_user_model().DoesNotExist, GatewayError, ValueError):
        raise OrdersQueryError("PERMISSION_DENIED") from None
    if not policies_allow(user, orders_operation_views(operation)):
        raise OrdersQueryError("PERMISSION_DENIED")
    return user


def integer(expression):
    return Cast(expression, BigIntegerField())


def cents(expression):
    # Stored prices/percentages have two decimals. Round before casting avoids
    # truncating SQLite's representation of e.g. 0.29 * 100 to 28 cents.
    return integer(Round(expression * Value(100), 0))


def sum_or_zero(expression, **kwargs):
    return Coalesce(Sum(expression, **kwargs), Value(0), output_field=BigIntegerField())


def reservation_annotations(qs):
    hours = integer((F("duration_minutes") + Value(59)) / Value(60))
    return qs.annotate(_dynamic_cents=hours * cents(F("table__price_per_hour")),
        _stored_cents=cents(F("amount")), _paid_cents=cents(F("paid_amount")))


def line_annotations(qs):
    dish_gross, _ = MenuItemSalesReportService._money_expressions("menu_item")
    platter_gross, _ = MenuItemSalesReportService._money_expressions("platter")
    return qs.annotate(_line_cents=Case(When(menu_item__isnull=False, then=cents(dish_gross)),
        default=cents(platter_gross), output_field=BigIntegerField()))


def scheduled_end():
    duration = ExpressionWrapper(Cast(F("duration_minutes"), IntegerField()) * Value(timedelta(minutes=1)), output_field=DurationField())
    return ExpressionWrapper(F("start_time") + duration, output_field=DateTimeField())


def order_annotations(qs):
    """SQL projection of the existing Order/Orders Report charge calculation.

    Correlated line aggregates prevent joins to requests/cards/reservations from
    multiplying order values. No per-order Python query or unbounded model list.
    """
    lines = line_annotations(OrderItem.objects.filter(order_id=OuterRef("pk"))).order_by().values("order_id")
    sums = lines.annotate(value=sum_or_zero("_line_cents", filter=~Q(status="cancelled")), all_value=sum_or_zero("_line_cents"),
        line_count=Count("pk", filter=~Q(status="cancelled")), units=sum_or_zero("quantity", filter=~Q(status="cancelled")),
        all_count=Count("pk"), all_units=sum_or_zero("quantity"), fallback=Count("pk", filter=Q(price_at_order__isnull=True) & ~Q(status="cancelled")))
    def sub(field):
        return Coalesce(Subquery(sums.values(field)[:1], output_field=BigIntegerField()), Value(0))
    hours = integer((F("reservation__duration_minutes") + Value(59)) / Value(60))
    qs = qs.annotate(_item_cents=sub("value"), _all_item_cents=sub("all_value"), _line_count=sub("line_count"), _units=sub("units"),
        _all_line_count=sub("all_count"), _all_units=sub("all_units"), _fallback_lines=sub("fallback"),
        _reservation_cents=Case(When(reservation__reservation_type__in=("fee", "prepaid"),
            then=hours * cents(F("reservation__table__price_per_hour"))), default=Value(0), output_field=BigIntegerField()),
        _delivery_cents=Case(When(order_type="delivery", then=cents(F("delivery_fee"))), default=Value(0), output_field=BigIntegerField()),
        _percent_units=cents(F("discount_percent")))
    qs = qs.annotate(_subtotal_cents=F("_item_cents") + F("_reservation_cents") + F("_delivery_cents"))
    return qs.annotate(_discount_units=F("_subtotal_cents") * F("_percent_units"),
        _value_units=F("_subtotal_cents") * Value(10000) - F("_subtotal_cents") * F("_percent_units"),
        _food_units=F("_item_cents") * (Value(10000) - F("_percent_units")),
        _delivery_units=F("_delivery_cents") * (Value(10000) - F("_percent_units")),
        _reservation_units=F("_reservation_cents") * (Value(10000) - F("_percent_units")))


def order_charge_annotations(qs):
    """Annotate only per-order non-food charges.

    Summary aggregates combine these values with one set-based OrderItem
    aggregate.  This avoids expanding the same correlated line subquery for
    every total and breakdown while preserving ``order_annotations`` semantics.
    """
    hours = integer((F("reservation__duration_minutes") + Value(59)) / Value(60))
    qs = qs.annotate(
        _reservation_cents=Case(
            When(
                reservation__reservation_type__in=("fee", "prepaid"),
                then=hours * cents(F("reservation__table__price_per_hour")),
            ),
            default=Value(0),
            output_field=BigIntegerField(),
        ),
        _delivery_cents=Case(
            When(order_type="delivery", then=cents(F("delivery_fee"))),
            default=Value(0),
            output_field=BigIntegerField(),
        ),
        _percent_units=cents(F("discount_percent")),
    ).annotate(_extra_cents=F("_reservation_cents") + F("_delivery_cents"))
    return qs.annotate(
        _extra_discount_units=F("_extra_cents") * F("_percent_units"),
        _extra_value_units=F("_extra_cents") * (Value(10000) - F("_percent_units")),
        _delivery_value_units=F("_delivery_cents") * (Value(10000) - F("_percent_units")),
        _reservation_value_units=F("_reservation_cents") * (Value(10000) - F("_percent_units")),
    )


def line_financial_annotations(qs):
    """Annotate saved/fallback line value using its parent order discount."""
    qs = line_annotations(qs).annotate(_order_percent_units=cents(F("order__discount_percent")))
    return qs.annotate(
        _line_discount_units=F("_line_cents") * F("_order_percent_units"),
        _line_value_units=F("_line_cents") * (Value(10000) - F("_order_percent_units")),
    )


def amount(units, divisor=SCALE):
    return Decimal(units or 0) / divisor


def average(value, count):
    return (value / count).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if count else None


class OrdersQueries:
    def __init__(self, *, principal, operation, parameters):
        self.user = authorize_orders(principal, operation)
        self.principal, self.operation, self.p = principal, operation, dict(parameters)
        self.restaurant_id, self.branch_id = int(principal.restaurant_id), int(principal.branch_id)
        self.start, self.end = activity_dates(self.p)
        if (self.start or self.end) and operation in {"list_tables", "get_table_details", "get_tables_summary", "list_discount_cards", "get_discount_card_details", "get_discount_cards_summary"}:
            raise OrdersQueryError("INVALID_PARAMETERS")
        from . import views as v
        from users.views import staffApi
        self.can_staff = policies_allow(self.user, (staffApi.cls,))
        self.can_reservation = policies_allow(self.user, (v.reservation_list_create.cls,))
        self.can_card = policies_allow(self.user, (v.discount_cards.cls,))
        self.can_request = policies_allow(self.user, (v.all_discount_requests.cls,))
        self.tables = Table.objects.filter(restaurant_id=self.restaurant_id, branch_id=self.branch_id)
        self.reservations = Reservation.objects.filter(restaurant_id=self.restaurant_id, branch_id=self.branch_id,
            table_id__in=self.tables.values("pk"))
        self.cards = DiscountCard.objects.filter(restaurant_id=self.restaurant_id, branch_id=self.branch_id)
        self.staff = Staff.objects.filter(restaurant_id=self.restaurant_id, branches__id=self.branch_id).distinct()
        self.dishes = scoped(MenuItem.objects.all(), self.restaurant_id, self.branch_id)
        self.platters = scoped(Platter.objects.all(), self.restaurant_id, self.branch_id)
        self.stations = scoped(Station.objects.all(), self.restaurant_id, self.branch_id)
        self.categories = scoped(Category.objects.all(), self.restaurant_id, self.branch_id)
        raw = Order.objects.filter(restaurant_id=self.restaurant_id, branch_id=self.branch_id)
        invalid_line = OrderItem.objects.filter(order_id=OuterRef("pk")).exclude(
            Q(menu_item_id__in=self.dishes.values("pk"), platter__isnull=True) |
            Q(platter_id__in=self.platters.values("pk"), menu_item__isnull=True))
        self.orders = raw.filter(Q(table__isnull=True) | Q(table_id__in=self.tables.values("pk"))).filter(
            Q(reservation__isnull=True) | Q(reservation_id__in=self.reservations.values("pk"))).filter(
            Q(discount_card__isnull=True) | Q(discount_card_id__in=self.cards.values("pk"))).exclude(Exists(invalid_line))
        self.raw_orders = raw
        self._station_cache = {}

    def meta(self, date_basis="Order.created_at"):
        return {"scope": "trusted_active_branch", "currency": "AFN", "timezone": "Asia/Kabul", "as_of": timezone.now(), "staff_identity_accessible": self.can_staff,
            "date_basis": date_basis, "period": {"from": self.start, "to": self.end},
            "basis": "Current records within the authorized filtered population, not historical status/charge snapshots. Calculated order values are not verified cash collections.",
            "limitations": []}

    def check_object(self, record):
        request = SimpleNamespace(user=self.user, method="GET", query_params={}, GET={})
        target = record.order if isinstance(record, (OrderItem, DiscountRequest)) else record
        for cls in orders_operation_views(self.operation):
            view = cls()
            view.request, view.args, view.kwargs = request, (), {}
            if not all(policy.has_object_permission(request, view, target) for policy in view.get_permissions()):
                raise OrdersQueryError("PERMISSION_DENIED")

    def resolve(self, qs, kind, *, name_field="name", number=None, required=True):
        p = self.p
        has_filter = False
        if kind + "_id" in p:
            qs, has_filter = qs.filter(pk=p[kind + "_id"]), True
        if number and kind + "_number" in p:
            qs, has_filter = qs.filter(**{number: p[kind + "_number"]}), True
        if kind + "_name" in p:
            text = p[kind + "_name"]
            exact = qs.filter(**{name_field + "__iexact": text})
            qs = exact if exact.exists() else qs.filter(**{name_field + "__icontains": text})
            has_filter = True
        if not has_filter:
            if required:
                raise OrdersQueryError("INVALID_PARAMETERS")
            return None
        matches = list(qs[:2])
        if len(matches) != 1:
            raise OrdersQueryError("AMBIGUOUS_RECORD" if matches else "RECORD_NOT_AVAILABLE")
        self.check_object(matches[0])
        return matches[0]

    def filter_ref(self, qs, prefix, source, kind, *, field="name"):
        if kind + "_id" in self.p:
            source = source.filter(pk=self.p[kind + "_id"])
        if kind + "_name" in self.p:
            source = source.filter(**{field + "__icontains": self.p[kind + "_name"]})
        return qs.filter(**{prefix + "__in": source.values("pk")})

    def page(self, qs, mapper, *, page_key="page", sort=None):
        number, size = self.p.get(page_key, self.p.get("page", 1)), self.p.get("page_size", 10)
        count = qs.count()
        ordering = list(sort) if isinstance(sort, (list, tuple)) else [sort or "pk"]
        if not qs.query.group_by:
            ordering.append("pk")
        qs = qs.order_by(*ordering)
        return {"results": [mapper(row) for row in qs[(number - 1) * size:number * size]],
            "pagination": {"page": number, "page_size": size, "total": count, "has_more": number * size < count}}

    def actor(self, person):
        if not person or not self.can_staff or person.restaurant_id != self.restaurant_id:
            return None
        # A preloaded set avoids N+1 queries while enforcing branch membership.
        if not hasattr(self, "_staff_ids"):
            self._staff_ids = set(self.staff.values_list("pk", flat=True))
        return {"id": person.pk, "name": person.name} if person.pk in self._staff_ids else None

    @staticmethod
    def ref(record, number=None):
        if record is None:
            return None
        return {"id": record.pk, "label": str((getattr(record, number, None) if number else None) or getattr(record, "name", None) or record.pk)}

    def order_queryset(self, *, dates=True):
        qs = self.orders
        for key in ("order_id", "order_number", "order_type", "status", "reservation_id", "discount_card_id", "customer_id"):
            if key in self.p:
                qs = qs.filter(**{("pk" if key == "order_id" else key): self.p[key]})
        if "table_id" in self.p or "table_name" in self.p:
            qs = self.filter_ref(qs, "table_id", self.tables, "table")
        for role in ("created_by", "received_by", "delivery_boy"):
            if role + "_id" in self.p or role + "_name" in self.p:
                if not self.can_staff:
                    raise OrdersQueryError("PERMISSION_DENIED")
                qs = self.filter_ref(qs, role + "_id", self.staff, role)
        for key in ("customer_name", "customer_phone"):
            if key in self.p:
                qs = qs.filter(**{("name__icontains" if key == "customer_name" else "phone"): self.p[key]})
        if self.p.get("search"):
            text = self.p["search"]
            condition = Q(name__icontains=text)
            if text.isdecimal():
                condition |= Q(order_number=int(text)) | Q(pk=int(text))
            qs = qs.filter(condition)
        for key, lookup in (("discount_percent_min", "discount_percent__gte"), ("discount_percent_max", "discount_percent__lte")):
            if key in self.p:
                qs = qs.filter(**{lookup: self.p[key]})
        if dates:
            qs = dated(qs, "created_at", self.p)
        if self.operation == "list_active_orders":
            qs = qs.filter(status__in=ACTIVE)
        if self.operation == "get_delivery_orders_summary":
            qs = qs.filter(order_type="delivery")
        if self.operation == "list_reservation_orders":
            qs = qs.filter(reservation__isnull=False)
        if self.operation == "list_discount_card_orders":
            card = self.resolve(self.cards, "discount_card", name_field="card_name")
            qs = qs.filter(discount_card=card)
        if self.p.get("station_id") or self.p.get("station_name"):
            qs = qs.filter(pk__in=self.station_lines(OrderItem.objects.filter(order_id__in=self.orders.values("pk"))).values("order_id"))
        qs = order_annotations(qs)
        for key, lookup in (("amount_min", "_value_units__gte"), ("amount_max", "_value_units__lte")):
            if key in self.p:
                qs = qs.filter(**{lookup: Decimal(self.p[key]) * SCALE})
        if "amount_min" in self.p and "amount_max" in self.p and Decimal(self.p["amount_min"]) > Decimal(self.p["amount_max"]):
            raise OrdersQueryError("INVALID_PARAMETERS")
        return qs.select_related("table", "reservation__table", "created_by", "received_by", "delivery_boy", "discount_card")

    def charges(self, order):
        return {"item_subtotal": amount(order._item_cents, Decimal(100)), "reservation_charge": amount(order._reservation_cents, Decimal(100)),
            "delivery_charge": amount(order._delivery_cents, Decimal(100)), "before_discount": amount(order._subtotal_cents, Decimal(100)),
            "discount_percent": order.discount_percent, "calculated_discount": amount(order._discount_units),
            "stored_discount_amount_ignored": order.discount_amount, "calculated_total": amount(order._value_units)}

    def order_record(self, order):
        return {"order": self.ref(order, "order_number"), "order_type": order.order_type, "status": order.status,
            "created_at": order.created_at, "updated_at": order.updated_at, "customer_display_name": order.name,
            "table": self.ref(order.table), "reservation": self.ref(order.reservation, "reservation_number"),
            "created_by": self.actor(order.created_by), "received_by": self.actor(order.received_by), "delivery_staff": self.actor(order.delivery_boy),
            "non_cancelled_line_count": order._line_count, "non_cancelled_quantity": order._units,
            "all_line_count": order._all_line_count, "all_quantity": order._all_units, "charges": self.charges(order),
            "paid_at": order.paid_at, "bill_printed": order.is_printed, "preparation_start": order.preparation_start,
            "preparation_end": order.preparation_end, "preparation_minutes": self.duration(order),
            "legacy_price_fallback_line_count": order._fallback_lines,
            "displayed_balance_after_reservation_prepayment": max(amount(order._value_units) - (order.reservation.paid_amount if order.reservation else ZERO), ZERO)}

    @staticmethod
    def duration(order):
        if not order.preparation_start or not order.preparation_end or order.preparation_end < order.preparation_start:
            return None
        delta = order.preparation_end - order.preparation_start
        seconds = Decimal(delta.days * 86400 + delta.seconds) + Decimal(delta.microseconds) / 1000000
        return (seconds / 60).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    def order_list(self):
        return {**self.meta(), **self.page(self.order_queryset(), self.order_record, sort=self.p.get("sort", "-created_at"))}

    def order_details(self, *, compact=False):
        order = self.resolve(self.order_queryset(), "order", number="order_number")
        result = {**self.meta(), "order": self.order_record(order)}
        if not compact:
            result.update(customer_phone=order.phone, address=order.address, note=order.note,
                discount_card_accessible=self.can_card, discount_requests_accessible=self.can_request,
                discount_card=self.ref(order.discount_card, "card_name") if self.can_card else None,
                items=self.page(self.line_queryset().filter(order=order), self.line_record, page_key="items_page"),
                discount_requests=self.page(self.request_queryset(dates=False).filter(order=order), self.request_record,
                    page_key="requests_page") if self.can_request else self.empty_page())
        return result

    def order_summary(self):
        return self.order_details(compact=True)

    def empty_page(self):
        return {"results": [], "pagination": {"page": 1, "page_size": self.p.get("page_size", 10), "total": 0, "has_more": False}}

    def station_lines(self, qs):
        if not ("station_id" in self.p or "station_name" in self.p):
            return qs
        stations = self.stations
        if "station_id" in self.p:
            stations = stations.filter(pk=self.p["station_id"])
        if "station_name" in self.p:
            stations = named(stations, self.p["station_name"])
        defaults = self.stations.filter(is_default=True, is_active=True).annotate(
            branch_first=Case(When(branch_id=self.branch_id, then=Value(0)), default=Value(1))).order_by("branch_first", "pk")
        default = defaults.values_list("pk", flat=True).first()
        condition = Q(menu_item__station_id__in=stations.values("pk")) | Q(platter__station_id__in=stations.values("pk"))
        if default and stations.filter(pk=default).exists():
            condition |= Q(menu_item__isnull=False, menu_item__station__isnull=True) | Q(platter__isnull=False, platter__station__isnull=True)
        return qs.filter(condition)

    def line_queryset(self):
        orders = self.order_queryset()
        qs = OrderItem.objects.filter(order_id__in=orders.values("pk"))
        for kind, source in (("menu_item", self.dishes), ("platter", self.platters)):
            if kind + "_id" in self.p or kind + "_name" in self.p:
                selected = source
                if kind + "_id" in self.p:
                    selected = selected.filter(pk=self.p[kind + "_id"])
                if kind + "_name" in self.p:
                    selected = named(selected, self.p[kind + "_name"])
                qs = qs.filter(**{kind + "_id__in": selected.values("pk")})
        if "category_id" in self.p or "category_name" in self.p:
            categories = self.categories
            if "category_id" in self.p:
                categories = categories.filter(pk=self.p["category_id"])
            if "category_name" in self.p:
                categories = named(categories, self.p["category_name"])
            qs = qs.filter(Q(menu_item__category_id__in=categories.values("pk")) | Q(platter__category_id__in=categories.values("pk")))
        for key in ("line_status", "order_item_id"):
            if key in self.p:
                qs = qs.filter(**{("status" if key == "line_status" else "pk"): self.p[key]})
        for role in ("added_by", "cancelled_by"):
            if role + "_id" in self.p or role + "_name" in self.p:
                if not self.can_staff:
                    raise OrdersQueryError("PERMISSION_DENIED")
                qs = self.filter_ref(qs, role + "_id", self.staff, role)
        if self.operation == "list_cancelled_order_items":
            qs = qs.filter(status="cancelled")
        cancellation_dates = {key.removeprefix("cancelled_"): value for key, value in self.p.items() if key in ("cancelled_date", "cancelled_date_from", "cancelled_date_to")}
        if cancellation_dates:
            qs = dated(qs, "cancelled_at", cancellation_dates)
        return line_annotations(self.station_lines(qs)).select_related("order", "menu_item__station", "platter__station", "added_by", "cancelled_by")

    def line_record(self, line):
        from .seriailizers import get_order_item_station
        product = line.menu_item or line.platter
        station = get_order_item_station(SimpleNamespace(context=self._station_cache), line)
        if station and (station.restaurant_id != self.restaurant_id or station.branch_id not in (None, self.branch_id)):
            station = None
        return {"id": line.pk, "order": self.ref(line.order, "order_number"), "order_status": line.order.status,
            "product": {"id": product.pk, "label": product.name, "product_type": "dish" if line.menu_item_id else "platter"},
            "quantity": line.quantity, "price_at_order": line.price_at_order,
            "effective_unit_price": line.price_at_order if line.price_at_order is not None else product.price,
            "legacy_price_fallback": line.price_at_order is None, "gross_line_value": amount(line._line_cents, Decimal(100)),
            "status": line.status, "added_by": self.actor(line.added_by), "cancelled_by": self.actor(line.cancelled_by),
            "approved_at": line.approved_at, "started_at": line.started_at, "ready_at": line.ready_at, "cancelled_at": line.cancelled_at,
            "station": self.ref(station), "printed_to_kitchen": line.is_printed_to_kitchen, "is_new": line.is_new, "description": line.description}

    def line_list(self):
        meta = self.meta("Order.created_at; optional cancelled_date bounds independently filter OrderItem.cancelled_at")
        return {**meta, **self.page(self.line_queryset(), self.line_record, sort=self.p.get("sort", "-id"))}

    def line_details(self):
        line = self.resolve(self.line_queryset(), "order_item")
        return {**self.meta(), "item": self.line_record(line)}

    def metrics(self, qs):
        # ``order_annotations`` is ideal for record pages, but aggregating it
        # caused Django/PostgreSQL to repeat its correlated line subquery for
        # every selected metric.  Restrict the trusted cohort once, then combine
        # one order-charge aggregate with one line aggregate.  The calculation
        # remains algebraically identical to Order.get_total().
        cohort = Order.objects.filter(pk__in=qs.order_by().values("pk"))
        order_raw = order_charge_annotations(cohort).aggregate(
            count=Count("pk"),
            success=Count("pk", filter=Q(status__in=SUCCESS)),
            cancelled=Count("pk", filter=Q(status="cancelled")),
            extra_value=sum_or_zero("_extra_value_units"),
            success_extra_value=sum_or_zero("_extra_value_units", filter=Q(status__in=SUCCESS)),
            success_delivery=sum_or_zero("_delivery_value_units", filter=Q(status__in=SUCCESS)),
            success_reservation=sum_or_zero("_reservation_value_units", filter=Q(status__in=SUCCESS)),
            extra_discount=sum_or_zero("_extra_discount_units"),
            success_extra_discount=sum_or_zero("_extra_discount_units", filter=Q(status__in=SUCCESS)),
            reservation_charge=sum_or_zero("_reservation_cents"),
            delivery_charge=sum_or_zero("_delivery_cents"),
            invalid_percent=Count("pk", filter=Q(discount_percent__lt=0) | Q(discount_percent__gt=100)),
        )
        line_raw = line_financial_annotations(
            OrderItem.objects.filter(order_id__in=cohort.values("pk"))
        ).aggregate(
            value=sum_or_zero("_line_value_units", filter=~Q(status="cancelled")),
            revenue=sum_or_zero(
                "_line_value_units", filter=~Q(status="cancelled") & Q(order__status__in=SUCCESS)
            ),
            discount=sum_or_zero("_line_discount_units", filter=~Q(status="cancelled")),
            success_discount=sum_or_zero(
                "_line_discount_units", filter=~Q(status="cancelled") & Q(order__status__in=SUCCESS)
            ),
            item_subtotal=sum_or_zero("_line_cents", filter=~Q(status="cancelled")),
            lines=Count("pk", filter=~Q(status="cancelled")),
            units=sum_or_zero("quantity", filter=~Q(status="cancelled")),
            all_lines=Count("pk"),
            all_units=sum_or_zero("quantity"),
            fallback=Count("pk", filter=Q(price_at_order__isnull=True) & ~Q(status="cancelled")),
        )
        value = line_raw["value"] + order_raw["extra_value"]
        revenue = line_raw["revenue"] + order_raw["success_extra_value"]
        discount = line_raw["discount"] + order_raw["extra_discount"]
        success_discount = line_raw["success_discount"] + order_raw["success_extra_discount"]
        return {"order_count": order_raw["count"], "successful_order_count": order_raw["success"], "cancelled_order_count": order_raw["cancelled"],
            "all_status_calculated_value": amount(value), "successful_order_revenue": amount(revenue),
            "average_successful_order_value": average(amount(revenue), order_raw["success"]) if order_raw["success"] else ZERO,
            "successful_food_revenue": amount(line_raw["revenue"]), "successful_delivery_revenue": amount(order_raw["success_delivery"]),
            "successful_reservation_revenue": amount(order_raw["success_reservation"]), "calculated_discount": amount(discount),
            "successful_discount": amount(success_discount), "item_subtotal": amount(line_raw["item_subtotal"], Decimal(100)),
            "reservation_charge": amount(order_raw["reservation_charge"], Decimal(100)), "delivery_charge": amount(order_raw["delivery_charge"], Decimal(100)),
            "non_cancelled_line_count": line_raw["lines"], "non_cancelled_quantity": line_raw["units"], "all_line_count": line_raw["all_lines"],
            "all_quantity": line_raw["all_units"], "legacy_price_fallback_line_count": line_raw["fallback"], "invalid_discount_percentage_count": order_raw["invalid_percent"]}

    @staticmethod
    def _sales_cell(status, order_type):
        return {"status": status, "order_type": order_type, "order_count": 0,
            "extra_value": 0, "delivery": 0, "reservation": 0, "discount": 0,
            "reservation_charge": 0, "delivery_charge": 0, "invalid_percent": 0,
            "line_value": 0, "line_discount": 0, "item_subtotal": 0,
            "lines": 0, "units": 0, "all_lines": 0, "all_units": 0, "fallback": 0}

    @classmethod
    def _rollup_sales_cells(cls, cells, **dimensions):
        result = cls._sales_cell(dimensions.get("status"), dimensions.get("order_type"))
        for cell in cells:
            if any(cell[key] != value for key, value in dimensions.items()):
                continue
            for key in result:
                if key not in {"status", "order_type"}:
                    result[key] += cell[key]
        return result

    @staticmethod
    def _sales_metrics_from_cell(cell):
        revenue_units = cell["line_value"] + cell["extra_value"]
        discount_units = cell["line_discount"] + cell["discount"]
        count = cell["order_count"]
        revenue = amount(revenue_units)
        return {"order_count": count, "successful_order_count": count, "cancelled_order_count": 0,
            "all_status_calculated_value": revenue, "successful_order_revenue": revenue,
            "average_successful_order_value": average(revenue, count) if count else ZERO,
            "successful_food_revenue": amount(cell["line_value"]), "successful_delivery_revenue": amount(cell["delivery"]),
            "successful_reservation_revenue": amount(cell["reservation"]), "calculated_discount": amount(discount_units),
            "successful_discount": amount(discount_units), "item_subtotal": amount(cell["item_subtotal"], Decimal(100)),
            "reservation_charge": amount(cell["reservation_charge"], Decimal(100)), "delivery_charge": amount(cell["delivery_charge"], Decimal(100)),
            "non_cancelled_line_count": cell["lines"], "non_cancelled_quantity": cell["units"], "all_line_count": cell["all_lines"],
            "all_quantity": cell["all_units"], "legacy_price_fallback_line_count": cell["fallback"],
            "invalid_discount_percentage_count": cell["invalid_percent"]}

    def _list_page(self, rows, *, page_key="page"):
        number, size = self.p.get(page_key, self.p.get("page", 1)), self.p.get("page_size", 10)
        start = (number - 1) * size
        return {"results": rows[start:start + size],
            "pagination": {"page": number, "page_size": size, "total": len(rows), "has_more": number * size < len(rows)}}

    def sales_summary(self, qs):
        """Set-based successful-sales summary without repeated per-order subqueries."""
        cohort = Order.objects.filter(pk__in=qs.order_by().values("pk"))
        order_groups = order_charge_annotations(cohort).order_by().values("status", "order_type").annotate(
            order_count=Count("pk"), extra_value=sum_or_zero("_extra_value_units"),
            delivery=sum_or_zero("_delivery_value_units"), reservation=sum_or_zero("_reservation_value_units"),
            discount=sum_or_zero("_extra_discount_units"), reservation_charge=sum_or_zero("_reservation_cents"),
            delivery_charge=sum_or_zero("_delivery_cents"),
            invalid_percent=Count("pk", filter=Q(discount_percent__lt=0) | Q(discount_percent__gt=100)),
        )
        line_groups = line_financial_annotations(
            OrderItem.objects.filter(order_id__in=cohort.values("pk"))
        ).order_by().values("order__status", "order__order_type").annotate(
            line_value=sum_or_zero("_line_value_units", filter=~Q(status="cancelled")),
            line_discount=sum_or_zero("_line_discount_units", filter=~Q(status="cancelled")),
            item_subtotal=sum_or_zero("_line_cents", filter=~Q(status="cancelled")),
            lines=Count("pk", filter=~Q(status="cancelled")),
            units=sum_or_zero("quantity", filter=~Q(status="cancelled")),
            all_lines=Count("pk"), all_units=sum_or_zero("quantity"),
            fallback=Count("pk", filter=Q(price_at_order__isnull=True) & ~Q(status="cancelled")),
        )
        cells = {}
        for row in order_groups:
            key = (row["status"], row["order_type"])
            cell = cells.setdefault(key, self._sales_cell(*key))
            for field in ("order_count", "extra_value", "delivery", "reservation", "discount",
                          "reservation_charge", "delivery_charge", "invalid_percent"):
                cell[field] = row[field]
        for row in line_groups:
            key = (row["order__status"], row["order__order_type"])
            cell = cells.setdefault(key, self._sales_cell(*key))
            for field in ("line_value", "line_discount", "item_subtotal", "lines", "units",
                          "all_lines", "all_units", "fallback"):
                cell[field] = row[field]
        cells = list(cells.values())
        total_cell = self._rollup_sales_cells(cells)
        totals = self._sales_metrics_from_cell(total_cell)

        total_orders = totals["order_count"]
        def group_row(key, cell):
            values = self._sales_metrics_from_cell(cell)
            return {"key": key, "reference": None, "order_count": values["order_count"],
                "percentage": average(Decimal(values["order_count"]) * 100, total_orders),
                "successful_order_count": values["successful_order_count"], "cancelled_order_count": 0,
                "quantity": values["non_cancelled_quantity"],
                "all_status_calculated_value": values["all_status_calculated_value"],
                "successful_order_revenue": values["successful_order_revenue"],
                "average_successful_order_value": values["average_successful_order_value"],
                "successful_delivery_revenue": values["successful_delivery_revenue"],
                "successful_reservation_revenue": values["successful_reservation_revenue"]}

        statuses = sorted({cell["status"] for cell in cells}, key=lambda value: str(value))
        types = sorted({cell["order_type"] for cell in cells}, key=lambda value: str(value))
        by_status = self._list_page([
            group_row(str(key) if key is not None else "unassigned", self._rollup_sales_cells(cells, status=key))
            for key in statuses
        ])
        by_type = self._list_page([
            group_row(str(key) if key is not None else "unassigned", self._rollup_sales_cells(cells, order_type=key))
            for key in types
        ], page_key="types_page")
        cross_rows = []
        for cell in sorted(cells, key=lambda value: (str(value["order_type"]), str(value["status"]))):
            values = self._sales_metrics_from_cell(cell)
            cross_rows.append({"status": cell["status"], "order_type": cell["order_type"],
                "order_count": values["order_count"], "quantity": values["non_cancelled_quantity"],
                "all_status_calculated_value": values["all_status_calculated_value"],
                "successful_order_revenue": values["successful_order_revenue"]})
        cross = self._list_page(cross_rows, page_key="status_types_page")

        group = self.p.get("group_by", "day")
        trunc_class = {"day": TruncDay, "week": TruncWeek, "month": TruncMonth}[group]
        trend_orders = order_charge_annotations(cohort).annotate(
            bucket=trunc_class("created_at", tzinfo=KABUL)
        ).order_by().values("bucket").annotate(
            count=Count("pk"), extra_value=sum_or_zero("_extra_value_units")
        )
        trend_number = self.p.get("trends_page", self.p.get("page", 1))
        trend_size = self.p.get("page_size", 10)
        trend_total = trend_orders.count()
        offset = (trend_number - 1) * trend_size
        trend_order_rows = list(trend_orders.order_by("bucket")[offset:offset + trend_size])
        buckets = [row["bucket"] for row in trend_order_rows]
        trend_lines = {}
        if buckets:
            rows = line_financial_annotations(
                OrderItem.objects.filter(order_id__in=cohort.values("pk"))
            ).annotate(bucket=trunc_class("order__created_at", tzinfo=KABUL)).filter(
                bucket__in=buckets
            ).order_by().values("bucket").annotate(
                value=sum_or_zero("_line_value_units", filter=~Q(status="cancelled"))
            )
            trend_lines = {row["bucket"]: row["value"] for row in rows}
        trend_rows = [{"period": row["bucket"].date(), "order_count": row["count"],
                       "successful_order_revenue": amount(row["extra_value"] + trend_lines.get(row["bucket"], 0))}
                      for row in trend_order_rows]
        trends = {"group_by": group, "results": trend_rows,
            "pagination": {"page": trend_number, "page_size": trend_size, "total": trend_total,
                           "has_more": trend_number * trend_size < trend_total}}

        return {**self.meta(), "totals": totals, "by_status": by_status,
            "status_type_groups": cross, "by_type": by_type, "trends": trends,
            "excluded_unsafe_order_count_in_period": dated(
                self.raw_orders.exclude(pk__in=self.orders.values("pk")), "created_at", self.p
            ).count()}

    def groups(self, qs, key, *, page_key="page", reference=False):
        groups = qs.order_by().values(key).annotate(order_count=Count("pk"),
            success=Count("pk", filter=Q(status__in=SUCCESS)), cancelled=Count("pk", filter=Q(status="cancelled")),
            units=sum_or_zero("_units"), value=sum_or_zero("_value_units"), revenue=sum_or_zero("_value_units", filter=Q(status__in=SUCCESS)),
            delivery=sum_or_zero("_delivery_units", filter=Q(status__in=SUCCESS)), reservation=sum_or_zero("_reservation_units", filter=Q(status__in=SUCCESS)))
        if reference:
            groups = groups.annotate(actor_name=Subquery(self.staff.filter(pk=OuterRef(key)).values("name")[:1]))
        total = qs.count()
        def row(raw):
            person = {"id": raw[key], "name": raw["actor_name"]} if reference and raw["actor_name"] is not None else None
            label = str(raw[key]) if raw[key] is not None else "unassigned"
            if reference and raw[key] is not None and person is None:
                label = "unavailable_staff"
            return {"key": label, "reference": person,
                "order_count": raw["order_count"], "percentage": average(Decimal(raw["order_count"]) * 100, total),
                "successful_order_count": raw["success"], "cancelled_order_count": raw["cancelled"],
                "quantity": raw["units"], "all_status_calculated_value": amount(raw["value"]), "successful_order_revenue": amount(raw["revenue"]),
                "average_successful_order_value": average(amount(raw["revenue"]), raw["success"]) if raw["success"] else ZERO,
                "successful_delivery_revenue": amount(raw["delivery"]), "successful_reservation_revenue": amount(raw["reservation"])}
        ordering = key
        if reference:
            selected = self.p.get("staff_sort", "-order_count")
            field = {"successful_order_revenue": "revenue", "name": "actor_name"}.get(selected.lstrip("-"), selected.lstrip("-"))
            ordering = (("-" if selected.startswith("-") else "") + field, key)
        return self.page(groups, row, page_key=page_key, sort=ordering)

    def trends(self, qs):
        group = self.p.get("group_by", "day")
        trunc = {"day": TruncDay, "week": TruncWeek, "month": TruncMonth}[group]("created_at", tzinfo=KABUL)
        points = qs.annotate(bucket=trunc).values("bucket").annotate(count=Count("pk"), revenue=sum_or_zero("_value_units", filter=Q(status__in=SUCCESS)))
        return {"group_by": group, **self.page(points, lambda row: {"period": row["bucket"].date(),
            "order_count": row["count"], "successful_order_revenue": amount(row["revenue"])}, page_key="trends_page", sort="bucket")}

    def summary(self):
        qs = self.order_queryset()
        if self.operation == "get_order_sales_summary":
            qs = qs.filter(status__in=SUCCESS)
            return self.sales_summary(qs)
        cross = qs.values("status", "order_type").annotate(count=Count("pk"), quantity=sum_or_zero("_units"),
            value=sum_or_zero("_value_units"), revenue=sum_or_zero("_value_units", filter=Q(status__in=SUCCESS)))
        return {**self.meta(), "totals": self.metrics(qs), "by_status": self.groups(qs, "status"),
            "status_type_groups": self.page(cross, lambda row: {"status": row["status"], "order_type": row["order_type"],
                "order_count": row["count"], "quantity": row["quantity"], "all_status_calculated_value": amount(row["value"]),
                "successful_order_revenue": amount(row["revenue"])}, page_key="status_types_page", sort=("order_type", "status")),
            "by_type": self.groups(qs, "order_type", page_key="types_page"), "trends": self.trends(qs),
            "excluded_unsafe_order_count_in_period": dated(self.raw_orders.exclude(pk__in=self.orders.values("pk")), "created_at", self.p).count()}

    def preparation(self):
        qs = self.order_queryset()
        valid = qs.filter(preparation_start__isnull=False, preparation_end__gte=F("preparation_start"))
        duration = ExpressionWrapper(F("preparation_end") - F("preparation_start"), output_field=DurationField())
        valid = valid.annotate(recorded_duration=duration)
        stats = valid.aggregate(count=Count("pk"), mean=Avg("recorded_duration"), minimum=Min("recorded_duration"), maximum=Max("recorded_duration"))
        def minutes(delta):
            if delta is None:
                return None
            return (Decimal(delta.days * 86400 + delta.seconds) / 60 + Decimal(delta.microseconds) / 60000000).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        groups = valid.values("order_type").annotate(count=Count("pk"), mean=Avg("recorded_duration"))
        trunc = {"day": TruncDay, "week": TruncWeek, "month": TruncMonth}[self.p.get("group_by", "day")]("created_at", tzinfo=KABUL)
        trends = valid.annotate(period=trunc).values("period").annotate(count=Count("pk"), mean=Avg("recorded_duration"))
        return {**self.meta(), "order_count": qs.count(), "valid_duration_count": stats["count"],
            "missing_duration_count": qs.filter(Q(preparation_start__isnull=True) | Q(preparation_end__isnull=True)).count(),
            "invalid_duration_count": qs.filter(preparation_end__lt=F("preparation_start")).count(),
            "average_minutes": minutes(stats["mean"]), "minimum_minutes": minutes(stats["minimum"]), "maximum_minutes": minutes(stats["maximum"]),
            "by_type": [{"order_type": row["order_type"], "valid_duration_count": row["count"], "average_minutes": minutes(row["mean"])} for row in groups],
            "trends": self.page(trends, lambda row: {"period": row["period"].date(), "valid_duration_count": row["count"],
                "average_minutes": minutes(row["mean"])}, page_key="trends_page", sort="period"),
            "fastest": self.page(valid, self.order_record, sort="recorded_duration"),
            "slowest": self.page(valid, self.order_record, page_key="slowest_page", sort="-recorded_duration")}

    def staff_activity(self):
        qs = self.order_queryset()
        roles = []
        for role in ("created_by", "received_by", "delivery_boy"):
            field = role + "_id"
            breakdowns = qs.values(field, "order_type", "status").annotate(count=Count("pk"), revenue=sum_or_zero("_value_units", filter=Q(status__in=SUCCESS)),
                actor_name=Subquery(self.staff.filter(pk=OuterRef(field)).values("name")[:1]))
            roles.append({"role": role, "groups": self.groups(qs, field, reference=True),
                "breakdowns": self.page(breakdowns, lambda row: {"actor": {"id": row[field], "name": row["actor_name"]} if row["actor_name"] is not None else None, "order_type": row["order_type"], "status": row["status"],
                    "order_count": row["count"], "successful_order_revenue": amount(row["revenue"])}, sort=(field,"order_type","status"))})
        return {**self.meta(), "totals": self.metrics(qs), "roles": roles}

    def line_summary(self):
        qs = self.line_queryset()
        totals = qs.aggregate(count=Count("pk"), quantity=sum_or_zero("quantity"), gross=sum_or_zero("_line_cents"))
        products = qs.annotate(product_type=Case(When(menu_item__isnull=False, then=Value("dish")), default=Value("platter")),
            product_id=Coalesce("menu_item_id", "platter_id"), product_name=Coalesce("menu_item__name", "platter__name")).values(
            "product_type", "product_id", "product_name").annotate(count=Count("pk"), quantity=sum_or_zero("quantity"), gross=sum_or_zero("_line_cents"))
        statuses = qs.values("status").annotate(count=Count("pk"), quantity=sum_or_zero("quantity"), gross=sum_or_zero("_line_cents"))
        def values(row):
            return {"line_count": row["count"], "quantity": row["quantity"], "gross_line_value": amount(row["gross"], Decimal(100))}
        return {**self.meta(), "totals": values(totals),
            "products": self.page(products, lambda row: {"product": {"id": row["product_id"], "label": row["product_name"], "product_type": row["product_type"]}, **values(row)}, sort="product_id"),
            "statuses": [{"status": row["status"], **values(row)} for row in statuses]}

    def cancellations(self):
        qs = self.order_queryset()
        lines = self.line_queryset().filter(status="cancelled")
        values = lines.aggregate(count=Count("pk"), quantity=sum_or_zero("quantity"), gross=sum_or_zero("_line_cents"))
        products = lines.annotate(product_type=Case(When(menu_item__isnull=False, then=Value("dish")), default=Value("platter")),
            product_id=Coalesce("menu_item_id", "platter_id"), product_name=Coalesce("menu_item__name", "platter__name")).values("product_type", "product_id", "product_name").annotate(count=Count("pk"), quantity=sum_or_zero("quantity"), gross=sum_or_zero("_line_cents"))
        actors = lines.values("cancelled_by_id").annotate(count=Count("pk"), quantity=sum_or_zero("quantity"),
            actor_name=Subquery(self.staff.filter(pk=OuterRef("cancelled_by_id")).values("name")[:1]))
        cancelled_orders = qs.filter(status="cancelled")
        return {**self.meta("Order.created_at; optional cancelled_date bounds narrow line cancellation events only"),
            "cancelled_order_count": cancelled_orders.count(), "cancelled_order_current_value": self.metrics(cancelled_orders)["all_status_calculated_value"],
            "cancelled_line_count": values["count"], "cancelled_quantity": values["quantity"], "cancelled_line_value": amount(values["gross"], Decimal(100)),
            "products": self.page(products, lambda row: {"product": {"id": row["product_id"], "label": row["product_name"], "product_type": row["product_type"]},
                "line_count": row["count"], "quantity": row["quantity"], "gross_line_value": amount(row["gross"], Decimal(100))}, sort="product_id"),
            "actors": self.page(actors, lambda row: {"actor": {"id": row["cancelled_by_id"], "name": row["actor_name"]} if self.can_staff and row["actor_name"] is not None else None, "line_count": row["count"], "quantity": row["quantity"]}, page_key="actors_page", sort="cancelled_by_id"),
            "by_order_type": self.groups(cancelled_orders, "order_type")}

    def delivery(self):
        result = self.summary()
        qs = self.order_queryset()
        result.update(out_for_delivery_count=qs.filter(status="out_for_delivery").count(), assigned_staff_count=qs.exclude(delivery_boy__isnull=True).values("delivery_boy_id").distinct().count(),
            missing_assignment_count=qs.filter(delivery_boy__isnull=True).count(), preparation=self.preparation())
        return result

    def reservation_queryset(self, *, dates=True):
        qs = self.reservations
        for key in ("reservation_id", "reservation_number", "reservation_type", "reservation_status"):
            if key in self.p:
                qs = qs.filter(**{("pk" if key == "reservation_id" else "status" if key == "reservation_status" else key): self.p[key]})
        if "table_id" in self.p or "table_name" in self.p:
            qs = self.filter_ref(qs, "table_id", self.tables, "table")
        for key, field in (("customer_name", "customer_name__icontains"), ("customer_phone", "phone"),
                ("guests_min", "guests__gte"), ("guests_max", "guests__lte")):
            if key in self.p:
                qs = qs.filter(**{field: self.p[key]})
        if self.p.get("search"):
            text = self.p["search"]
            condition = Q(customer_name__icontains=text) | Q(table__name__icontains=text)
            if text.isdecimal():
                condition |= Q(reservation_number=int(text))
            qs = qs.filter(condition)
        if dates:
            if self.start:
                qs = qs.filter(reservation_date__gte=self.start)
            if self.end:
                qs = qs.filter(reservation_date__lte=self.end)
        return reservation_annotations(qs).select_related("table", "created_by")

    def reservation_record(self, reservation):
        return {"reservation": self.ref(reservation, "reservation_number"), "table": self.ref(reservation.table),
            "customer_display_name": reservation.customer_name, "reservation_type": reservation.reservation_type, "status": reservation.status,
            "reservation_date": reservation.reservation_date, "start_time": reservation.start_time, "end_time": reservation.end_time,
            "duration_minutes": reservation.duration_minutes, "guests": reservation.guests, "stored_amount": reservation.amount,
            "recorded_prepayment": reservation.paid_amount, "dynamic_duration_rate_total": Decimal(reservation.total_price),
            "eligible_order_reservation_charge": Decimal(reservation.total_price) if reservation.reservation_type in ("fee", "prepaid") else ZERO,
            "displayed_reservation_balance": Decimal(reservation.total_price) - reservation.paid_amount,
            "created_by": self.actor(reservation.created_by), "created_at": reservation.created_at}

    def reservation_list(self):
        return {**self.meta("Reservation.reservation_date"), **self.page(self.reservation_queryset(), self.reservation_record, sort=self.p.get("sort", "-reservation_date"))}

    def reservation_details(self):
        reservation = self.resolve(self.reservation_queryset(), "reservation", number="reservation_number")
        return {**self.meta("Reservation.reservation_date"), "reservation": self.reservation_record(reservation),
            "phone": reservation.phone, "notes": reservation.notes,
            "linked_orders": self.page(order_annotations(self.orders.filter(reservation=reservation)).select_related(
                "table", "reservation__table", "created_by", "received_by", "delivery_boy"), self.order_record, page_key="orders_page", sort="-created_at")}

    def reservation_summary(self):
        qs = self.reservation_queryset()
        def metrics(source):
            raw = source.aggregate(count=Count("pk"), guests=sum_or_zero("guests"), stored=sum_or_zero("_stored_cents"),
                paid=sum_or_zero("_paid_cents"), dynamic=sum_or_zero("_dynamic_cents"),
                eligible=sum_or_zero("_dynamic_cents", filter=Q(reservation_type__in=("fee", "prepaid"))))
            return {"reservation_count": raw["count"], "booked_guests": raw["guests"],
                "stored_amount": amount(raw["stored"], Decimal(100)), "recorded_prepayment": amount(raw["paid"], Decimal(100)),
                "dynamic_duration_rate_total": amount(raw["dynamic"], Decimal(100)),
                "eligible_reservation_charges": amount(raw["eligible"], Decimal(100)),
                "displayed_balances": amount(raw["dynamic"] - raw["paid"], Decimal(100))}
        def grouping(key, *, page_key="page"):
            groups = qs.values(key).annotate(count=Count("pk"), guests=sum_or_zero("guests"), stored=sum_or_zero("_stored_cents"), paid=sum_or_zero("_paid_cents"),
                dynamic=sum_or_zero("_dynamic_cents"), eligible=sum_or_zero("_dynamic_cents", filter=Q(reservation_type__in=("fee", "prepaid"))))
            return self.page(groups, lambda row: {"key": str(row[key]) if row[key] is not None else "unknown", "reservation_count": row["count"],
                "booked_guests": row["guests"], "stored_amount": amount(row["stored"], Decimal(100)), "recorded_prepayment": amount(row["paid"], Decimal(100)),
                "dynamic_duration_rate_total": amount(row["dynamic"], Decimal(100)), "eligible_reservation_charges": amount(row["eligible"], Decimal(100)),
                "displayed_balances": amount(row["dynamic"] - row["paid"], Decimal(100))}, page_key=page_key, sort=key)
        result = {**self.meta("Reservation.reservation_date"), "totals": metrics(qs), "by_status": grouping("status"),
            "by_type": grouping("reservation_type", page_key="types_page"), "by_table": grouping("table_id", page_key="tables_page"),
            "by_date": grouping("reservation_date", page_key="trends_page"),
            "table_capacity_groups": self.page(qs.values("table__capacity").annotate(count=Count("pk"), guests=sum_or_zero("guests")),
                lambda row: {"capacity": row["table__capacity"], "reservation_count": row["count"], "booked_guests": row["guests"]}, page_key="capacity_page", sort="table__capacity"),
            "linked_order_count": self.orders.filter(reservation_id__in=qs.values("pk")).count(),
            "linked_orders": self.page(order_annotations(self.orders.filter(reservation_id__in=qs.values("pk"))).select_related("reservation"),
                lambda row: {"order": self.ref(row, "order_number"), "reservation": self.ref(row.reservation, "reservation_number"),
                    "status": row.status, "created_at": row.created_at, "calculated_order_total": amount(row._value_units),
                    "included_reservation_charge": amount(row._reservation_cents, Decimal(100))}, page_key="orders_page", sort="-created_at")}
        # The booking's actual scheduled timestamp supplies the hour, not created_at.
        hours = qs.annotate(hour=ExtractHour("start_time", tzinfo=KABUL)).values("hour").annotate(count=Count("pk"), guests=sum_or_zero("guests"))
        result["by_start_hour"] = self.page(hours, lambda row: {"hour": row["hour"], "reservation_count": row["count"], "booked_guests": row["guests"]}, page_key="hours_page", sort="hour")
        return result

    def table_queryset(self):
        qs = self.tables
        for key, field in (("table_id", "pk"), ("table_name", "name__icontains"), ("table_status", "status"),
                ("capacity_min", "capacity__gte"), ("capacity_max", "capacity__lte"), ("hourly_price_min", "price_per_hour__gte"), ("hourly_price_max", "price_per_hour__lte")):
            if key in self.p:
                qs = qs.filter(**{field: self.p[key]})
        return qs

    def table_page_queryset(self, qs):
        now = timezone.now()
        reservations = self.reservations.annotate(end=scheduled_end())
        current = reservations.filter(duration_minutes__gt=0, end__gte=now).filter(Q(status="arrived") | Q(status="reserved", start_time__lte=now)).annotate(
            priority=Case(When(status="arrived", then=Value(0)), default=Value(1))).order_by("priority", "-start_time", "pk")[:1]
        upcoming = reservations.filter(status="reserved", start_time__gt=now).order_by("start_time", "pk")[:1]
        orders = order_annotations(self.orders.filter(status__in=("pending", "in_progress", "ready", "served"))).select_related(
            "table", "reservation__table", "created_by", "received_by", "delivery_boy").order_by("-created_at", "-pk")[:1]
        return qs.prefetch_related(Prefetch("reservations", queryset=current, to_attr="_current"),
            Prefetch("reservations", queryset=upcoming, to_attr="_upcoming"), Prefetch("orders", queryset=orders, to_attr="_active"))

    def table_record(self, table):
        from .seriailizers import TablePanelSerializer
        table.prefetched_panel_reservations = sorted(table._current + table._upcoming, key=lambda row: row.start_time)
        serializer = TablePanelSerializer()
        current = serializer.get_current_reservation(table)
        upcoming = serializer.get_upcoming_reservation(table)
        return {"table": self.ref(table), "capacity": table.capacity, "hourly_price": table.price_per_hour,
            "allow_free_reservation": table.allow_free_reservation, "stored_status": table.status,
            "effective_status": "reserved" if current else table.status,
            "current_order": self.order_record(table._active[0]) if table._active else None,
            "current_reservation": {"id": current["id"], "label": str(current["id"])} if current and self.can_reservation else None,
            "next_reservation": {"id": upcoming["id"], "label": str(upcoming["id"])} if upcoming and self.can_reservation else None,
            "reservation_details_accessible": self.can_reservation, "note": table.note}

    def table_list(self):
        return {**self.meta("Current table configuration/state; no activity-date filter"),
            **self.page(self.table_page_queryset(self.table_queryset()), self.table_record, sort=self.p.get("sort", "name"))}

    def table_details(self):
        table = self.resolve(self.table_page_queryset(self.table_queryset()), "table")
        return {**self.meta("Current table configuration/state; no activity-date filter"), "table": self.table_record(table)}

    def tables_summary(self):
        now = timezone.now()
        end = scheduled_end()
        active = self.reservations.filter(table_id=OuterRef("pk"), duration_minutes__gt=0).annotate(end=end).filter(end__gte=now).filter(Q(status="arrived") | Q(status="reserved", start_time__lte=now))
        qs = self.table_queryset().annotate(currently_reserved=Exists(active))
        stats = qs.aggregate(count=Count("pk"), seats=sum_or_zero("capacity"), reserved=Count("pk", filter=Q(currently_reserved=True)))
        groups = qs.values("status", "capacity").annotate(count=Count("pk"), seats=sum_or_zero("capacity"), reserved=Count("pk", filter=Q(currently_reserved=True)))
        return {**self.meta("Current stored table states and effective reservation precedence; seats are configured, not occupied guests"),
            "table_count": stats["count"], "configured_seats": stats["seats"], "effectively_reserved_count": stats["reserved"],
            "stored_status_counts": [{"status": key, "count": qs.filter(status=key).count()} for key, _ in Table.STATUS_CHOICES],
            "capacity_status_groups": self.page(groups, lambda row: {"stored_status": row["status"], "capacity": row["capacity"], "table_count": row["count"], "configured_seats": row["seats"], "effectively_reserved_count": row["reserved"]}, sort=("status", "capacity"))}

    def schedule(self):
        qs = self.reservation_queryset()
        end = scheduled_end()
        overlaps = self.reservations.filter(table_id=OuterRef("table_id"), reservation_date=OuterRef("reservation_date"), duration_minutes__gt=0,
            status__in=("reserved", "arrived"), start_time__lt=OuterRef("_end")).exclude(pk=OuterRef("pk")).annotate(_end=end).filter(_end__gt=OuterRef("start_time"))
        qs = qs.annotate(_end=end, has_active_overlap=Case(When(duration_minutes__gt=0, then=Exists(overlaps)), default=Value(False), output_field=BooleanField()))
        return {**self.meta("Reservation.reservation_date; overlaps compare scheduled intervals of reserved/arrived bookings"),
            **self.page(qs, lambda row: {"reservation": self.reservation_record(row), "has_active_overlap": row.has_active_overlap}, sort="start_time")}

    def request_queryset(self, *, dates=True):
        qs = DiscountRequest.objects.filter(order_id__in=self.orders.values("pk"))
        for key, field in (("request_id", "pk"), ("order_id", "order_id"), ("order_number", "order__order_number"),
                ("request_status", "status"), ("discount_percent_min", "discount_percent__gte"), ("discount_percent_max", "discount_percent__lte")):
            if key in self.p:
                qs = qs.filter(**{field: self.p[key]})
        for role in ("requested_by", "approved_by"):
            if role + "_id" in self.p or role + "_name" in self.p:
                if not self.can_staff:
                    raise OrdersQueryError("PERMISSION_DENIED")
                qs = self.filter_ref(qs, role + "_id", self.staff, role)
        if dates:
            qs = dated(qs, "created_at", self.p)
        # Fetch bounded parent orders with SQL line sums, not every line of every
        # requested order. Existing preview methods consume the aggregate adapter.
        return qs.select_related("requested_by", "approved_by").prefetch_related(
            Prefetch("order", queryset=order_annotations(self.orders).select_related("reservation__table")))

    def request_record(self, request):
        from .seriailizers import DiscountRequestSerializer
        from reports.services.orders import OrderReportService
        serializer = DiscountRequestSerializer()
        order = request.order
        active = amount(order._item_cents, Decimal(100))
        cancelled = amount(order._all_item_cents - order._item_cents, Decimal(100))
        items = (SimpleNamespace(status="ready", get_subtotal=lambda: active),
            SimpleNamespace(status="cancelled", get_subtotal=lambda: cancelled))
        adapter = SimpleNamespace(items=SimpleNamespace(all=lambda: items), _prefetched_objects_cache={"items": items},
            reservation=order.reservation, order_type=order.order_type, delivery_fee=order.delivery_fee, discount_percent=order.discount_percent)
        preview = SimpleNamespace(order=adapter, discount_percent=request.discount_percent)
        original = Decimal(serializer.get_original_total(preview))
        final = Decimal(serializer.get_final_total(preview))
        return {"id": request.pk, "order": self.ref(request.order, "order_number"), "requested_percent": request.discount_percent,
            "reason": request.reason, "status": request.status, "requested_by": self.actor(request.requested_by),
            "reviewed_by": self.actor(request.approved_by), "created_at": request.created_at, "decision_at": request.approved_at,
            "current_preview_original": original, "current_preview_discount": original - final, "current_preview_final": final,
            "actual_current_order_total": OrderReportService._order_total(adapter)}

    def request_list(self):
        return {**self.meta("DiscountRequest.created_at; decision_at is separate"),
            **self.page(self.request_queryset(), self.request_record, sort=self.p.get("sort", "-created_at"))}

    def request_details(self):
        request = self.resolve(self.request_queryset(), "request")
        return {**self.meta("DiscountRequest.created_at"), "request": self.request_record(request)}

    def requests_summary(self):
        qs = self.request_queryset().prefetch_related(None)
        def group(key, page_key="page"):
            rows = qs.values(key).annotate(count=Count("pk"))
            actors = key in ("requested_by_id", "approved_by_id")
            if actors:
                rows = rows.annotate(actor_name=Subquery(self.staff.filter(pk=OuterRef(key)).values("name")[:1]))
            def record(row):
                label = str(row[key]) if row[key] is not None else "unassigned"
                if actors and row[key] is not None and row["actor_name"] is None:
                    label = "unavailable_staff"
                return {"key": label, "request_count": row["count"]}
            return self.page(rows, record, page_key=page_key, sort=key)
        trunc = {"day": TruncDay, "week": TruncWeek, "month": TruncMonth}[self.p.get("group_by", "day")]("created_at", tzinfo=KABUL)
        trends = qs.annotate(period=trunc).values("period").annotate(count=Count("pk"))
        return {**self.meta("DiscountRequest.created_at; counts are requests, not orders"), "request_count": qs.count(),
            "distinct_order_count": qs.values("order_id").distinct().count(),
            "by_status": [{"status": key, "count": qs.filter(status=key).count()} for key, _ in DiscountRequest.STATUS_CHOICES],
            "by_percentage": group("discount_percent"), "by_requester": group("requested_by_id", "requesters_page") if self.can_staff else self.empty_page(),
            "by_reviewer": group("approved_by_id", "reviewers_page") if self.can_staff else self.empty_page(),
            "trends": self.page(trends, lambda row: {"period": row["period"].date(), "request_count": row["count"]}, page_key="trends_page", sort="period")}

    def card_queryset(self):
        qs = self.cards
        for key, field in (("discount_card_id", "pk"), ("discount_card_name", "card_name__icontains"), ("card_status", "status"),
                ("customer_name", "customer_name__icontains"), ("customer_phone", "customer_phone"),
                ("discount_percent_min", "discount_percentage__gte"), ("discount_percent_max", "discount_percentage__lte")):
            if key in self.p:
                qs = qs.filter(**{field: self.p[key]})
        today = timezone.now().date()  # Existing application deliberately uses UTC Today.
        if "past_validity" in self.p:
            qs = qs.filter(valid_until__lt=today) if self.p["past_validity"] else qs.filter(valid_until__gte=today)
        if self.p.get("usage_state") == "unlimited":
            qs = qs.filter(usage_limit__isnull=True)
        elif self.p.get("usage_state") == "exhausted":
            qs = qs.filter(usage_limit__isnull=False, used_count__gte=F("usage_limit"))
        elif self.p.get("usage_state") == "remaining":
            qs = qs.filter(usage_limit__isnull=False, used_count__lt=F("usage_limit"))
        linked = self.orders.filter(discount_card_id=OuterRef("pk")).order_by().values("discount_card_id").annotate(count=Count("pk"))
        return qs.annotate(linked_count=Coalesce(Subquery(linked.values("count")[:1]), Value(0)))

    def card_record(self, card):
        today = timezone.now().date()
        exhausted = card.usage_limit is not None and card.used_count >= card.usage_limit
        reasons = []
        if card.status != "active":
            reasons.append("Stored card status is not active.")
        if card.valid_until < today:
            reasons.append("Past valid_until under the application's UTC Today check.")
        if exhausted:
            reasons.append("Usage limit exhausted; zero permits no applications.")
        return {"card": {"id": card.pk, "label": card.card_name}, "discount_percentage": card.discount_percentage,
            "stored_status": card.status, "valid_from": card.valid_from, "valid_until": card.valid_until,
            "validity_checked_on_utc_date": today, "valid_from_enforced_by_application": False,
            "past_validity": card.valid_until < today, "usage_limit": card.usage_limit, "used_count": card.used_count,
            "remaining_uses": max(card.usage_limit - card.used_count, 0) if card.usage_limit is not None else None,
            "unlimited_usage": card.usage_limit is None, "ui_displays_unlimited": not card.usage_limit, "usage_exhausted": exhausted,
            "minimum_order_amount": card.minimum_order_amount, "currently_linked_order_count": card.linked_count,
            "configuration_preconditions_pass": not reasons, "eligibility_reasons": reasons,
            "requires_order_and_exact_registered_phone_check": True}

    def card_list(self):
        return {**self.meta("Current discount card state, not application history; expiry uses the source application's UTC Today"),
            **self.page(self.card_queryset(), self.card_record, sort=self.p.get("sort", "card_name"))}

    def card_details(self):
        card = self.resolve(self.card_queryset(), "discount_card", name_field="card_name")
        order = self.resolve(order_annotations(self.orders), "order", number="order_number", required=False)
        return {**self.meta("Current discount card configuration/eligibility; valid_from is displayed but not enforced by application"),
            "card": self.card_record(card), "notes": card.notes,
            "card_number": card.card_number if self.p.get("include_sensitive") else None,
            "customer_name": card.customer_name if self.p.get("include_sensitive") else None,
            "customer_phone": card.customer_phone if self.p.get("include_sensitive") else None,
            "order_checks": None if order is None else {"order": self.ref(order, "order_number"), "current_total": amount(order._value_units),
                "minimum_met": amount(order._value_units) >= card.minimum_order_amount, "order_finalized": order.status in FINALIZED_ORDER_STATUSES,
                "order_already_discounted": order.discount_percent > 0,
                "exact_phone_matches": self.p["customer_phone"] == card.customer_phone if "customer_phone" in self.p else None}}

    def cards_summary(self):
        qs = self.card_queryset()
        today = timezone.now().date()
        totals = qs.aggregate(count=Count("pk"), used=sum_or_zero("used_count"), expired=Count("pk", filter=Q(valid_until__lt=today)),
            exhausted=Count("pk", filter=Q(usage_limit__isnull=False, used_count__gte=F("usage_limit"))), unlimited=Count("pk", filter=Q(usage_limit__isnull=True)),
            zero_limit=Count("pk", filter=Q(usage_limit=0)))
        distribution = qs.values("discount_percentage").annotate(count=Count("pk"), used=sum_or_zero("used_count"))
        return {**self.meta("Current card configuration/recorded application counters, not successful-order counts"),
            "card_count": totals["count"], "recorded_uses": totals["used"], "past_validity_count": totals["expired"],
            "exhausted_count": totals["exhausted"], "unlimited_count": totals["unlimited"], "zero_limit_count": totals["zero_limit"],
            "stored_status_counts": [{"status": key, "count": qs.filter(status=key).count()} for key, _ in DiscountCard.STATUS_CHOICES],
            "by_percentage": self.page(distribution, lambda row: {"percentage": row["discount_percentage"], "card_count": row["count"], "recorded_uses": row["used"]}, sort="discount_percentage")}

    def discounts_summary(self):
        qs = self.order_queryset().filter(discount_percent__gt=0)
        result = self.summary()
        result.update(discounted_order_count=qs.count(), discounted_successful_order_count=qs.filter(status__in=SUCCESS).count(),
            total_applied_discount=self.metrics(qs)["calculated_discount"], successful_applied_discount=self.metrics(qs)["successful_discount"],
            average_applied_percentage=qs.aggregate(value=Avg("discount_percent"))["value"],
            card_linked_order_count=qs.filter(discount_card__isnull=False).count() if self.can_card else None,
            matching_approved_request_order_count=qs.filter(Exists(DiscountRequest.objects.filter(order_id=OuterRef("pk"), status="approved",
                discount_percent=OuterRef("discount_percent")))).count() if self.can_request else None)
        result["limitations"].append("Current card links and matching approved requests are associations, not proof of the historical source of the applied discount.")
        return result
