"""Real models, source policies, Decimal calculations and read-only orchestration."""
import json
import time
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.permissions import BasePermission
from ai_assistant.testing import ScriptedProvider
from business_analyst.config import Limits
from business_analyst.context import ToolContext, principal_for
from business_analyst.errors import OperationError
from business_analyst.executor import BatchExecutor
from business_analyst.models import TurnAudit
from business_analyst.registry import json_bytes, production_registry
from business_analyst.service import ConversationService
from business_analyst.tools import definitions, menu_definitions
from inventory.models import Ingredient, MenuItemIngredient
from menu.models import MenuItem, Platter, PlatterItem, Production, Review, Station
from menu.selectors import KABUL, MenuQueries, MenuQueryError
from orders.models import Order, OrderItem
from reports.services.menu_items import MenuItemSalesReportService
from users.models import Staff
from .helpers import DatabaseFixture, batch, final, invocation
from .menu_data import create_menu_data


class Denied(BasePermission):
    def has_permission(self, request, view):
        return False


class ObjectDenied(BasePermission):
    def has_object_permission(self, request, view, obj):
        return False


class MenuFixture(DatabaseFixture):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.actor = Staff.objects.get(user=cls.admin)
        cls.data = create_menu_data(cls.restaurant, cls.branch, cls.actor, cls.second_branch,
            cls.foreign_restaurant, cls.foreign_branch)
        cls.finance = cls.staff_user("menu-finance", "FinanceManager", "0711110011")
        cls.kitchen = cls.staff_user("menu-kitchen", "Kitchen_manager", "0711110012")

    def setUp(self):
        super().setUp()
        self.tools = production_registry(self.documents)
        self.context = ToolContext(principal_for(self.admin), time.monotonic() + 120)

    def call(self, identity, user=None, **parameters):
        tool = self.tools.get(identity)
        p = self.tools.validate_parameters(tool, parameters)
        context = ToolContext(principal_for(user), time.monotonic() + 120) if user else self.context
        output = tool.handler(context, p)
        self.tools.validate_output(tool, output)
        return output

    def execute(self, calls, user=None, documents=()):
        user = user or self.admin
        return BatchExecutor(self.documents, self.tools, Limits()).execute(
            {"document_ids": list(documents), "tools": calls}, user=user, binding=principal_for(user).binding,
            deadline=time.monotonic() + 120)

    def calls(self):
        d = self.data
        parameters = {
            "get_menu_category_details": {"category_id": d["categories"]["meals"].pk},
            "get_menu_item_details": {"menu_item_id": d["dishes"]["burger"].pk},
            "get_menu_item_summary": {"menu_item_name": "Chicken Burger"},
            "get_platter_details": {"platter_id": d["platters"]["family"].pk},
            "get_platter_summary": {"platter_name": "Family Platter"},
            "get_kitchen_station_details": {"station_id": d["stations"]["grill"].pk},
            "get_menu_availability": {"products": [{"product_type": "dish", "product_id": d["dishes"]["qabuli"].pk}]},
            "get_menu_cost_estimates": {"products": [{"product_type": "platter", "product_name": "Family Platter"}]},
            "get_production_details": {"production_id": d["batches"]["qabuli"].pk},
            "get_menu_product_sales_summary": {"product_type": "dish", "product_name": "Chicken Burger"},
        }
        return [invocation(t.id, "menu" + str(n), **parameters.get(t.id, {})) for n, t in enumerate(menu_definitions())]


