"""Read-only menu reporting selectors with freshly authorized tenant/branch scope.

The application models/services own pricing, costing, availability and routing.
These selectors never recalculate/write stored availability or initialize stock.
"""
from collections import Counter
from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.db.models import Q
from django.utils import timezone
from knowledge.access import resolve_principal
from knowledge.errors import GatewayError
from inventory.models import Ingredient, MenuItemIngredient
from inventory.services import get_effective_cost_per_unit, get_effective_quantity
from .models import Category, MenuItem, Platter, PlatterItem, Production, Review, Station

KABUL = ZoneInfo("Asia/Kabul")
ZERO = Decimal("0")


def menu_json_values(value):
    """Preserve Decimal scale, including 0.00, without altering Inventory tools."""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return value.astimezone(KABUL).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: menu_json_values(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [menu_json_values(item) for item in value]
    return value


class MenuQueryError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def policies_allow(user, policies):
    request = SimpleNamespace(user=user, method="GET", query_params={}, GET={})
    if not policies:
        return False
    for policy in policies:
        view = policy()
        view.request, view.args, view.kwargs = request, (), {}
        if not all(p.has_permission(request, view) for p in view.get_permissions()):
            return False
    return True


def menu_operation_views(operation):
    from . import views as m
    from inventory import views as i
    from reports.views import generate_report
    dishes = (m.menu_item_list_create_view.cls,)
    platters = (m.platter_list_create_view.cls,)
    recipes = (i.MenuItemIngredientListCreateView,)
    cost = dishes + recipes + (i.IngredientListCreateView,)
    return {
        "list_menu_categories": (m.category_list_create.cls,),
        "get_menu_category_details": (m.CategoryRetrieveDestroyView,),
        "list_menu_items": dishes, "get_menu_item_details": (m.MenuItemRetrieveUpdateDestroyView,),
        "list_platters": platters, "get_platter_details": (m.PlatterRetrieveUpdateDestroyView,),
        "list_menu_item_recipes": dishes + recipes,
        "list_platter_components": platters,
        "list_kitchen_stations": (m.station_list_create.cls,),
        "get_kitchen_station_details": (m.StationRetrieveUpdateDestroyView,),
        "get_menu_availability": dishes + platters,
        "get_menu_cost_estimates": cost + platters,
        "get_menu_catalog_summary": dishes + platters,
        "get_menu_item_summary": (m.MenuItemRetrieveUpdateDestroyView,),
        "get_platter_summary": (m.PlatterRetrieveUpdateDestroyView,),
        "get_menu_category_summary": dishes + platters,
        "get_kitchen_station_summary": (m.station_list_create.cls,) + dishes + platters,
        "get_menu_availability_summary": dishes + platters,
        "get_menu_cost_summary": cost + platters,
        "get_recipe_coverage_summary": dishes + recipes,
        "list_production_batches": (m.production_list_create.cls,),
        "get_production_details": (m.production_detail.cls,),
        "get_production_summary": (m.production_list_create.cls,),
        # Check these independently, never infer access from CanReadOrManageMenu.
        "list_customer_reviews": (m.review_list_create.cls,),
        "get_customer_reviews_summary": (m.review_list_create.cls,),
        "list_menu_product_sales": (generate_report.cls,),
        "get_menu_sales_summary": (generate_report.cls,),
        "get_menu_product_sales_summary": (generate_report.cls,),
        "get_menu_category_sales_summary": (generate_report.cls,),
    }.get(operation, ())


def authorize_menu(principal, operation):
    try:
        user = get_user_model().objects.select_related(
            "staff_profile__restaurant__subscription", "staff_profile__active_branch"
        ).get(pk=principal.user_id)
        if not principal.staff_id or resolve_principal(user).binding != principal.binding:
            raise MenuQueryError("PERMISSION_DENIED")
    except (get_user_model().DoesNotExist, GatewayError, ValueError):
        raise MenuQueryError("PERMISSION_DENIED") from None
    if not policies_allow(user, menu_operation_views(operation)):
        raise MenuQueryError("PERMISSION_DENIED")
    return user


def activity_dates(parameters):
    try:
        parsed = {key: date.fromisoformat(parameters[key]) for key in ("date", "date_from", "date_to") if key in parameters}
        if "date" in parsed and ("date_from" in parsed or "date_to" in parsed):
            raise ValueError
        start = parsed.get("date", parsed.get("date_from"))
        end = parsed.get("date", parsed.get("date_to"))
        if start and end and start > end:
            raise ValueError
        return start, end
    except (ValueError, TypeError):
        raise MenuQueryError("INVALID_PARAMETERS") from None


def dated(queryset, field, parameters):
    start, end = activity_dates(parameters)
    if start:
        queryset = queryset.filter(**{field + "__gte": datetime.combine(start, time.min, KABUL)})
    if end:
        if end == date.max:
            queryset = queryset.filter(**{field + "__lte": datetime.combine(end, time.max, KABUL)})
        else:
            queryset = queryset.filter(**{field + "__lt": datetime.combine(end + timedelta(days=1), time.min, KABUL)})
    return queryset


def named(queryset, text, prefix="", *, exact=False):
    suffix = "iexact" if exact else "icontains"
    fields = {field.name for field in queryset.model._meta.get_fields()}
    condition = Q()
    for field in ("name", "name_dari", "name_pashto"):
        if prefix or field in fields:
            condition |= Q(**{prefix + field + "__" + suffix: text})
    return queryset.filter(condition)


def reference(obj):
    return {"id": obj.pk, "name": obj.name, "name_dari": getattr(obj, "name_dari", None), "name_pashto": getattr(obj, "name_pashto", None)}


def paginate_rows(rows, p, *, page_key="page"):
    number, size = p.get(page_key, p.get("page", 1)), p.get("page_size", 15)
    count = len(rows)
    return {"results": rows[(number - 1) * size:number * size],
        "pagination": {"page": number, "page_size": size, "total": count, "has_more": number * size < count}}


def scoped(queryset, restaurant_id, branch_id):
    return queryset.filter(restaurant_id=restaurant_id).filter(Q(branch_id=branch_id) | Q(branch__isnull=True))


class MenuQueries:
    def __init__(self, *, principal, operation, parameters):
        self.user = authorize_menu(principal, operation)
        self.principal, self.p, self.operation = principal, dict(parameters), operation
        self.restaurant_id, self.branch_id = int(principal.restaurant_id), int(principal.branch_id)
        self.branch = self.user.staff_profile.active_branch
        self.restaurant = self.user.staff_profile.restaurant
        self.start, self.end = activity_dates(self.p)
        if (self.start or self.end) and operation not in {"list_customer_reviews", "get_customer_reviews_summary",
                "list_menu_product_sales", "get_menu_sales_summary", "get_menu_product_sales_summary", "get_menu_category_sales_summary"}:
            raise MenuQueryError("INVALID_PARAMETERS")
        self.categories = scoped(Category.objects.all(), self.restaurant_id, self.branch_id)
        self.stations = scoped(Station.objects.all(), self.restaurant_id, self.branch_id)
        self.dishes = scoped(MenuItem.objects.all(), self.restaurant_id, self.branch_id)
        self.platters = scoped(Platter.objects.all(), self.restaurant_id, self.branch_id)
        self.ingredients = scoped(Ingredient.objects.all(), self.restaurant_id, self.branch_id)
        self.recipes = MenuItemIngredient.objects.filter(menu_item_id__in=self.dishes.values("pk"),
            ingredient_id__in=self.ingredients.values("pk")).select_related("menu_item", "ingredient")
        self.components = PlatterItem.objects.filter(platter_id__in=self.platters.values("pk"),
            menu_item_id__in=self.dishes.values("pk")).select_related("platter", "menu_item")
        self.productions = Production.objects.filter(restaurant_id=self.restaurant_id, branch_id=self.branch_id,
            menu_item_id__in=self.dishes.values("pk")).select_related("menu_item", "created_by")
        from inventory import views as i
        from users.views import staffApi
        self.can_recipe = policies_allow(self.user, (i.MenuItemIngredientListCreateView,))
        self.can_stock = policies_allow(self.user, (i.IngredientListCreateView,))
        self.can_cost = self.can_recipe and self.can_stock
        self.can_actor = policies_allow(self.user, (staffApi.cls,))
        self.can_production = policies_allow(self.user, menu_operation_views("get_production_details"))
        self._costs, self._states, self._routing = {}, {}, {}
        self._category_ids = set(self.categories.values_list("pk", flat=True))
        self._station_ids = set(self.stations.values_list("pk", flat=True))

    def meta(self, basis="Current menu configuration/prices and application availability from stored stock flags and branch production; no availability recalculation and no historical sales."):
        kind = self.p.get("product_type")
        if kind in ("dish", "platter"):
            excluded = "platters" if kind == "dish" else "dishes"
            basis += f" This population contains only {kind} products; {excluded} are excluded by the filter, not established absent."
        return {"scope": "trusted_active_branch", "configuration_scope": "active_branch_and_restaurant_wide",
            "currency": "AFN", "as_of": timezone.now(), "timezone": "Asia/Kabul", "basis": basis,
            "period": {"from": self.start, "to": self.end}, "limitations": []}

    def choose(self, queryset, kind, p=None, *, required=True):
        p = self.p if p is None else p
        identity, name = p.get(kind + "_id"), p.get(kind + "_name")
        if not identity and not name:
            if required:
                raise MenuQueryError("INVALID_PARAMETERS")
            return None
        if identity:
            queryset = queryset.filter(pk=identity)
        if name:
            exact = named(queryset, name, exact=True)
            queryset = exact if exact.exists() else named(queryset, name)
        rows = list(queryset.order_by("pk")[:2])
        if len(rows) > 1:
            raise MenuQueryError("AMBIGUOUS_RECORD")
        if not rows:
            raise MenuQueryError("RECORD_NOT_AVAILABLE")
        self.require_object(rows[0])
        return rows[0]

    def require_object(self, record):
        request = SimpleNamespace(user=self.user, method="GET", query_params={}, GET={})
        for policy in menu_operation_views(self.operation):
            view = policy()
            view.request, view.args, view.kwargs = request, (), {}
            if not all(p.has_object_permission(request, view, record) for p in view.get_permissions()):
                raise MenuQueryError("PERMISSION_DENIED")

    def filter_named(self, queryset, kind, p):
        if kind + "_id" in p:
            queryset = queryset.filter(pk=p[kind + "_id"])
        if kind + "_name" in p:
            queryset = named(queryset, p[kind + "_name"])
        return queryset

    def product_queryset(self, product_type, p=None):
        p = self.p if p is None else p
        qs = self.dishes if product_type == "dish" else self.platters
        key = "menu_item" if product_type == "dish" else "platter"
        qs = self.filter_named(qs, key, p)
        qs = self.filter_named(qs, "product", p)
        if p.get("search"):
            qs = named(qs, p["search"])
        if "category_id" in p or "category_name" in p:
            categories = self.filter_named(self.categories, "category", p)
            qs = qs.filter(category_id__in=categories.values("pk"))
        if "station_id" in p or "station_name" in p:
            stations = self.filter_named(self.stations, "station", p)
            qs = qs.filter(station_id__in=stations.values("pk"))
        if "manual_available" in p:
            qs = qs.filter(is_manually_available=p["manual_available"])
        if "stock_available" in p:
            qs = qs.filter(is_available=p["stock_available"])
        if "price_min" in p:
            qs = qs.filter(price__gte=Decimal(p["price_min"]))
        if "price_max" in p:
            qs = qs.filter(price__lte=Decimal(p["price_max"]))
        if "price_min" in p and "price_max" in p and Decimal(p["price_min"]) > Decimal(p["price_max"]):
            raise MenuQueryError("INVALID_PARAMETERS")
        if product_type == "dish":
            if "uses_daily_production" in p:
                qs = qs.filter(uses_daily_production=p["uses_daily_production"])
            if "ingredient_id" in p or "ingredient_name" in p or "has_recipe" in p:
                if not self.can_recipe:
                    raise MenuQueryError("PERMISSION_DENIED")
                recipes = self.recipes
                if "ingredient_id" in p or "ingredient_name" in p:
                    ingredients = self.filter_named(self.ingredients, "ingredient", p)
                    recipes = recipes.filter(ingredient_id__in=ingredients.values("pk"))
                    qs = qs.filter(pk__in=recipes.values("menu_item_id"))
                if "has_recipe" in p:
                    configured = MenuItemIngredient.objects.filter(menu_item_id__in=self.dishes.values("pk")).values("menu_item_id")
                    qs = qs.filter(pk__in=configured) if p["has_recipe"] else qs.exclude(pk__in=configured)
        elif p.get("uses_daily_production"):
            qs = qs.none()
        return qs.select_related("category", "station").order_by("pk")

    def products(self, p=None):
        p = self.p if p is None else p
        rows = []
        for kind in ("dish", "platter"):
            if p.get("product_type") and p["product_type"] != kind:
                continue
            for product in self.product_queryset(kind, p):
                row = self.product_record(product, kind)
                if "selling_available" not in p or row["selling_available"] == p["selling_available"]:
                    rows.append((product, kind, row))
        return rows

    def state(self, product, kind):
        key = (kind, product.pk)
        if key in self._states:
            return self._states[key]
        batch = product.get_production(branch=self.branch) if kind == "dish" and product.uses_daily_production else None
        if batch and batch.restaurant_id != self.restaurant_id:
            raise MenuQueryError("RECORD_NOT_AVAILABLE")
        # Authoritative read methods; do not call stock/availability write helpers.
        available = product.is_available_for_branch(self.branch)
        manual = product.get_effective_manual_availability(self.branch)
        stock = product.get_effective_stock_availability(self.branch)
        reason = "available" if available else "manual_hidden" if not manual else (
            "production_no_batch" if kind == "dish" and product.uses_daily_production and batch is None else
            "production_sold_out" if kind == "dish" and product.uses_daily_production else
            "stock_unavailable" if not stock else "other_unavailable")
        self._states[key] = (available, manual, stock, reason, batch)
        return self._states[key]

    def routing(self, product, kind):
        from orders.seriailizers import get_order_item_station
        if product.station_id and product.station_id not in self._station_ids:
            return None, None, False, "Assigned station is outside the authorized configuration; routing is unknown."
        assigned = product.station if product.station_id else None
        proxy = SimpleNamespace(target_station=assigned, menu_item=product if kind == "dish" else None,
            platter=product if kind == "platter" else None,
            order=SimpleNamespace(restaurant_id=self.restaurant_id, branch_id=self.branch_id))
        effective = get_order_item_station(SimpleNamespace(context=self._routing), proxy)
        return assigned, effective, bool(not assigned and effective), None if effective else "No applicable active default station."

    def product_record(self, product, kind):
        available, manual, stock, reason, batch = self.state(product, kind)
        assigned, effective, fallback, routing_warning = self.routing(product, kind)
        warnings = []
        if product.category_id and product.category_id not in self._category_ids:
            warnings.append("The category reference is outside the authorized configuration and is withheld.")
        return {**reference(product), "product_type": kind,
            "description": product.description, "description_dari": product.description_dari,
            "description_pashto": product.description_pashto,
            "price": product.get_effective_price(self.branch),
            "category": reference(product.category) if product.category_id in self._category_ids else None,
            "assigned_station": reference(assigned) if assigned else None,
            "effective_station": reference(effective) if effective else None,
            "uses_fallback_routing": fallback, "routing_warning": routing_warning,
            "manual_available": bool(manual), "stock_available": bool(stock),
            "selling_available": bool(available), "availability_reason": reason,
            "uses_daily_production": bool(kind == "dish" and product.uses_daily_production),
            "prepared_remaining": batch.quantity_remaining if batch else None,
            "component_count": self.components.filter(platter=product).count() if kind == "platter" else 0,
            "configuration_scope": "shared" if product.branch_id is None else "active_branch",
            "display_order": product.display_order, "warnings": warnings}

    def sort_products(self, rows, p=None):
        p = self.p if p is None else p
        ordering = p.get("sort", "name")
        field = ordering.lstrip("-")
        def key(row):
            value = row[field]
            return (value.casefold() if isinstance(value, str) else value, row["product_type"], row["id"])
        return sorted(rows, key=key, reverse=ordering.startswith("-"))

    def list_products(self, kind):
        rows = [row for _, _, row in self.products({**self.p, "product_type": kind})]
        return {**self.meta(), **paginate_rows(self.sort_products(rows), self.p)}

    def recipe_record(self, recipe):
        ingredient = recipe.ingredient
        cost = get_effective_cost_per_unit(ingredient, self.branch) if self.can_stock else None
        quantity = get_effective_quantity(ingredient, self.branch) if self.can_stock else None
        return {"id": recipe.pk, "menu_item": reference(recipe.menu_item), "ingredient": reference(ingredient),
            "unit": ingredient.unit, "quantity_required": recipe.quantity_required,
            "current_unit_cost": cost, "estimated_cost_contribution": recipe.quantity_required * cost if cost is not None else None,
            "current_quantity_available": quantity,
            "one_portion_shortage": max(recipe.quantity_required - quantity, ZERO) if quantity is not None else None,
            "cost_information_accessible": self.can_stock}

    def recipe_rows(self, dish):
        return [self.recipe_record(r) for r in self.recipes.filter(menu_item=dish).order_by("pk")]

    def cost(self, product, kind):
        key = (kind, product.pk)
        if key in self._costs:
            return self._costs[key]
        warnings, value, complete = [], None, False
        if not self.can_cost:
            warnings.append("Recipe/cost access is unavailable; no cost or margin is inferred.")
        elif kind == "dish":
            recipes = list(self.recipes.filter(menu_item=product))
            unsafe = MenuItemIngredient.objects.filter(menu_item=product).exclude(ingredient_id__in=self.ingredients.values("pk")).exists()
            if unsafe:
                warnings.append("Recipe contains inaccessible references; cost is withheld instead of using another branch's ingredient.")
            else:
                value = product.get_cost_per_unit(branch=self.branch)
                complete = bool(recipes)
                if not recipes:
                    warnings.append("No recipe: the application's zero recipe cost is incomplete, not evidence of a free product.")
                if any(get_effective_cost_per_unit(r.ingredient, self.branch) <= ZERO for r in recipes):
                    complete = False
                    warnings.append("Zero/negative ingredient costs need verification; margin is withheld.")
                if any(r.ingredient.branch_id is None for r in recipes):
                    warnings.append("Shared ingredient costs use the value saved on the ingredient definition; branch stock overrides are not applied by the current Menu calculation.")
        else:
            parts = list(self.components.filter(platter=product))
            unsafe = PlatterItem.objects.filter(platter=product).exclude(menu_item_id__in=self.dishes.values("pk")).exists()
            costs = [self.cost(part.menu_item, "dish") for part in parts]
            if unsafe or any(c["estimated_unit_cost"] is None for c in costs):
                warnings.append("One or more component costs are inaccessible; platter cost is withheld.")
            else:
                from .serializers import PlatterSerializer
                value = Decimal(PlatterSerializer(context={"branch": self.branch}).get_total_cost(product))
                complete = bool(parts) and all(c["cost_complete"] for c in costs) and all(p.quantity > ZERO for p in parts)
                if not complete:
                    warnings.append("Empty platter, incomplete component recipe/cost, or nonpositive component quantity; margin is withheld.")
                for c in costs:
                    warnings.extend(c["warnings"])
        price = product.get_effective_price(self.branch)
        profit = price - value if complete else None
        margin = (profit / price * 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if complete and price > ZERO else None
        result = {"selling_price": price, "estimated_unit_cost": value, "estimated_unit_profit": profit,
            "estimated_margin_percent": margin, "cost_complete": complete, "warnings": list(dict.fromkeys(warnings))}
        self._costs[key] = result
        return result

    def component_record(self, part):
        cost = self.cost(part.menu_item, "dish")
        return {"id": part.pk, "platter": reference(part.platter), "menu_item": reference(part.menu_item),
            "quantity": part.quantity, "dish_selling_price": part.menu_item.get_effective_price(self.branch),
            "estimated_cost_contribution": cost["estimated_unit_cost"] * part.quantity if cost["estimated_unit_cost"] is not None else None,
            "cost_complete": cost["cost_complete"]}

    def component_rows(self, platter):
        return [self.component_record(p) for p in self.components.filter(platter=platter).order_by("pk")]

    def profile(self, kind):
        product = self.choose(self.dishes if kind == "dish" else self.platters, "menu_item" if kind == "dish" else "platter")
        return {**self.meta(), "profile": self.profile_record(product, kind)}

    def profile_record(self, product, kind):
        recipes = self.recipe_rows(product) if kind == "dish" and self.can_recipe else []
        components = self.component_rows(product) if kind == "platter" else []
        containers = [reference(p.platter) for p in self.components.filter(menu_item=product).order_by("pk")] if kind == "dish" else []
        problems = []
        if kind == "dish":
            problems = [r for r in recipes if r["one_portion_shortage"] is not None and r["one_portion_shortage"] > ZERO]
        else:
            problems = [self.product_record(p.menu_item, "dish") for p in self.components.filter(platter=product)
                if not self.state(p.menu_item, "dish")[0]]
        record = self.product_record(product, kind)
        if kind == "dish" and product.uses_daily_production:
            record["warnings"].append("Recipe stock describes new preparation; it does not determine availability of portions already prepared.")
        elif kind == "dish" and self.can_recipe and self.can_stock and record["selling_available"] and (not recipes or problems):
            record["warnings"].append("Stored selling availability may be stale: the current recipe is missing or has a one-portion shortage. No flag was changed.")
        elif kind == "platter" and record["selling_available"] and (not components or problems):
            record["warnings"].append("Stored platter availability may be stale: components are missing or currently unavailable. No flag was changed.")
        return {"product": record, "cost": self.cost(product, kind),
            "recipes_accessible": self.can_recipe,
            "recipes": paginate_rows(recipes, self.p, page_key="recipes_page"),
            "components": paginate_rows(components, self.p, page_key="components_page"),
            "containing_platters": paginate_rows(containers, self.p, page_key="platters_page"),
            "ingredient_shortages": paginate_rows(problems if kind == "dish" else [], self.p, page_key="problems_page"),
            "unavailable_components": paginate_rows(problems if kind == "platter" else [], self.p, page_key="problems_page"),
            "production_accessible": self.can_production,
            "current_production": self.production_record(product, self.state(product, kind)[4])
                if kind == "dish" and product.uses_daily_production and self.can_production else None}

    def selected_products(self):
        for p in self.p["products"]:
            kind = p["product_type"]
            product = self.choose(self.dishes if kind == "dish" else self.platters, "product", p)
            yield product, kind

    def availability(self):
        return {**self.meta("Current application availability for one portion; stored flags are not recalculated. Platter checks do not verify multiplied ingredient demand."),
            "results": [self.profile_record(product, kind) for product, kind in self.selected_products()]}

    def cost_estimates(self):
        return {**self.meta("Current recipe/component estimates, excluding discounts, labour and overhead; not realized or historical profit."),
            "results": [self.profile_record(product, kind) for product, kind in self.selected_products()]}

    def list_recipes(self):
        recipes = self.recipes
        dishes = self.product_queryset("dish")
        recipes = recipes.filter(menu_item_id__in=dishes.values("pk"))
        if "ingredient_id" in self.p or "ingredient_name" in self.p:
            ingredients = self.filter_named(self.ingredients, "ingredient", self.p)
            recipes = recipes.filter(ingredient_id__in=ingredients.values("pk"))
        rows = [self.recipe_record(r) for r in recipes.order_by("pk")]
        return {**self.meta("Current per-portion recipe configuration in ingredient stock units; not actual consumption."), **paginate_rows(rows, self.p)}

    def list_components(self):
        dishes = self.filter_named(self.dishes, "menu_item", self.p)
        platters = self.filter_named(self.platters, "platter", self.p)
        rows = [self.component_record(p) for p in self.components.filter(menu_item_id__in=dishes.values("pk"),
            platter_id__in=platters.values("pk")).order_by("pk")]
        return {**self.meta("Current platter composition; fractional quantities are not independent product sales."), **paginate_rows(rows, self.p)}

    def category_record(self, category, products=None):
        products = self.products({}) if products is None else products
        related = [r for _, _, r in products if r["category"] and r["category"]["id"] == category.pk]
        dish_count = sum(r["product_type"] == "dish" for r in related)
        return {**reference(category), "description": category.description, "rank": category.rank,
            "configuration_scope": "shared" if category.branch_id is None else "active_branch",
            "dish_count": dish_count, "platter_count": len(related) - dish_count,
            "product_count": len(related), "available_count": sum(r["selling_available"] for r in related),
            "manually_hidden_count": sum(not r["manual_available"] for r in related)}

    def filtered_categories(self):
        qs = self.filter_named(self.categories, "category", self.p)
        if "search" in self.p:
            qs = named(qs, self.p["search"])
        if "rank" in self.p:
            qs = qs.filter(rank=self.p["rank"])
        return list(qs.order_by("rank", "pk"))

    def list_categories(self):
        products = self.products({})
        rows = [self.category_record(c, products) for c in self.filtered_categories()]
        sort = self.p.get("sort", "rank")
        field = sort.lstrip("-")
        rows.sort(key=lambda r: (r[field] is None, r[field] or 0, r["id"]), reverse=sort.startswith("-"))
        return {**self.meta(), **paginate_rows(rows, self.p)}

    def category_details(self):
        category = self.choose(self.categories, "category")
        products = self.products({})
        children = [r for _, _, r in products if r["category"] and r["category"]["id"] == category.pk]
        return {**self.meta(), "category": self.category_record(category, products),
            "products": paginate_rows(self.sort_products(children), self.p)}

    def station_record(self, station, products=None):
        products = self.products({}) if products is None else products
        assigned = [r for _, _, r in products if r["assigned_station"] and r["assigned_station"]["id"] == station.pk]
        effective = [r for _, _, r in products if r["effective_station"] and r["effective_station"]["id"] == station.pk]
        return {**reference(station), "description": station.description, "is_default": station.is_default,
            "is_active": station.is_active, "configuration_scope": "shared" if station.branch_id is None else "active_branch",
            "assigned_dish_count": sum(r["product_type"] == "dish" for r in assigned),
            "assigned_platter_count": sum(r["product_type"] == "platter" for r in assigned),
            "effective_product_count": len(effective),
            "fallback_product_count": sum(r["uses_fallback_routing"] for r in effective)}

    def filtered_stations(self):
        qs = self.filter_named(self.stations, "station", self.p)
        if "search" in self.p:
            qs = named(qs, self.p["search"])
        for key in ("is_active", "is_default"):
            if key in self.p:
                qs = qs.filter(**{key: self.p[key]})
        return list(qs.order_by("pk"))

    def list_stations(self):
        products = self.products({})
        rows = [self.station_record(s, products) for s in self.filtered_stations()]
        sort = self.p.get("sort", "name")
        field = sort.lstrip("-")
        rows.sort(key=lambda r: (r[field], r["id"]), reverse=sort.startswith("-"))
        return {**self.meta(), **paginate_rows(rows, self.p)}

    def station_details(self):
        from orders.views import get_staff_assigned_stations
        station = self.choose(self.stations, "station")
        products = self.products({})
        assigned = [r for _, _, r in products if r["assigned_station"] and r["assigned_station"]["id"] == station.pk]
        effective = [r for _, _, r in products if r["effective_station"] and r["effective_station"]["id"] == station.pk]
        assignments = get_staff_assigned_stations(self.user)
        result = {**self.meta("Current kitchen configuration and actual order-serializer fallback; not workload or preparation speed."),
            "station": self.station_record(station, products),
            "assigned_products": paginate_rows(self.sort_products(assigned), self.p),
            "effectively_routed_products": paginate_rows(self.sort_products(effective), self.p, page_key="routed_page"),
            "staff_assignments_included": False,
            "current_user_assignment_filter": {"mode": "all_stations" if assignments is None else "assigned_active_stations",
                "matches_this_station": assignments is None or assignments.filter(pk=station.pk).exists()}}
        result["limitations"].append("No staff roster is inferred from Station. The existing service reports only the current user's assignment filter; it does not grant kitchen activity access.")
        return result

    @staticmethod
    def counts(products):
        rows = [r for _, _, r in products]
        reasons = Counter(r["availability_reason"] for r in rows)
        return {"dish_count": sum(r["product_type"] == "dish" for r in rows),
            "platter_count": sum(r["product_type"] == "platter" for r in rows), "product_count": len(rows),
            "available_count": reasons["available"], "manually_hidden_count": reasons["manual_hidden"],
            "stock_unavailable_count": reasons["stock_unavailable"],
            "production_sold_out_count": reasons["production_sold_out"] + reasons["production_no_batch"],
            "other_unavailable_count": reasons["other_unavailable"],
            "production_tracked_dish_count": sum(r["uses_daily_production"] for r in rows)}

    def category_groups(self, products, *, include_cost=False):
        groups = []
        ids = sorted({r["category"]["id"] for _, _, r in products if r["category"]})
        if any(r["category"] is None for _, _, r in products):
            ids.append(None)
        for identity in ids:
            selected = [p for p in products if (p[2]["category"]["id"] if p[2]["category"] else None) == identity]
            prices = [r["price"] for _, _, r in selected]
            by_price = sorted([r for _, _, r in selected], key=lambda r: (r["price"], r["product_type"], r["id"]))
            costs = [(r, self.cost(p, k)) for p, k, r in selected] if include_cost else []
            valid = [(r, c) for r, c in costs if c["cost_complete"]]
            valid.sort(key=lambda pair: (pair[1]["estimated_unit_profit"], pair[0]["product_type"], pair[0]["id"]))
            margins = sorted([pair for pair in valid if pair[1]["estimated_margin_percent"] is not None],
                key=lambda pair: (pair[1]["estimated_margin_percent"], pair[0]["product_type"], pair[0]["id"]))
            def compact(pair):
                return {"product": {key: pair[0][key] for key in ("id", "name", "name_dari", "name_pashto", "product_type")}, "cost": pair[1]} if pair else None
            groups.append({"category": next((r["category"] for _, _, r in selected if r["category"]), None),
                "counts": self.counts(selected), "minimum_price": min(prices) if prices else None,
                "maximum_price": max(prices) if prices else None, "costs_accessible": self.can_cost,
                "complete_cost_count": len(valid) if include_cost else None,
                "incomplete_cost_count": len(costs) - len(valid) if include_cost else None,
                "highest_estimated_unit_profit": compact(valid[-1] if valid else None),
                "lowest_estimated_unit_profit": compact(valid[0] if valid else None),
                "highest_price_product": {key: by_price[-1][key] for key in ("id", "name", "name_dari", "name_pashto", "product_type")} if by_price else None,
                "lowest_price_product": {key: by_price[0][key] for key in ("id", "name", "name_dari", "name_pashto", "product_type")} if by_price else None,
                "highest_estimated_margin_product": compact(margins[-1] if margins else None),
                "lowest_estimated_margin_product": compact(margins[0] if margins else None)})
        return groups

    def catalog_summary(self):
        products = self.products()
        all_products = self.products({})
        ui_products = [p for p in all_products if p[2]["category"] is not None]
        return {**self.meta(), "counts": self.counts(products), "category_count": len(self._category_ids),
            "uncategorized_or_inaccessible_category_count": sum(p[2]["category"] is None for p in products),
            "ui_unfiltered_category_catalogue_counts": self.counts(ui_products),
            "categories": paginate_rows(self.category_groups(products), self.p),
            "population": "counts include authorized uncategorized products and requested filters; UI counts exclude uncategorized products and ignore tool filters"}

    def category_summary(self):
        products = self.products()
        groups = self.category_groups(products, include_cost=self.can_cost)
        # Retain empty categories in a catalogue summary, unlike sales groups.
        represented = {r["category"]["id"] for r in groups if r["category"]}
        for category in self.filtered_categories():
            if category.pk not in represented:
                groups.append({"category": reference(category), "counts": self.counts([]),
                    "minimum_price": None, "maximum_price": None, "costs_accessible": self.can_cost,
                    "complete_cost_count": 0 if self.can_cost else None,
                    "incomplete_cost_count": 0 if self.can_cost else None,
                    "highest_estimated_unit_profit": None, "lowest_estimated_unit_profit": None,
                    "highest_price_product": None, "lowest_price_product": None,
                    "highest_estimated_margin_product": None, "lowest_estimated_margin_product": None})
        return {**self.meta("Current category catalogue and estimated unit costs; not category sales performance."),
            "counts": self.counts(products), "categories": paginate_rows(groups, self.p)}

    def station_summary(self):
        products = self.products({})
        stations = self.filtered_stations()
        rows = [self.station_record(s, products) for s in stations]
        return {**self.meta("Current assigned/effective station configuration, not workload or preparation speed."),
            "station_count": len(rows), "active_count": sum(r["is_active"] for r in rows),
            "inactive_count": sum(not r["is_active"] for r in rows),
            "default_count": sum(r["is_default"] for r in rows), "custom_count": sum(not r["is_default"] for r in rows),
            "fallback_product_count": sum(p[2]["uses_fallback_routing"] for p in products),
            "unresolved_routing_count": sum(p[2]["effective_station"] is None for p in products),
            "stations": paginate_rows(rows, self.p)}

    def availability_summary(self):
        products = self.products()
        return {**self.meta("Current application selling availability; precedence: available, manual hidden, production missing/sold out, stock unavailable, other. Categories do not overlap."),
            "counts": self.counts(products), "categories": paginate_rows(self.category_groups(products), self.p),
            "by_product_type": [{"product_type": kind, "counts": self.counts([p for p in products if p[1] == kind])}
                for kind in ("dish", "platter") if not self.p.get("product_type") or self.p["product_type"] == kind]}

    def cost_summary(self):
        products = self.products()
        rows = [{"product": {key: r[key] for key in ("id", "name", "name_dari", "name_pashto", "product_type")},
            "cost": self.cost(p, k)} for p, k, r in products]
        complete = [r for r in rows if r["cost"]["cost_complete"]]
        margin = [r for r in complete if r["cost"]["estimated_margin_percent"] is not None]
        def ranked(population, metric, reverse):
            return sorted(population, key=lambda r: (r["cost"][metric], r["product"]["product_type"], r["product"]["id"]), reverse=reverse)[:self.p.get("limit", 10)]
        prices = [r["price"] for _, _, r in products]
        costs = [r["cost"]["estimated_unit_cost"] for r in complete]
        return {**self.meta("Current recipe/component unit estimates; exclude labour/overhead/discounts. Unit profits are not summed as business profit."),
            "product_count": len(rows), "complete_cost_count": len(complete), "incomplete_cost_count": len(rows) - len(complete),
            "minimum_selling_price": min(prices) if prices else None, "maximum_selling_price": max(prices) if prices else None,
            "average_complete_unit_cost": sum(costs, ZERO) / len(costs) if costs else None,
            "minimum_complete_unit_cost": min(costs) if costs else None,
            "maximum_complete_unit_cost": max(costs) if costs else None,
            "highest_unit_profit": ranked(complete, "estimated_unit_profit", True),
            "lowest_unit_profit": ranked(complete, "estimated_unit_profit", False),
            "highest_margin_percent": ranked(margin, "estimated_margin_percent", True),
            "lowest_margin_percent": ranked(margin, "estimated_margin_percent", False),
            "incomplete_products": paginate_rows([r for r in rows if not r["cost"]["cost_complete"]], self.p)}

    def recipe_coverage(self):
        dishes = list(self.product_queryset("dish"))
        rows = []
        for dish in dishes:
            recipes = list(self.recipes.filter(menu_item=dish))
            configured_count = MenuItemIngredient.objects.filter(menu_item=dish).count()
            rows.append({"menu_item": reference(dish), "ingredient_count": configured_count,
                "accessible_ingredient_count": len(recipes), "recipe_references_complete": len(recipes) == configured_count,
                "has_recipe": configured_count > 0, "uses_daily_production": dish.uses_daily_production,
                "cost_complete": self.cost(dish, "dish")["cost_complete"] if self.can_cost else None})
        return {**self.meta("Current configured recipe coverage, not ingredient consumption or actual sales."),
            "dish_count": len(rows), "with_recipe_count": sum(r["has_recipe"] for r in rows),
            "without_recipe_count": sum(not r["has_recipe"] for r in rows),
            "production_tracked_without_recipe_count": sum(r["uses_daily_production"] and not r["has_recipe"] for r in rows),
            "distinct_configured_ingredient_count": MenuItemIngredient.objects.filter(menu_item_id__in=[d.pk for d in dishes]).values("ingredient_id").distinct().count(),
            "dishes_with_inaccessible_recipe_references": sum(not r["recipe_references_complete"] for r in rows),
            "incomplete_cost_count": sum(r["cost_complete"] is False for r in rows) if self.can_cost else None,
            "dishes": paginate_rows(rows, self.p)}

    def production_record(self, dish, production):
        actor = None
        if production and self.can_actor and production.created_by_id:
            person = production.created_by
            if person.restaurant_id == self.restaurant_id and person.branches.filter(pk=self.branch_id).exists():
                actor = {"id": person.pk, "name": person.name}
        return {"menu_item": reference(dish), "production_id": production.pk if production else None,
            "quantity_produced": production.quantity_produced if production else None,
            "quantity_remaining": production.quantity_remaining if production else None,
            "net_prepared_consumption": production.quantity_produced - production.quantity_remaining if production else None,
            "status": "not_tracked" if not dish.uses_daily_production else "no_batch" if production is None else "sold_out" if production.is_sold_out else "remaining",
            "created_at": production.created_at if production else None, "updated_at": production.updated_at if production else None,
            "notes": production.notes if production else None, "created_by": actor}

    def production_rows(self):
        dishes = list(self.product_queryset("dish", {**self.p, "uses_daily_production": True}))
        batches = {p.menu_item_id: p for p in self.productions.order_by("created_at", "pk")}
        rows = [self.production_record(dish, batches.get(dish.pk)) for dish in dishes]
        if "production_status" in self.p:
            rows = [r for r in rows if r["status"] == self.p["production_status"]]
        return rows

    def production_list(self):
        return {**self.meta("Current per-dish batch state; no automatic midnight reset and no historical batch ledger."),
            **paginate_rows(self.production_rows(), self.p)}

    def production_details(self):
        if self.p.get("production_id"):
            batch = self.productions.filter(pk=self.p["production_id"]).first()
            if not batch:
                raise MenuQueryError("RECORD_NOT_AVAILABLE")
            self.require_object(batch)
            dish = self.choose(self.dishes, "menu_item", self.p, required=False)
            if dish and dish.pk != batch.menu_item_id:
                raise MenuQueryError("RECORD_NOT_AVAILABLE")
            dish = batch.menu_item
        else:
            dish = self.choose(self.dishes, "menu_item")
            batch = self.productions.filter(menu_item=dish).order_by("-created_at", "-pk").first()
        return {**self.meta("One current batch (or explicit no batch), not production history or paid sales."),
            "production": self.production_record(dish, batch)}

    def production_summary(self):
        rows = self.production_rows()
        produced = sum(r["quantity_produced"] or 0 for r in rows)
        remaining = sum(r["quantity_remaining"] or 0 for r in rows)
        return {**self.meta("Current batch portions across different dishes. Produced minus remaining is net prepared-portion consumption, not paid sales or waste."),
            "tracked_dish_count": len(rows), "with_positive_balance_count": sum(r["status"] == "remaining" for r in rows),
            "sold_out_count": sum(r["status"] == "sold_out" for r in rows),
            "without_batch_count": sum(r["status"] == "no_batch" for r in rows),
            "needing_production_count": sum(r["status"] != "remaining" for r in rows),
            "recorded_produced_portions": produced, "recorded_remaining_portions": remaining,
            "net_prepared_consumption": produced - remaining, "dishes": paginate_rows(rows, self.p)}

    def review_queryset(self):
        from orders.models import Order
        orders = Order.objects.filter(restaurant_id=self.restaurant_id, branch_id=self.branch_id)
        qs = Review.objects.filter(restaurant_id=self.restaurant_id, branch_id=self.branch_id).filter(
            Q(menu_item__isnull=True) | Q(menu_item_id__in=self.dishes.values("pk"))).filter(
            Q(delivery__isnull=True) | Q(delivery_id__in=orders.values("pk")))
        if "menu_item_id" in self.p or "menu_item_name" in self.p:
            dishes = self.filter_named(self.dishes, "menu_item", self.p)
            qs = qs.filter(menu_item_id__in=dishes.values("pk"))
        for key in ("rating", "delivery_id", "review_id"):
            if key in self.p:
                qs = qs.filter(**{("pk" if key == "review_id" else key): self.p[key]})
        if "responded" in self.p:
            empty = Q(response__isnull=True) | Q(response="")
            qs = qs.exclude(empty) if self.p["responded"] else qs.filter(empty)
        target = self.p.get("target_type")
        if target == "general":
            qs = qs.filter(menu_item__isnull=True, delivery__isnull=True)
        elif target == "dish":
            qs = qs.filter(menu_item__isnull=False, delivery__isnull=True)
        elif target == "order":
            qs = qs.filter(menu_item__isnull=True, delivery__isnull=False)
        elif target == "both":
            qs = qs.filter(menu_item__isnull=False, delivery__isnull=False)
        return dated(qs, "created_at", self.p).select_related("menu_item")

    def review_record(self, review):
        return {"id": review.pk, "rating": review.rating, "comment": review.comment,
            "responded": bool(review.response), "response": review.response, "created_at": review.created_at,
            "responded_at": review.responded_at,
            "menu_item": reference(review.menu_item) if review.menu_item_id else None,
            "delivery_id": review.delivery_id,
            "target_type": "both" if review.menu_item_id and review.delivery_id else "dish" if review.menu_item_id else "order" if review.delivery_id else "general"}

    def review_list(self):
        qs = self.review_queryset()
        sort = self.p.get("sort", "-created_at")
        qs = qs.order_by(sort, "pk")
        number, size = self.p.get("page", 1), self.p.get("page_size", 15)
        count = qs.count()
        return {**self.meta("Review creation dates use inclusive Kabul days, not response dates; no customer identity/contact fields are returned."),
            "results": [self.review_record(r) for r in qs[(number - 1) * size:number * size]],
            "pagination": {"page": number, "page_size": size, "total": count, "has_more": number * size < count}}

    def review_summary(self):
        from django.db.models import Avg, Count
        from django.db.models.functions import TruncDay, TruncMonth
        qs = self.review_queryset()
        total = qs.count()
        average = qs.aggregate(value=Avg("rating"))["value"]
        response_count = qs.exclude(Q(response__isnull=True) | Q(response="")).count()
        ratings = {r["rating"]: r["count"] for r in qs.values("rating").annotate(count=Count("pk"))}
        targets = Counter("both" if r["menu_item_id"] and r["delivery_id"] else "dish" if r["menu_item_id"] else "order" if r["delivery_id"] else "general" for r in qs.values("menu_item_id", "delivery_id"))
        dish_rows = list(qs.filter(menu_item__isnull=False).values("menu_item_id", "menu_item__name", "menu_item__name_dari", "menu_item__name_pashto").annotate(count=Count("pk"), average=Avg("rating")).order_by("menu_item_id"))
        dishes = [{"menu_item": {"id": r["menu_item_id"], "name": r["menu_item__name"], "name_dari": r["menu_item__name_dari"], "name_pashto": r["menu_item__name_pashto"]},
            "review_count": r["count"], "average_rating": Decimal(str(r["average"])).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)} for r in dish_rows]
        group = self.p.get("group_by", "month")
        trunc = TruncDay("created_at", tzinfo=KABUL) if group == "day" else TruncMonth("created_at", tzinfo=KABUL)
        trends = [{"period": r["period"].date().isoformat(), "review_count": r["count"],
            "average_rating": Decimal(str(r["average"])).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)}
            for r in qs.annotate(period=trunc).values("period").annotate(count=Count("pk"), average=Avg("rating")).order_by("period")]
        return {**self.meta("Authorized matching review opinions; responses are replies, not proven resolution or successful purchases. Trend periods are Kabul bucket starts: a monthly first-of-month label is not each review's creation date."),
            "review_count": total, "average_rating": Decimal(str(average)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if average is not None else None,
            "rating_distribution": [{"rating": n, "count": ratings.get(n, 0)} for n in range(1, 6)],
            "responded_count": response_count, "unresponded_count": total - response_count,
            "low_rating_count": sum(ratings.get(n, 0) for n in (1, 2)), "high_rating_count": sum(ratings.get(n, 0) for n in (4, 5)),
            "target_counts": {key: targets[key] for key in ("dish", "order", "both", "general")},
            "dishes": paginate_rows(dishes, self.p), "trends": {"group_by": group, **paginate_rows(trends, self.p, page_key="trends_page")}}