class MenuToolTests(MenuFixture):
    def test_all_29_registered_in_compact_map_and_every_handler_output_validates(self):
        new = menu_definitions()
        self.assertEqual(len(new), 29)
        self.assertEqual(len(definitions()), 146)
        entries = {t["id"]: t for d in self.documents.map["domains"] for t in d["tools"]}
        expected = {"restaurant": 20, "operations": 3, "administration": 2, "finance": 4}
        for domain, count in expected.items():
            self.assertEqual(sum(t.domain == domain for t in new), count)
        for call in self.calls():
            with self.subTest(tool=call["tool_id"]):
                result = self.call(call["tool_id"], **call["parameters"])
                self.assertEqual(result["scope"], "trusted_active_branch")
                self.assertIn(call["tool_id"], entries)
                self.assertNotIn("output", entries[call["tool_id"]])
                self.assertEqual(entries[call["tool_id"]]["parameters"], self.tools.get(call["tool_id"]).parameters)
                self.assertGreater(len(entries[call["tool_id"]]["returns"]), 60)
                with self.assertRaises(OperationError):
                    self.tools.validate_output(self.tools.get(call["tool_id"]), {})

    def test_all_29_execute_in_read_only_batches_without_business_writes(self):
        calls = self.calls()
        with CaptureQueriesContext(connection) as queries:
            results = []
            for start in range(0, len(calls), 10):
                results += self.execute(calls[start:start + 10])["results"]
        failed = [{"id": r["id"], "error": r.get("error")} for r in results if not r["ok"]]
        self.assertEqual(failed, [])
        self.assertEqual(len(results), 29)
        mutations = [q["sql"] for q in queries if q["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))]
        self.assertEqual(mutations, [])

    def test_category_scope_counts_and_multilingual_name_filters(self):
        categories = self.call("list_menu_categories", page_size=50)
        self.assertEqual(categories["pagination"]["total"], 3)
        self.assertNotIn("PRIVATE", json.dumps(categories))
        self.assertEqual(self.call("list_menu_categories", search="څښاک")["results"][0]["name"], "Drinks")
        detail = self.call("get_menu_category_details", category_name="Meals", page_size=1)
        self.assertGreater(detail["category"]["product_count"], len(detail["products"]["results"]))
        self.assertTrue(detail["products"]["pagination"]["has_more"])

    def test_dishes_and_platters_are_distinct_and_support_multilingual_search(self):
        dishes = self.call("list_menu_items", search="برگر مرغ")["results"]
        self.assertEqual([r["name"] for r in dishes], ["Chicken Burger"])
        self.assertEqual(self.call("list_menu_items", search="د چرګ")["pagination"]["total"], 1)
        self.assertTrue(all(r["product_type"] == "dish" for r in dishes))
        self.assertTrue(all(r["product_type"] == "platter" for r in self.call("list_platters")["results"]))
        self.assertEqual(self.call("list_menu_items", station_name="کباب")["pagination"]["total"], 1)
        self.assertEqual(self.call("list_menu_items", price_min="119", price_max="121")["results"][0]["name"], "Chicken Burger")

    def test_full_dish_profile_decimal_cost_margin_and_child_pages(self):
        profile = self.call("get_menu_item_summary", menu_item_name="Chicken Burger", page_size=1)["profile"]
        self.assertEqual(profile["cost"]["estimated_unit_cost"], "13.50000")
        self.assertEqual(Decimal(profile["cost"]["estimated_unit_profit"]), Decimal("106.5"))
        self.assertEqual(profile["cost"]["estimated_margin_percent"], "88.75")
        self.assertEqual(profile["recipes"]["pagination"]["total"], 2)
        self.assertEqual(len(profile["recipes"]["results"]), 1)
        self.assertEqual(profile["containing_platters"]["results"][0]["name"], "Family Platter")
        self.assertEqual(profile["product"]["effective_station"]["name"], "Grill")

    def test_category_price_and_margin_extremes_and_type_availability_breakdowns(self):
        category = self.call("get_menu_category_summary", category_name="Meals")["categories"]["results"][0]
        self.assertEqual(category["highest_price_product"]["name"], "Family Platter")
        self.assertEqual(category["lowest_price_product"]["name"], "Empty Platter")
        self.assertEqual(category["lowest_estimated_margin_product"]["product"]["name"], "Oil dish")
        availability = self.call("get_menu_availability_summary")
        groups = {r["product_type"]: r["counts"] for r in availability["by_product_type"]}
        self.assertEqual(groups["dish"]["available_count"], 4)
        self.assertEqual(groups["platter"]["product_count"], 3)
        self.assertEqual(sum(r["available_count"] for r in groups.values()), availability["counts"]["available_count"])

    def test_catalogue_does_not_mislabel_unrequested_costs_as_permission_denial(self):
        category = self.call("get_menu_catalog_summary")["categories"]["results"][0]
        self.assertTrue(category["costs_accessible"])
        self.assertIsNone(category["complete_cost_count"])
        restricted = self.call("get_menu_catalog_summary", user=self.waiter)["categories"]["results"][0]
        self.assertFalse(restricted["costs_accessible"])

    def test_filtered_dish_counts_do_not_establish_absent_platters(self):
        filtered = self.call("get_menu_availability_summary", product_type="dish")
        self.assertEqual(filtered["counts"]["available_count"], 4)
        self.assertEqual([r["product_type"] for r in filtered["by_product_type"]], ["dish"])
        self.assertIn("platters are excluded by the filter, not established absent", filtered["basis"])
        complete = self.call("get_menu_availability_summary")
        platter = next(r for r in complete["by_product_type"] if r["product_type"] == "platter")
        self.assertEqual(platter["counts"]["available_count"], 2)
        self.assertEqual(platter["counts"]["product_count"], 3)

    def test_profile_production_metadata_needs_independent_production_permission(self):
        admin = self.call("get_menu_item_summary", menu_item_name="Qabuli")["profile"]
        self.assertEqual(admin["current_production"]["quantity_produced"], 20)
        waiter = self.call("get_menu_item_summary", user=self.waiter, menu_item_name="Qabuli")["profile"]
        self.assertFalse(waiter["production_accessible"])
        self.assertIsNone(waiter["current_production"])
        self.assertEqual(waiter["product"]["prepared_remaining"], 7)  # Existing Menu display policy.

    def test_malformed_production_parent_cannot_leak_another_tenants_batch(self):
        Production.objects.filter(pk=self.data["batches"]["qabuli"].pk).update(restaurant=self.foreign_restaurant)
        with self.assertRaises(OperationError):
            self.call("get_menu_item_summary", menu_item_name="Qabuli")

    def test_reverse_recipe_and_fractional_platter_components(self):
        recipes = self.call("list_menu_item_recipes", ingredient_name="Rice", page_size=50)
        self.assertIn("Chicken Burger", [r["menu_item"]["name"] for r in recipes["results"]])
        components = self.call("list_platter_components", menu_item_name="French fries")["results"]
        self.assertEqual(components[0]["quantity"], "1.250")
        self.assertEqual(Decimal(components[0]["estimated_cost_contribution"]), Decimal("5"))
        profile = self.call("get_platter_summary", platter_name="Family Platter")["profile"]
        self.assertEqual(Decimal(profile["cost"]["estimated_unit_cost"]), Decimal("11.75"))
        self.assertEqual(profile["cost"]["estimated_margin_percent"], "96.08")
        self.assertEqual(profile["product"]["assigned_station"]["name"], "Juice Bar")

    def test_shared_cost_uses_actual_menu_service_not_inventory_stock_override(self):
        cost = self.call("get_menu_item_summary", menu_item_name="Tea")["profile"]["cost"]
        self.assertEqual(Decimal(cost["estimated_unit_cost"]), Decimal("0.025"))
        self.assertTrue(any("branch stock overrides" in warning for warning in cost["warnings"]))

    def test_missing_recipe_and_empty_platter_are_not_high_profit_rankings(self):
        missing = self.call("get_menu_item_summary", menu_item_name="Recipe missing")["profile"]["cost"]
        self.assertFalse(missing["cost_complete"])
        self.assertIsNone(missing["estimated_unit_profit"])
        empty = self.call("get_platter_summary", platter_name="Empty Platter")["profile"]["cost"]
        self.assertFalse(empty["cost_complete"])
        ranking = self.call("get_menu_cost_summary")
        self.assertGreater(ranking["incomplete_cost_count"], 0)
        self.assertNotIn("Recipe missing", [r["product"]["name"] for r in ranking["highest_unit_profit"]])
        self.assertEqual(ranking["highest_unit_profit"][0]["product"]["name"], "Family Platter")

    def test_zero_cost_and_inaccessible_recipe_reference_are_flagged(self):
        Ingredient.objects.filter(pk=self.data["ingredients"]["chicken"].pk).update(cost_per_unit=0)
        cost = self.call("get_menu_item_details", menu_item_name="Chicken Burger")["profile"]["cost"]
        self.assertFalse(cost["cost_complete"])
        other = Ingredient.objects.create(restaurant=self.foreign_restaurant, branch=None, name="PRIVATE ingredient",
            unit="kg", cost_per_unit="999", quantity_available="999")
        MenuItemIngredient.objects.create(menu_item=self.data["dishes"]["burger"], ingredient=other, quantity_required="1")
        result = self.call("get_menu_item_summary", menu_item_name="Chicken Burger")
        self.assertIsNone(result["profile"]["cost"]["estimated_unit_cost"])
        self.assertNotIn("PRIVATE ingredient", json.dumps(result))

    def test_manual_stock_and_prepared_availability_reason_precedence(self):
        expected = {"Hidden dish": "manual_hidden", "Oil dish": "stock_unavailable", "Daily Soup": "production_sold_out", "Sambosa": "production_no_batch", "Qabuli": "available"}
        for name, reason in expected.items():
            result = self.call("get_menu_availability", products=[{"product_type": "dish", "product_name": name}])
            self.assertEqual(result["results"][0]["product"]["availability_reason"], reason)
        summary = self.call("get_menu_availability_summary")["counts"]
        self.assertEqual(sum(summary[k] for k in ("available_count", "manually_hidden_count", "stock_unavailable_count", "production_sold_out_count", "other_unavailable_count")), summary["product_count"])

    def test_platter_component_problem_and_no_multiplied_quantity_promise(self):
        result = self.call("get_menu_availability", products=[{"product_type": "platter", "product_name": "Oil Platter"}])
        self.assertFalse(result["results"][0]["product"]["selling_available"])
        self.assertEqual(result["results"][0]["unavailable_components"]["results"][0]["name"], "Oil dish")
        self.assertIn("multiplied", result["basis"])

    def test_ui_category_counts_separate_uncategorized_and_filter_totals(self):
        full = self.call("get_menu_catalog_summary")
        self.assertEqual(full["counts"]["product_count"], 13)
        self.assertEqual(full["ui_unfiltered_category_catalogue_counts"]["product_count"], 12)
        filtered = self.call("get_menu_catalog_summary", product_name="Chicken Burger")
        self.assertEqual(filtered["counts"]["product_count"], 1)
        self.assertEqual(filtered["ui_unfiltered_category_catalogue_counts"]["product_count"], 12)

    def test_default_station_precedence_and_platter_own_routing(self):
        profile = self.call("get_menu_item_summary", menu_item_name="French fries")["profile"]["product"]
        self.assertEqual(profile["effective_station"]["id"], self.data["stations"]["default"].pk)
        self.assertTrue(profile["uses_fallback_routing"])
        Station.objects.filter(pk=self.data["stations"]["default"].pk).update(is_active=False)
        profile = self.call("get_menu_item_summary", menu_item_name="French fries")["profile"]["product"]
        self.assertEqual(profile["effective_station"]["id"], self.data["stations"]["shared"].pk)
        platter = self.call("get_platter_details", platter_name="Family Platter")["profile"]["product"]
        self.assertEqual(platter["effective_station"]["name"], "Juice Bar")
        self.assertTrue(platter["selling_available"])

    def test_station_profile_bounded_assigned_and_effective_products(self):
        result = self.call("get_kitchen_station_details", station_id=self.data["stations"]["default"].pk, page_size=1)
        self.assertTrue(result["effectively_routed_products"]["pagination"]["has_more"])
        self.assertFalse(result["staff_assignments_included"])
        summary = self.call("get_kitchen_station_summary")
        self.assertEqual(summary["station_count"], 4)
        self.assertEqual(summary["inactive_count"], 1)

    def test_ambiguous_exact_names_fail_without_selecting_first(self):
        for _ in range(2):
            MenuItem.objects.create(restaurant=self.restaurant, branch=self.branch, category=self.data["categories"]["meals"], name="Twin", price="1")
        with self.assertRaises(OperationError) as error:
            self.call("get_menu_item_summary", menu_item_name="Twin")
        self.assertEqual(error.exception.code, "AMBIGUOUS_RECORD")
        self.assertEqual(self.call("list_menu_items", menu_item_name="Twin")["pagination"]["total"], 2)
        with self.assertRaises(OperationError):
            self.call("get_kitchen_station_details", station_name="Main Kitchen")

    def test_profile_compatibility_aliases_return_the_same_authorized_data(self):
        for details, summary, parameters in (
                ("get_menu_item_details", "get_menu_item_summary", {"menu_item_name": "Chicken Burger"}),
                ("get_platter_details", "get_platter_summary", {"platter_name": "Family Platter"})):
            with self.subTest(details=details):
                detail_result=self.call(details, **parameters)
                summary_result=self.call(summary, **parameters)
                detail_result.pop("as_of")
                summary_result.pop("as_of")
                self.assertEqual(detail_result, summary_result)

    def test_unique_partial_names_resolve_and_ambiguous_partial_names_do_not(self):
        profile = self.call("get_menu_item_summary", menu_item_name="Chicken")["profile"]
        self.assertEqual(profile["product"]["name"], "Chicken Burger")
        with self.assertRaises(OperationError) as error:
            self.call("get_menu_item_summary", menu_item_name="dish")
        self.assertEqual(error.exception.code, "AMBIGUOUS_RECORD")

    def test_nontracked_dish_production_lookup_returns_explicit_configuration_state(self):
        result = self.call("get_production_details", menu_item_name="Chicken Burger")["production"]
        self.assertEqual(result["status"], "not_tracked")
        self.assertIsNone(result["production_id"])

    def test_all_detail_ids_reject_foreign_branch_tenant_and_missing_equally(self):
        for identity in (self.data["dishes"]["other"].pk, self.data["dishes"]["foreign"].pk, 999999):
            for tool in ("get_menu_item_details", "get_menu_item_summary"):
                with self.subTest(tool=tool, identity=identity), self.assertRaises(OperationError) as error:
                    self.call(tool, menu_item_id=identity)
                self.assertEqual(error.exception.code, "RECORD_NOT_AVAILABLE")
        with self.assertRaises(OperationError):
            self.call("get_kitchen_station_details", station_id=self.data["stations"]["other"].pk)

    def test_object_permission_is_enforced_after_record_resolution(self):
        from menu.views import MenuItemRetrieveUpdateDestroyView
        with patch.object(MenuItemRetrieveUpdateDestroyView, "permission_classes", [ObjectDenied]):
            with self.assertRaises(OperationError) as error:
                self.call("get_menu_item_details", menu_item_name="Chicken Burger")
        self.assertEqual(error.exception.code, "PERMISSION_DENIED")

    def test_menu_access_does_not_grant_recipe_cost_or_production_access(self):
        self.assertTrue(self.call("list_menu_items", user=self.waiter)["results"])
        profile = self.call("get_menu_item_summary", user=self.waiter, menu_item_name="Chicken Burger")["profile"]
        self.assertFalse(profile["recipes_accessible"])
        self.assertIsNone(profile["cost"]["estimated_unit_cost"])
        for tool in ("list_menu_item_recipes", "get_menu_cost_summary", "get_production_summary"):
            with self.subTest(tool=tool), self.assertRaises(OperationError) as error:
                self.call(tool, user=self.waiter)
            self.assertEqual(error.exception.code, "PERMISSION_DENIED")
        self.assertEqual(self.call("get_production_summary", user=self.kitchen)["recorded_remaining_portions"], 7)

    def test_review_and_finance_source_policies_are_independent_of_menu_access(self):
        from menu.views import review_list_create
        from reports.views import generate_report
        with patch.object(review_list_create.cls, "permission_classes", [Denied]):
            self.assertTrue(self.call("list_menu_items")["results"])
            with self.assertRaises(OperationError): self.call("list_customer_reviews")
        with patch.object(generate_report.cls, "permission_classes", [Denied]):
            self.assertTrue(self.call("list_menu_items")["results"])
            with self.assertRaises(OperationError): self.call("get_menu_sales_summary")
        with self.assertRaises(OperationError): self.call("list_menu_items", user=self.finance)
        self.assertEqual(self.call("get_menu_sales_summary", user=self.finance)["totals"]["net_revenue"], "835.00")

    def test_every_tool_revalidates_account_and_direct_selectors_reject_forged_context(self):
        Staff.objects.filter(pk=self.actor.pk).update(status="Inactive")
        for definition in menu_definitions():
            with self.subTest(tool=definition.id):
                self.assertFalse(definition.authorize(self.context, {}))
                call = next(c for c in self.calls() if c["tool_id"] == definition.id)
                p = self.tools.validate_parameters(self.tools.get(definition.id), call["parameters"])
                with self.assertRaises(OperationError) as error:
                    definition.handler(self.context, p)
                self.assertEqual(error.exception.code, "PERMISSION_DENIED")
        with self.assertRaises(MenuQueryError):
            MenuQueries(principal=self.context.principal, operation="list_menu_items", parameters={})

    def test_forged_branch_and_scope_arguments_cannot_override_authorization(self):
        forged = replace(self.context.principal, branch_id=str(self.second_branch.pk))
        with self.assertRaises(MenuQueryError):
            MenuQueries(principal=forged, operation="list_menu_items", parameters={})
        for definition in menu_definitions():
            with self.subTest(tool=definition.id), self.assertRaises(OperationError):
                self.tools.validate_parameters(self.tools.get(definition.id), {"branch_id": self.second_branch.pk})

    def test_current_production_totals_no_midnight_reset_and_no_false_sales(self):
        Production.objects.filter(pk=self.data["batches"]["qabuli"].pk).update(created_at=timezone.now() - timedelta(days=4))
        result = self.call("get_production_summary", page_size=1)
        self.assertEqual(result["tracked_dish_count"], 3)
        self.assertEqual(result["with_positive_balance_count"], 1)
        self.assertEqual(result["sold_out_count"], 1)
        self.assertEqual(result["without_batch_count"], 1)
        self.assertEqual(result["recorded_produced_portions"], 30)
        self.assertEqual(result["recorded_remaining_portions"], 7)
        self.assertEqual(result["net_prepared_consumption"], 23)
        self.assertIn("not paid sales", result["basis"])
        self.assertEqual(self.call("get_production_details", menu_item_name="Sambosa")["production"]["status"], "no_batch")

    def test_shared_production_is_read_only_for_active_branch(self):
        dish = MenuItem.objects.create(restaurant=self.restaurant, category=self.data["categories"]["drinks"],
            name="Shared prepared", price="20", uses_daily_production=True)
        for branch, amount in ((self.branch, 4), (self.second_branch, 999)):
            Production.objects.create(restaurant=self.restaurant, branch=branch, menu_item=dish,
                quantity_produced=amount, quantity_remaining=amount)
        profile = self.call("get_menu_item_summary", menu_item_name="Shared prepared")["profile"]["product"]
        self.assertEqual(profile["prepared_remaining"], 4)
        self.assertEqual(self.call("get_production_details", menu_item_name="Shared prepared")["production"]["quantity_remaining"], 4)

    def test_no_snapshot_date_filters_and_invalid_activity_dates_are_rejected(self):
        for tool in ("list_menu_items", "get_menu_cost_summary", "list_production_batches", "get_production_summary"):
            with self.subTest(tool=tool), self.assertRaises(OperationError): self.call(tool, date="2026-10-01")
        for p in ({"date_from": "2026-10-31", "date_to": "2026-10-01"},
                {"date": "2026-10-01", "date_to": "2026-10-31"}, {"date": "2026-02-30"}):
            for tool in ("list_customer_reviews", "get_menu_sales_summary"):
                with self.subTest(tool=tool, p=p), self.assertRaises(OperationError): self.call(tool, **p)

    def test_review_privacy_targets_rating_and_response_summary(self):
        result = self.call("list_customer_reviews", page_size=50)
        raw = json.dumps(result)
        for private in ("PRIVATE_GUEST", "PRIVATE_HOME_ADDRESS", "0701234567", '"customer":', '"customer_id":', '"address":'):
            self.assertNotIn(private, raw)
        summary = self.call("get_customer_reviews_summary", page_size=1)
        self.assertEqual(summary["review_count"], 4)
        self.assertEqual(summary["average_rating"], "3.00")
        self.assertEqual(summary["responded_count"], 2)
        self.assertEqual(summary["target_counts"], {"dish": 1, "order": 1, "both": 1, "general": 1})
        self.assertEqual(summary["rating_distribution"], [{"rating": n, "count": 0 if n == 3 else 1} for n in range(1, 6)])
        self.assertEqual(self.call("list_customer_reviews", menu_item_name="Chicken Burger")["pagination"]["total"], 2)

    def test_review_kabul_boundaries_open_bounds_and_foreign_links(self):
        self.assertEqual(self.call("list_customer_reviews", date_from="2026-10-01", date_to="2026-10-31")["pagination"]["total"], 4)
        self.assertEqual(self.call("list_customer_reviews", date="2026-10-01")["pagination"]["total"], 1)
        self.assertEqual(self.call("list_customer_reviews", date_from="2026-10-31")["pagination"]["total"], 1)
        Review.objects.create(restaurant=self.restaurant, branch=self.branch, customer=self.data["customer"],
            menu_item=self.data["dishes"]["foreign"], rating=1, comment="PRIVATE cross-tenant target")
        self.assertEqual(self.call("list_customer_reviews")["pagination"]["total"], 4)

    def test_review_trend_granularity_does_not_turn_month_buckets_into_event_dates(self):
        monthly = self.call("get_customer_reviews_summary", group_by="month")
        self.assertEqual(monthly["trends"]["group_by"], "month")
        self.assertEqual(monthly["trends"]["results"][0]["period"], "2026-10-01")
        self.assertIn("not each review", monthly["basis"])
        daily = self.call("get_customer_reviews_summary", group_by="day")
        self.assertEqual(len(daily["trends"]["results"]), 3)
        self.assertEqual(sum(r["review_count"] for r in daily["trends"]["results"]), 4)

    def test_sales_october_matches_existing_report_with_snapshot_prices_and_discounts(self):
        result = self.call("get_menu_sales_summary", date_from="2026-10-01", date_to="2026-10-31")
        totals = result["totals"]
        self.assertEqual((totals["units_sold"], totals["qualifying_order_count"], totals["distinct_selling_products"]), (6, 2, 3))
        self.assertEqual((totals["gross_sales"], totals["attributed_discount"], totals["net_revenue"]), ("640.00", "45.00", "595.00"))
        self.assertEqual(totals["average_realized_price"], "99.17")
        self.assertEqual(totals["cancelled_units"], 3)
        old = MenuItemSalesReportService.generate("2026-10-01", "2026-10-31", self.restaurant, self.branch, paginate=False)
        self.assertEqual(Decimal(str(old["summary"]["total_revenue"])), Decimal(totals["net_revenue"]))
        self.assertEqual(result["data_quality"]["legacy_current_price_fallback_line_count"], 1)

    def test_sales_pagination_totals_rankings_and_platter_not_expanded(self):
        first = self.call("list_menu_product_sales", date_from="2026-10-01", date_to="2026-10-31", page_size=1)
        second = self.call("list_menu_product_sales", date_from="2026-10-01", date_to="2026-10-31", page_size=1, page=2)
        self.assertEqual(first["totals"], second["totals"])
        self.assertEqual(first["totals"]["net_revenue"], "595.00")
        self.assertNotEqual(first["results"][0]["product"], second["results"][0]["product"])
        platter = self.call("get_menu_product_sales_summary", product_type="platter", product_name="Family Platter", date_from="2026-10-01", date_to="2026-10-31")
        self.assertEqual(platter["totals"]["units_sold"], 1)
        burger = self.call("get_menu_product_sales_summary", product_type="dish", product_name="Chicken Burger", date_from="2026-10-01", date_to="2026-10-31")
        self.assertEqual(burger["totals"]["units_sold"], 3)
        self.assertEqual(burger["totals"]["average_realized_price"], "96.67")
        self.assertEqual(burger["current_catalogue_price"], "120.00")

    def test_sales_all_history_zero_products_categories_and_period_comparisons(self):
        all_time = self.call("get_menu_sales_summary")["totals"]
        self.assertEqual(all_time["net_revenue"], "835.00")
        self.assertEqual(all_time["matched_product_count"], 4)
        self.assertEqual(self.call("get_menu_catalog_summary")["counts"]["product_count"], 13)
        sep = self.call("get_menu_sales_summary", date_from="2026-09-01", date_to="2026-09-30")
        self.assertEqual(sep["totals"]["net_revenue"], "110.00")
        self.assertEqual(self.call("list_menu_product_sales", include_zero_sales=True, page_size=50)["pagination"]["total"], 13)
        never = self.call("get_menu_product_sales_summary", product_type="dish", product_name="Recipe missing")
        self.assertEqual(never["totals"]["net_revenue"], "0.00")
        categories = self.call("get_menu_category_sales_summary", date_from="2026-10-01", date_to="2026-10-31")
        self.assertEqual(categories["categories"]["results"][0]["current_category"]["name"], "Meals")
        self.assertEqual(categories["categories"]["results"][0]["totals"]["qualifying_order_count"], 2)

    def test_explicit_empty_sales_category_remains_identifiable_and_foreign_categories_denied(self):
        result = self.call("get_menu_category_sales_summary", category_name="Empty")
        self.assertEqual(result["totals"]["net_revenue"], "0.00")
        self.assertEqual(result["categories"]["results"][0]["current_category"]["name"], "Empty")
        with self.assertRaises(OperationError):
            self.call("get_menu_category_sales_summary", category_ids=[self.data["categories"]["other"].pk])

    def test_inaccessible_recipe_references_are_not_misreported_as_no_recipe(self):
        other = Ingredient.objects.create(restaurant=self.foreign_restaurant, name="PRIVATE", unit="kg", quantity_available=1, cost_per_unit=1)
        MenuItemIngredient.objects.create(menu_item=self.data["dishes"]["no_recipe"], ingredient=other, quantity_required=1)
        result = self.call("get_recipe_coverage_summary", menu_item_name="Recipe missing")
        self.assertEqual(result["with_recipe_count"], 1)
        self.assertEqual(result["without_recipe_count"], 0)
        self.assertEqual(result["dishes_with_inaccessible_recipe_references"], 1)
        self.assertEqual(result["distinct_configured_ingredient_count"], 1)
        self.assertFalse(result["dishes"]["results"][0]["recipe_references_complete"])
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertNotIn("Recipe missing", [r["name"] for r in self.call("list_menu_items", has_recipe=False)["results"]])

    def test_sales_timestamp_boundaries_trends_current_category_and_no_guest_data(self):
        start = self.call("get_menu_sales_summary", date="2026-10-01", group_by="day")
        end = self.call("get_menu_sales_summary", date="2026-10-31", group_by="day")
        self.assertEqual(start["totals"]["net_revenue"], "405.00")
        self.assertEqual(end["totals"]["net_revenue"], "190.00")
        self.assertEqual(end["trends"]["results"][0]["period"], "2026-10-31")
        raw = json.dumps(end)
        self.assertNotIn("PRIVATE_GUEST", raw)
        MenuItem.objects.filter(pk=self.data["dishes"]["burger"].pk).update(category=self.data["categories"]["drinks"])
        result = self.call("get_menu_category_sales_summary", date="2026-10-01")
        self.assertEqual({r["current_category"]["name"] for r in result["categories"]["results"]}, {"Meals", "Drinks"})
        self.assertIn("current", result["basis"])

    def test_sales_exclude_cross_branch_product_reference_and_ambiguous_targets(self):
        order = self.data["orders"]["oct_start"]
        OrderItem.objects.create(order=order, menu_item=self.data["dishes"]["foreign"], quantity=999, price_at_order="999")
        OrderItem.objects.create(order=order, menu_item=self.data["dishes"]["burger"], platter=self.data["platters"]["family"], quantity=999, price_at_order="999")
        result = self.call("get_menu_sales_summary", date_from="2026-10-01", date_to="2026-10-31")
        self.assertEqual(result["totals"]["net_revenue"], "595.00")
        self.assertEqual(result["data_quality"]["malformed_target_line_count_excluded_in_period"], 1)
        self.assertEqual(result["data_quality"]["inaccessible_target_line_count_excluded_in_period"], 1)
        self.assertFalse(result["data_quality"]["retained_line_scope_complete"])

    def test_station_profile_reuses_current_user_assignment_service_without_staff_roster(self):
        self.kitchen.staff_profile.stations.add(self.data["stations"]["grill"])
        result = self.call("get_kitchen_station_details", user=self.kitchen, station_name="Grill")
        self.assertEqual(result["current_user_assignment_filter"], {"mode": "assigned_active_stations", "matches_this_station": True})
        other = self.call("get_kitchen_station_details", user=self.kitchen, station_id=self.data["stations"]["default"].pk)
        self.assertFalse(other["current_user_assignment_filter"]["matches_this_station"])
        self.assertFalse(result["staff_assignments_included"])

    def test_stale_flags_are_reported_without_recalculating_and_prepared_stock_is_separate(self):
        MenuItem.objects.filter(pk=self.data["dishes"]["short"].pk).update(is_available=True)
        profile = self.call("get_menu_item_summary", menu_item_name="Oil dish")["profile"]
        self.assertTrue(profile["product"]["selling_available"])
        self.assertTrue(profile["ingredient_shortages"]["results"])
        self.assertTrue(any("stale" in w for w in profile["product"]["warnings"]))
        self.assertTrue(MenuItem.objects.get(pk=self.data["dishes"]["short"].pk).is_available)
        Ingredient.objects.filter(pk=self.data["ingredients"]["rice"].pk).update(quantity_available=0)
        cooked = self.call("get_menu_item_summary", menu_item_name="Qabuli")["profile"]
        self.assertTrue(cooked["product"]["selling_available"])
        self.assertEqual(cooked["product"]["prepared_remaining"], 7)

    def test_runtime_sql_guard_blocks_selector_mutation(self):
        def mutate(_self):
            Ingredient.objects.filter(pk=self.data["ingredients"]["rice"].pk).update(cost_per_unit=999)
        with patch.object(MenuQueries, "catalog_summary", mutate):
            result = self.execute([invocation("get_menu_catalog_summary")])
        self.assertEqual(result["results"][0]["error"]["code"], "READ_ONLY_VIOLATION")
        self.assertEqual(Ingredient.objects.get(pk=self.data["ingredients"]["rice"].pk).cost_per_unit, Decimal("20"))

    def test_multiple_menu_production_review_sales_reads_share_one_batch_and_citations(self):
        ids = ["admin_restaurant_menu", "admin_operations_daily_productions", "admin_administration_feedbacks", "admin_reports_menu_scope_cards"]
        calls = [invocation("get_menu_item_summary", "profile", menu_item_name="Chicken Burger"),
            invocation("get_production_summary", "production"), invocation("get_customer_reviews_summary", "reviews"),
            invocation("get_menu_sales_summary", "sales", date_from="2026-10-01", date_to="2026-10-31")]
        provider = ScriptedProvider([batch(ids, calls), final("Synthetic totals: AFN 595 in menu revenue; 7 prepared portions remain.", citations=["b1:4", "b1:5", "b1:6", "b1:7"])])
        result = ConversationService(provider=provider).reply(user=self.admin, question="Compare the menu profile, prepared portions, feedback and October sales.")
        turn = TurnAudit.objects.get(pk=result["request_id"])
        self.assertEqual((turn.model_calls, turn.batches, turn.operations), (2, 1, 8))
        self.assertEqual(len(result["message"]["sources"]), 4)
        self.assertEqual([t["name"] for t in provider.requests[0]["tools"]], ["retrieve_business_context"])
