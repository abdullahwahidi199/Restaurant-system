"""Deterministic model-backed Orders contracts, finance, isolation and batching."""
import hashlib
import json
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone as datetime_timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.permissions import BasePermission
from ai_assistant.testing import ScriptedProvider
from business_analyst.context import ToolContext, principal_for
from business_analyst.errors import OperationError
from business_analyst.models import TurnAudit
from business_analyst.registry import json_bytes
from business_analyst.service import ConversationService
from business_analyst.tools import definitions, orders_definitions
from orders.models import DiscountCard, DiscountRequest, Order, OrderItem, Reservation, Table
from orders.selectors import KABUL, OrdersQueries, OrdersQueryError, order_annotations
from orders.seriailizers import DiscountRequestSerializer, TablePanelSerializer
from reports.services.finance import FinanceReportService
from reports.services.orders import OrderReportService
from .helpers import batch, final, invocation
from .stage4_metadata import is_stage4_metadata_change
from .test_menu_tools import MenuFixture

NOW = datetime(2026, 11, 1, 16, 30, tzinfo=KABUL)


class ObjectDenied(BasePermission):
    def has_permission(self, request, view):
        return True

    def has_object_permission(self, request, view, obj):
        return False


class OrdersToolTests(MenuFixture):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.cashier = cls.staff_user("orders-cashier", "Cashier", "0712220001")
        cls.manager = cls.staff_user("orders-manager", "Manager", "0712220002")
        cls.call_operator = cls.staff_user("orders-call", "Call_operator", "0712220003")
        cls.table = Table.objects.create(restaurant=cls.restaurant, branch=cls.branch, name="Window", capacity=6, price_per_hour=100)
        cls.second_table = Table.objects.create(restaurant=cls.restaurant, branch=cls.branch, name="Garden", capacity=4, price_per_hour=50, status="unavailable")
        cls.other_table = Table.objects.create(restaurant=cls.restaurant, branch=cls.second_branch, name="PRIVATE_TABLE", capacity=99)
        cls.foreign_table = Table.objects.create(restaurant=cls.foreign_restaurant, branch=cls.foreign_branch, name="FOREIGN_TABLE", capacity=99)
        def reservation(number, kind, minutes, paid, start, status="reserved", table=None):
            return Reservation.objects.create(restaurant=cls.restaurant, branch=cls.branch, table=table or cls.table,
                reservation_number=number, customer_name="Booking Guest", phone="PRIVATE_BOOK_PHONE", guests=3,
                reservation_date=start.date(), start_time=start, duration_minutes=minutes, reservation_type=kind,
                amount=0 if kind=="free" else ((minutes+59)//60)*100, paid_amount=paid, status=status, created_by=cls.actor)
        cls.fee = reservation(9001, "fee", 90, 50, NOW + timedelta(days=1))
        cls.free = reservation(9002, "free", 90, 25, NOW + timedelta(minutes=15), "arrived")
        cls.prepaid = reservation(9003, "prepaid", 30, 120, NOW + timedelta(days=2))
        cls.no_show = reservation(9004, "fee", 60, 0, NOW - timedelta(days=5), "no_show")
        cls.overlap = reservation(9005, "fee", 60, 0, cls.fee.start_time + timedelta(minutes=30))
        cls.adjacent = reservation(9006, "fee", 60, 0, cls.fee.end_time)
        def card(name, limit, used=0, status="active", start=None, end=None):
            return DiscountCard.objects.create(restaurant=cls.restaurant, branch=cls.branch, card_name=name,
                card_number="PRIVATE_NUMBER_"+name, customer_name="Card Guest", customer_phone="PRIVATE_CARD_PHONE",
                discount_percentage=10, minimum_order_amount=20, valid_from=start or NOW.date(),
                valid_until=end or NOW.date()+timedelta(days=30), usage_limit=limit, used_count=used, status=status)
        cls.zero_card = card("Zero", 0)
        cls.unlimited_card = card("Unlimited", None, 7, start=NOW.date()+timedelta(days=10))
        cls.used_card = card("Used", 2, 2)
        cls.expired_card = card("Expired", 9, end=NOW.date()-timedelta(days=1))
        cls.inactive_card = card("Inactive", 5, status="inactive")
        def order(number, kind="dine-in", status="pending", res=None, card=None, discount="0", price="100", quantity=1):
            result = Order.objects.create(restaurant=cls.restaurant, branch=cls.branch, order_number=number, order_type=kind,
                name="Order Guest", phone="PRIVATE_PHONE", address="PRIVATE_ORDER_ADDRESS", latitude=34.5, longitude=69.2,
                reservation=res, discount_card=card, discount_percent=discount,
                delivery_fee="20.05" if kind=="delivery" else "99", created_by=cls.actor)
            OrderItem.objects.create(order=result, menu_item=cls.data["dishes"]["burger"], quantity=quantity, price_at_order=price, added_by=cls.actor)
            Order.objects.filter(pk=result.pk).update(status=status, table_id=cls.table.pk if kind=="dine-in" else None,
                created_at=datetime(2026,10,10,0,0,tzinfo=KABUL))
            result.refresh_from_db()
            return result
        cls.money_order = order(9101, "delivery", "delivered", cls.fee, cls.unlimited_card, "12.50", "100.11", 3)
        Order.objects.filter(pk=cls.money_order.pk).update(discount_amount=999, received_by=cls.actor, paid_at=NOW,
            preparation_start=NOW-timedelta(minutes=20), preparation_end=NOW-timedelta(minutes=5))
        cls.cancelled_line = OrderItem.objects.create(order=cls.money_order, platter=cls.data["platters"]["family"],
            quantity=2, price_at_order="12.34", status="cancelled", cancelled_by=cls.actor, cancelled_at=NOW)
        cls.free_order = order(9102, "dine-in", "completed", cls.free, discount="5")
        OrderItem.objects.create(order=cls.free_order, menu_item=cls.data["dishes"]["fries"], quantity=1, price_at_order=50, status="cancelled")
        cls.requests = [DiscountRequest.objects.create(order=cls.free_order, requested_by=cls.actor, discount_percent=10,
            reason="Requested promotion", status=status, approved_by=cls.actor if status!="pending" else None,
            approved_at=NOW if status!="pending" else None) for status in ("pending","approved","rejected")]
        for request in cls.requests:
            DiscountRequest.objects.filter(pk=request.pk).update(created_at=datetime(2026,10,31,23,59,59,tzinfo=KABUL))
        cls.workflow_orders = {status:order(9200+n, "delivery" if status in ("out_for_delivery","delivered") else "takeaway" if status=="picked_up" else "dine-in", status)
            for n,(status,_) in enumerate(Order.STATUS_CHOICES)}

    def setUp(self):
        super().setUp()
        self.now_patch = patch("django.utils.timezone.now", return_value=NOW)
        self.now_patch.start()
        self.addCleanup(self.now_patch.stop)
        self.context = ToolContext(principal_for(self.admin), time.monotonic()+180)

    def calls(self):
        params = {
            "get_order_details":{"order_id":self.money_order.pk}, "get_order_summary":{"order_number":9101},
            "get_order_item_details":{"order_item_id":self.cancelled_line.pk}, "get_table_details":{"table_name":"Window"},
            "get_reservation_details":{"reservation_id":self.fee.pk}, "get_discount_request_details":{"request_id":self.requests[0].pk},
            "get_discount_card_details":{"discount_card_name":"Unlimited"}, "list_discount_card_orders":{"discount_card_id":self.unlimited_card.pk},
        }
        return [invocation(tool.id,"orders"+str(n),**params.get(tool.id,{})) for n,tool in enumerate(orders_definitions())]

    def test_all_36_contracts_execute_validate_and_preserve_previous_77(self):
        self.assertEqual(len(orders_definitions()),36)
        self.assertEqual(len(definitions()),155)
        frozen=json.loads(Path(__file__).with_name("fixtures").joinpath("orders_previous_contracts.sha256.json").read_text(encoding="utf-8"))
        self.assertEqual(len(frozen),77)
        for identity, fields in frozen.items():
            tool=self.tools.get(identity)
            for key, expected in fields.items():
                if is_stage4_metadata_change(identity,key):
                    continue
                value=list(tool.knowledge_ids) if key=="knowledge_ids" else getattr(tool,key)
                self.assertEqual(hashlib.sha256(json_bytes(value)).hexdigest(),expected,(identity,key))
        entries={tool["id"]:tool for domain in self.documents.map["domains"] for tool in domain["tools"]}
        for call in self.calls():
            with self.subTest(tool=call["tool_id"]):
                value=self.call(call["tool_id"],**call["parameters"])
                self.assertEqual(value["currency"],"AFN")
                self.assertIn(call["tool_id"],entries)
                self.assertNotIn("output",entries[call["tool_id"]])
                with self.assertRaises(OperationError):
                    self.tools.validate_output(self.tools.get(call["tool_id"]),{})

    def test_all_36_batched_reads_do_not_mutate_business_records(self):
        with CaptureQueriesContext(connection) as queries:
            results=[]
            for index in range(0,36,12):
                results += self.execute(self.calls()[index:index+12])["results"]
        self.assertEqual([{r["id"]:r.get("error")} for r in results if not r["ok"]],[])
        self.assertEqual(len(results),36)
        self.assertFalse([q for q in queries if q["sql"].lstrip().upper().startswith(("INSERT","UPDATE","DELETE"))])

    def test_sql_charges_match_model_orders_and_finance_helpers_exactly(self):
        for order in order_annotations(Order.objects.filter(pk__in=[self.money_order.pk,self.free_order.pk])).select_related("reservation__table").prefetch_related("items__menu_item","items__platter"):
            actual=Decimal(self.call("get_order_summary",order_id=order.pk)["order"]["charges"]["calculated_total"])
            self.assertEqual(actual,order.get_total())
            self.assertEqual(actual,OrderReportService._order_total(order))
            self.assertEqual(actual,FinanceReportService._order_total(order))
        charges=self.call("get_order_summary",order_id=self.money_order.pk)["order"]["charges"]
        self.assertEqual(Decimal(charges["calculated_total"]),Decimal("455.332500"))
        self.assertEqual(Decimal(charges["calculated_discount"]),Decimal("65.047500"))
        self.assertEqual(Decimal(charges["item_subtotal"]),Decimal("300.33"))
        self.assertEqual(Decimal(charges["reservation_charge"]),Decimal("200"))
        self.assertEqual(Decimal(charges["delivery_charge"]),Decimal("20.05"))

    def test_discount_previews_preserve_cancelled_lines_and_free_rate_mismatch(self):
        detail=self.call("get_discount_request_details",request_id=self.requests[0].pk)["request"]
        self.assertEqual(Decimal(detail["current_preview_original"]),Decimal("350"))
        self.assertEqual(Decimal(detail["current_preview_final"]),Decimal("315"))
        self.assertEqual(Decimal(detail["actual_current_order_total"]),Decimal("95"))
        serializer=DiscountRequestSerializer()
        self.assertEqual(Decimal(detail["current_preview_original"]),Decimal(serializer.get_original_total(self.requests[0])))
        self.assertEqual(Decimal(detail["current_preview_final"]),Decimal(serializer.get_final_total(self.requests[0])))

    def test_request_previews_do_not_fetch_unbounded_order_line_objects(self):
        with CaptureQueriesContext(connection) as queries:
            result=self.call("list_discount_requests",page_size=50)
        self.assertEqual(result["pagination"]["total"],3)
        standalone_lines=[q["sql"] for q in queries if q["sql"].startswith('SELECT "orders_orderitem".')]
        self.assertEqual(standalone_lines,[])

    def test_summaries_cover_full_population_independent_of_page(self):
        first=self.call("get_orders_summary",page_size=1)
        last=self.call("get_orders_summary",page_size=1,page=2)
        self.assertEqual(first["totals"],last["totals"])
        self.assertGreater(first["totals"]["order_count"],len(first["by_status"]["results"]))
        total=sum(row["order_count"] for row in self.call("get_order_status_summary",page_size=50)["by_status"]["results"])
        self.assertEqual(total,first["totals"]["order_count"])

    def test_summary_focus_aliases_share_data_but_sales_restricts_to_success(self):
        parameters={"date":"2026-10-10","page_size":50}
        general=self.call("get_orders_summary",**parameters)
        for identity in ("get_order_status_summary","get_order_type_summary","get_order_charges_summary","get_order_fulfillment_summary"):
            with self.subTest(tool=identity):
                self.assertEqual(self.call(identity,**parameters),general)
        sales=self.call("get_order_sales_summary",**parameters)
        self.assertLess(sales["totals"]["order_count"],general["totals"]["order_count"])
        self.assertEqual(sales["totals"]["order_count"],sales["totals"]["successful_order_count"])

    def test_status_type_groups_and_type_averages_reconcile(self):
        row=self.call("get_order_type_summary",date="2026-10-10",page_size=50)
        self.assertEqual(sum(r["order_count"] for r in row["status_type_groups"]["results"]),11)
        types={r["key"]:r for r in row["by_type"]["results"]}
        self.assertEqual(types["delivery"]["order_count"],3)
        self.assertEqual(types["delivery"]["successful_order_count"],2)
        self.assertEqual(Decimal(types["delivery"]["average_successful_order_value"]),Decimal("287.69"))

    def test_active_statuses_and_all_fulfillment_choices(self):
        rows=self.call("list_active_orders",page_size=50)["results"]
        self.assertFalse({row["status"] for row in rows}&{"completed","delivered","cancelled"})
        for status in ("pending","in_progress","ready","served","picked_up","out_for_delivery"):
            self.assertIn(status,{row["status"] for row in rows})
        statuses={r["key"] for r in self.call("get_order_fulfillment_summary",page_size=50)["by_status"]["results"]}
        self.assertEqual(statuses,{status for status,_ in Order.STATUS_CHOICES})

    def test_kabul_dates_single_open_range_and_no_default_period(self):
        self.assertEqual(self.call("list_orders",date="2026-10-10")["pagination"]["total"],11)
        self.assertEqual(self.call("list_discount_requests",date="2026-10-31")["pagination"]["total"],3)
        self.assertEqual(self.call("list_discount_requests",date_from="2026-11-01")["pagination"]["total"],0)
        self.assertGreater(self.call("list_orders")["pagination"]["total"],11)
        for params in ({"date":"2026-10-10","date_from":"2026-10-10"},{"date_from":"2026-10-11","date_to":"2026-10-10"}):
            with self.assertRaises(OperationError):
                self.call("list_orders",**params)

    def test_reservation_free_prepaid_display_balances_and_schedule(self):
        free=self.call("get_reservation_details",reservation_number=9002)["reservation"]
        self.assertEqual(Decimal(free["stored_amount"]),0)
        self.assertEqual(Decimal(free["dynamic_duration_rate_total"]),200)
        self.assertEqual(Decimal(free["eligible_order_reservation_charge"]),0)
        self.assertEqual(Decimal(free["displayed_reservation_balance"]),175)
        prepaid=self.call("get_reservation_details",reservation_id=self.prepaid.pk)["reservation"]
        self.assertEqual(Decimal(prepaid["displayed_reservation_balance"]),-20)
        schedule=self.call("get_table_reservation_schedule",date=self.fee.reservation_date.isoformat(),page_size=50)["results"]
        observed={r["reservation"]["reservation"]["id"]:r["has_active_overlap"] for r in schedule}
        self.assertTrue(observed[self.fee.pk])
        self.assertFalse(observed[self.adjacent.pk])

    def test_table_stored_state_and_arrived_before_start_precedence(self):
        row=self.call("get_table_details",table_id=self.table.pk)["table"]
        self.assertEqual(row["effective_status"],"reserved")
        self.assertEqual(row["current_reservation"]["id"],self.free.pk)
        self.assertEqual(row["stored_status"],Table.objects.get(pk=self.table.pk).status)
        self.assertNotEqual(row["current_reservation"]["id"],row["next_reservation"]["id"])
        summary=self.call("get_tables_summary")
        self.assertEqual(summary["configured_seats"],10)
        self.assertEqual(summary["effectively_reserved_count"],1)

    def test_cards_zero_null_expiry_and_unenforced_valid_from(self):
        zero=self.call("get_discount_card_details",discount_card_id=self.zero_card.pk)["card"]
        self.assertTrue(zero["usage_exhausted"])
        self.assertFalse(zero["unlimited_usage"])
        self.assertTrue(zero["ui_displays_unlimited"])
        unlimited=self.call("get_discount_card_details",discount_card_name="Unlimited")["card"]
        self.assertTrue(unlimited["configuration_preconditions_pass"])
        self.assertFalse(unlimited["valid_from_enforced_by_application"])
        self.assertNotEqual(unlimited["used_count"],unlimited["currently_linked_order_count"])
        self.assertEqual(self.call("list_discount_cards",usage_state="exhausted")["pagination"]["total"],2)
        self.assertEqual(self.call("list_discount_cards",past_validity=True)["pagination"]["total"],1)

    def test_card_expiry_uses_source_utc_today_even_across_kabul_midnight(self):
        # Keep authorization active at the intentionally frozen source date;
        # the shared fixture otherwise uses a rolling subscription window.
        type(self.restaurant.subscription).objects.filter(restaurant=self.restaurant).update(
            starts_at=datetime(2026, 1, 1).date(),
            expires_at=datetime(2027, 1, 1).date(),
        )
        with patch("django.utils.timezone.now",return_value=datetime(2026,10,31,20,30,tzinfo=datetime_timezone.utc)):
            card=self.call("get_discount_card_details",discount_card_id=self.expired_card.pk)["card"]
        self.assertEqual(card["validity_checked_on_utc_date"],"2026-10-31")
        self.assertFalse(card["past_validity"])
        self.assertTrue(card["configuration_preconditions_pass"])

    def test_sensitive_contacts_and_card_numbers_are_bounded_by_source_permission(self):
        for tool in ("list_orders","list_order_items","list_discount_cards"):
            text=json.dumps(self.call(tool,page_size=50))
            for secret in ("PRIVATE_PHONE","PRIVATE_ORDER_ADDRESS","PRIVATE_CARD_PHONE","PRIVATE_NUMBER_","latitude","longitude"):
                self.assertNotIn(secret,text)
        masked=self.call("get_discount_card_details",discount_card_id=self.zero_card.pk)
        self.assertIsNone(masked["card_number"])
        self.assertEqual(self.call("get_discount_card_details",discount_card_id=self.zero_card.pk,include_sensitive=True)["card_number"],"PRIVATE_NUMBER_Zero")
        with self.assertRaises(OperationError):
            self.call("get_discount_card_details",user=self.waiter,discount_card_id=self.zero_card.pk,include_sensitive=True)

    def test_source_permissions_are_independent_and_requests_admin_only(self):
        self.call("list_orders",user=self.waiter)
        self.call("list_tables",user=self.waiter)
        self.call("list_reservations",user=self.cashier)
        self.call("list_reservations",user=self.call_operator)
        self.call("list_discount_cards",user=self.manager)
        for tool,user in (("list_discount_requests",self.manager),("list_discount_cards",self.waiter),("list_reservations",self.waiter),("list_tables",self.finance)):
            with self.assertRaises(OperationError):
                self.call(tool,user=user)

    def test_foreign_or_missing_details_and_object_permission(self):
        for table_id in (self.other_table.pk,self.foreign_table.pk,999999):
            with self.assertRaises(OperationError) as error:
                self.call("get_table_details",table_id=table_id)
            self.assertEqual(error.exception.code,"RECORD_NOT_AVAILABLE")
        with patch("orders.views.OrderRetrieveDestroyView.permission_classes",[ObjectDenied]):
            with self.assertRaises(OperationError) as error:
                self.call("get_order_details",order_id=self.money_order.pk)
            self.assertEqual(error.exception.code,"PERMISSION_DENIED")

    def test_order_and_line_scope_reject_foreign_and_other_branch_ids(self):
        for name in ("other","foreign"):
            order=self.data["orders"][name]
            for identity,params in (("get_order_details",{"order_id":order.pk}),
                    ("get_order_item_details",{"order_item_id":order.items.first().pk})):
                with self.assertRaises(OperationError) as error:
                    self.call(identity,**params)
                self.assertEqual(error.exception.code,"RECORD_NOT_AVAILABLE")
        for user in (self.admin,self.branch_admin):
            rows=self.call("list_orders",user=user,page_size=50)["results"]
            self.assertFalse({r["order"]["id"] for r in rows}&{self.data["orders"][n].pk for n in ("other","foreign")})

    def test_all_handlers_reject_stale_accounts_and_forged_scopes(self):
        self.admin.is_active=False
        self.admin.save(update_fields=["is_active"])
        for call in self.calls():
            with self.assertRaises(OperationError):
                self.tools.get(call["tool_id"]).handler(self.context,call["parameters"])
        with self.assertRaises(OrdersQueryError):
            OrdersQueries(principal=replace(self.context.principal,branch_id=self.second_branch.pk),operation="list_orders",parameters={})
        for tool in orders_definitions():
            with self.assertRaises(OperationError):
                self.tools.validate_parameters(tool,{"branch_id":self.second_branch.pk})

    def test_multiple_orders_and_documents_share_batch_and_citations(self):
        provider=ScriptedProvider([batch(["admin_operations_orders","admin_operations_reservations"],[
            invocation("get_order_summary","order",order_id=self.money_order.pk),invocation("get_reservations_summary","bookings")]),
            final("The current order value is AFN 455.3325; reservation figures are separate.",citations=["b1:2","b1:3"])])
        result=ConversationService(provider=provider).reply(user=self.admin,question="Explain this order and our reservations.")
        audit=TurnAudit.objects.get(pk=result["request_id"])
        self.assertEqual((audit.model_calls,audit.batches,audit.operations),(2,1,4))
        self.assertEqual(len(result["message"]["sources"]),2)

    def test_fractional_discount_and_legacy_snapshot_fallback_match_model(self):
        order=self.workflow_orders["pending"]
        line=order.items.first()
        Order.objects.filter(pk=order.pk).update(discount_percent="12.34")
        OrderItem.objects.filter(pk=line.pk).update(price_at_order="10.01")
        value=self.call("get_order_summary",order_id=order.pk)["order"]
        order.refresh_from_db()
        self.assertEqual(Decimal(value["charges"]["calculated_total"]),Decimal("8.774766"))
        self.assertEqual(Decimal(value["charges"]["calculated_total"]),order.get_total())
        OrderItem.objects.filter(pk=line.pk).update(price_at_order=None)
        fallback=self.call("get_order_item_details",order_item_id=line.pk)["item"]
        self.assertTrue(fallback["legacy_price_fallback"])
        self.assertEqual(Decimal(fallback["effective_unit_price"]),120)
        self.assertEqual(self.call("get_order_summary",order_id=order.pk)["order"]["legacy_price_fallback_line_count"],1)

    def test_cancelled_lines_and_orders_are_distinct_and_date_bases_independent(self):
        summary=self.call("get_order_cancellations_summary",order_id=self.money_order.pk)
        self.assertEqual(summary["cancelled_order_count"],0)
        self.assertEqual(summary["cancelled_line_count"],1)
        self.assertEqual(summary["cancelled_quantity"],2)
        self.assertEqual(Decimal(summary["cancelled_line_value"]),Decimal("24.68"))
        self.assertEqual(self.call("list_cancelled_order_items",order_id=self.money_order.pk,date="2026-10-10",cancelled_date="2026-11-01")["pagination"]["total"],1)
        self.assertEqual(self.call("list_cancelled_order_items",order_id=self.money_order.pk,cancelled_date_to="2026-10-31")["pagination"]["total"],0)
        self.assertEqual(self.call("get_order_cancellations_summary",status="cancelled",date="2026-10-10")["cancelled_order_count"],1)

    def test_successful_revenue_reconciles_with_discounted_components(self):
        result=self.call("get_order_sales_summary",order_id=self.money_order.pk)["totals"]
        revenue=Decimal(result["successful_order_revenue"])
        parts=sum(Decimal(result[key]) for key in ("successful_food_revenue","successful_delivery_revenue","successful_reservation_revenue"))
        self.assertEqual(revenue,parts)
        self.assertEqual(revenue,Decimal("455.3325"))
        self.assertEqual(result["successful_order_count"],1)
        self.assertEqual(self.call("get_order_sales_summary",status="pending")["totals"]["successful_order_count"],0)

    def test_october_and_september_sales_are_period_isolated(self):
        september_before = self.call(
            "get_order_sales_summary", date_from="2026-09-01", date_to="2026-09-30"
        )["totals"]
        september = Order.objects.create(
            restaurant=self.restaurant, branch=self.branch, order_number=9901,
            order_type="takeaway", name="Synthetic prior month", status="completed",
            discount_percent="10", created_by=self.actor,
        )
        OrderItem.objects.create(
            order=september, menu_item=self.data["dishes"]["burger"],
            quantity=2, price_at_order="50", added_by=self.actor,
        )
        Order.objects.filter(pk=september.pk).update(
            created_at=datetime(2026,9,15,12,0,tzinfo=KABUL)
        )

        september_totals = self.call(
            "get_order_sales_summary", date_from="2026-09-01", date_to="2026-09-30"
        )["totals"]
        october_totals = self.call(
            "get_order_sales_summary", date_from="2026-10-01", date_to="2026-10-31"
        )["totals"]
        self.assertEqual(
            september_totals["successful_order_count"],
            september_before["successful_order_count"] + 1,
        )
        self.assertEqual(
            Decimal(september_totals["successful_order_revenue"]),
            Decimal(september_before["successful_order_revenue"]) + Decimal("90"),
        )
        self.assertGreater(october_totals["successful_order_count"], 1)
        self.assertNotEqual(
            october_totals["successful_order_revenue"],
            september_totals["successful_order_revenue"],
        )

    def test_sales_summary_query_count_is_constant_for_large_population(self):
        baseline = self.call(
            "get_order_sales_summary", date_from="2026-10-01", date_to="2026-10-31"
        )["totals"]
        orders = Order.objects.bulk_create([
            Order(
                restaurant=self.restaurant, branch=self.branch, order_number=10000 + index,
                order_type="takeaway", name="Synthetic load", status="completed",
                discount_percent="0", created_by=self.actor,
            )
            for index in range(1000)
        ], batch_size=250)
        OrderItem.objects.bulk_create([
            OrderItem(
                order=order, menu_item=self.data["dishes"]["burger"],
                quantity=2, price_at_order="10", added_by=self.actor,
            )
            for order in orders
        ], batch_size=250)
        Order.objects.filter(pk__in=[order.pk for order in orders]).update(
            created_at=datetime(2026,10,20,12,0,tzinfo=KABUL)
        )

        with CaptureQueriesContext(connection) as queries:
            loaded = self.call(
                "get_order_sales_summary", date_from="2026-10-01", date_to="2026-10-31"
            )["totals"]
        self.assertEqual(
            loaded["successful_order_count"], baseline["successful_order_count"] + 1000
        )
        self.assertEqual(
            Decimal(loaded["successful_order_revenue"]),
            Decimal(baseline["successful_order_revenue"]) + Decimal("20000"),
        )
        self.assertLessEqual(len(queries), 12)

    def test_order_food_and_existing_menu_sales_reconcile_with_disclosed_rounding(self):
        whole=self.call("get_order_sales_summary",date="2026-10-10")["totals"]
        menu=self.call("get_menu_sales_summary",date="2026-10-10")["totals"]
        self.assertLess(abs(Decimal(whole["successful_food_revenue"])-Decimal(menu["net_revenue"])),Decimal("0.01"))
        self.assertEqual(whole["successful_order_count"],menu["qualifying_order_count"])

    def test_paid_metadata_does_not_clear_displayed_order_balance(self):
        row=self.call("get_order_summary",order_id=self.money_order.pk)["order"]
        self.assertIsNotNone(row["paid_at"])
        self.assertEqual(row["received_by"]["id"],self.actor.pk)
        self.assertEqual(Decimal(row["displayed_balance_after_reservation_prepayment"]),Decimal("405.3325"))
        self.assertNotIn("payment_method",json.dumps(row))

    def test_preparation_valid_missing_negative_and_trends(self):
        valid=self.call("get_order_preparation_summary",order_id=self.money_order.pk)
        self.assertEqual(valid["valid_duration_count"],1)
        self.assertEqual(Decimal(valid["average_minutes"]),15)
        self.assertEqual(valid["trends"]["results"][0]["period"],"2026-10-10")
        Order.objects.filter(pk=self.money_order.pk).update(preparation_end=NOW-timedelta(hours=1))
        invalid=self.call("get_order_preparation_summary",order_id=self.money_order.pk)
        self.assertEqual(invalid["invalid_duration_count"],1)
        self.assertEqual(invalid["valid_duration_count"],0)
        self.assertIsNone(invalid["average_minutes"])

    def test_staff_role_groups_do_not_multiply_overall_orders(self):
        row=self.call("get_order_staff_activity_summary",order_id=self.money_order.pk)
        self.assertEqual(row["totals"]["order_count"],1)
        roles={r["role"]:r for r in row["roles"]}
        for role in ("created_by","received_by"):
            self.assertEqual(roles[role]["groups"]["results"][0]["reference"]["id"],self.actor.pk)
            self.assertEqual(roles[role]["groups"]["results"][0]["order_count"],1)
            self.assertEqual(roles[role]["breakdowns"]["results"][0]["status"],"delivered")
        self.assertEqual(roles["delivery_boy"]["groups"]["results"][0]["key"],"unassigned")

    def test_staff_ranking_uses_all_orders_before_pagination(self):
        Order.objects.filter(order_number__gte=9101,order_number__lte=9208).exclude(pk=self.money_order.pk).update(created_by=self.cashier.staff_profile)
        row=self.call("get_order_staff_activity_summary",date="2026-10-10",page_size=1)
        creators=next(role for role in row["roles"] if role["role"]=="created_by")["groups"]
        self.assertEqual(creators["results"][0]["reference"]["id"],self.cashier.staff_profile.pk)
        self.assertEqual(creators["results"][0]["order_count"],10)

    def test_delivery_type_filter_and_assignment_counts(self):
        row=self.call("get_delivery_orders_summary",date="2026-10-10")
        self.assertEqual(row["totals"]["order_count"],3)
        self.assertEqual(row["totals"]["successful_order_count"],2)
        self.assertEqual(row["out_for_delivery_count"],1)
        self.assertEqual(row["missing_assignment_count"],3)
        self.assertEqual(row["assigned_staff_count"],0)

    def test_request_counts_are_not_order_counts_and_applied_discounts_are_separate(self):
        row=self.call("get_discount_requests_summary",order_id=self.free_order.pk)
        self.assertEqual(row["request_count"],3)
        self.assertEqual(row["distinct_order_count"],1)
        applied=self.call("get_order_discounts_summary",order_id=self.free_order.pk)
        self.assertEqual(applied["discounted_order_count"],1)
        self.assertEqual(Decimal(applied["total_applied_discount"]),5)
        self.assertEqual(applied["matching_approved_request_order_count"],0)

    def test_request_actor_groups_withhold_foreign_staff_identity(self):
        person=self.staff_user("foreign-requester","Admin","0712220099").staff_profile
        type(person).objects.filter(pk=person.pk).update(restaurant=self.foreign_restaurant,active_branch=self.foreign_branch)
        person.branches.set([self.foreign_branch])
        DiscountRequest.objects.filter(pk=self.requests[0].pk).update(requested_by=person)
        record=self.call("get_discount_request_details",request_id=self.requests[0].pk)["request"]
        self.assertIsNone(record["requested_by"])
        groups=self.call("get_discount_requests_summary")["by_requester"]["results"]
        self.assertIn("unavailable_staff",{row["key"] for row in groups})
        self.assertNotIn(str(person.pk),{row["key"] for row in groups})

    def test_reservation_totals_are_not_multiplied_by_linked_orders(self):
        Order.objects.filter(pk=self.free_order.pk).update(reservation=self.fee)
        row=self.call("get_reservation_financial_summary",reservation_id=self.fee.pk)
        self.assertEqual(row["totals"]["reservation_count"],1)
        self.assertEqual(row["linked_order_count"],2)
        self.assertEqual(Decimal(row["totals"]["recorded_prepayment"]),50)
        self.assertEqual(Decimal(row["totals"]["dynamic_duration_rate_total"]),200)
        self.assertEqual(row["linked_orders"]["pagination"]["total"],2)
        self.assertEqual({r["reservation"]["id"] for r in row["linked_orders"]["results"]},{self.fee.pk})

    def test_reservation_focus_aliases_return_the_same_comprehensive_data(self):
        parameters={"date_from":"2026-10-01","date_to":"2026-11-30","page_size":50}
        expected=self.call("get_reservations_summary",**parameters)
        for identity in ("get_reservation_financial_summary","get_reservation_guest_demand_summary"):
            with self.subTest(tool=identity):
                self.assertEqual(self.call(identity,**parameters),expected)

    def test_unsafe_related_scope_is_excluded_and_not_financially_exposed(self):
        Order.objects.filter(pk=self.money_order.pk).update(table=self.other_table)
        with self.assertRaises(OperationError):
            self.call("get_order_details",order_id=self.money_order.pk)
        row=self.call("get_orders_summary",date="2026-10-10")
        self.assertEqual(row["excluded_unsafe_order_count_in_period"],1)
        self.assertNotIn("PRIVATE_TABLE",json.dumps(row))

    def test_ambiguous_names_and_missing_ids_do_not_choose_first(self):
        Table.objects.create(restaurant=self.restaurant,branch=self.branch,name="Window")
        with self.assertRaises(OperationError) as error:
            self.call("get_table_details",table_name="Window")
        self.assertEqual(error.exception.code,"AMBIGUOUS_RECORD")
        with self.assertRaises(OperationError):
            self.call("get_order_details",order_number=999999)

    def test_current_table_and_card_contracts_reject_historical_dates(self):
        for identity in ("list_tables","get_table_details","get_tables_summary","list_discount_cards","get_discount_card_details","get_discount_cards_summary"):
            with self.assertRaises(OperationError):
                self.call(identity,date="2026-10-01")

    def test_zero_duration_has_no_schedule_overlap_or_active_reservation(self):
        Reservation.objects.filter(pk=self.fee.pk).update(duration_minutes=0)
        schedule=self.call("get_table_reservation_schedule",reservation_id=self.fee.pk)["results"][0]
        self.assertIsNone(schedule["reservation"]["end_time"])
        self.assertFalse(schedule["has_active_overlap"])
        self.assertEqual(Decimal(schedule["reservation"]["dynamic_duration_rate_total"]),0)
        table=self.call("get_table_details",table_id=self.table.pk)["table"]
        self.assertEqual(table["next_reservation"]["id"],self.fee.pk)

    def test_order_value_range_and_type_product_station_filters(self):
        rows=self.call("list_orders",amount_min="455.3325",amount_max="455.3325",date="2026-10-10")["results"]
        self.assertEqual([r["order"]["id"] for r in rows],[self.money_order.pk])
        lines=self.call("list_order_items",order_id=self.money_order.pk,platter_name="Family",line_status="cancelled")["results"]
        self.assertEqual(len(lines),1)
        self.assertEqual(lines[0]["product"]["product_type"],"platter")
        self.assertEqual(self.call("list_order_items",order_id=self.money_order.pk,station_name="Grill")["pagination"]["total"],1)

    def test_runtime_write_guard_blocks_a_mutating_orders_selector(self):
        def mutate(_self):
            Order.objects.filter(pk=self.money_order.pk).update(discount_percent=99)
        with patch.object(OrdersQueries,"summary",mutate):
            result=self.execute([invocation("get_orders_summary")])
        self.assertEqual(result["results"][0]["error"]["code"],"READ_ONLY_VIOLATION")
        self.money_order.refresh_from_db()
        self.assertEqual(self.money_order.discount_percent,Decimal("12.50"))

    def test_order_list_query_count_does_not_grow_per_row(self):
        with CaptureQueriesContext(connection) as small:
            self.call("list_orders",page_size=1)
        with CaptureQueriesContext(connection) as large:
            self.call("list_orders",page_size=50)
        self.assertLessEqual(len(large),len(small)+1)
        self.assertLess(len(large),25)

    def test_table_list_query_count_does_not_grow_per_table(self):
        for n in range(10):
            Table.objects.create(restaurant=self.restaurant,branch=self.branch,name="Extra "+str(n),price_per_hour=10)
        with CaptureQueriesContext(connection) as small:
            self.call("list_tables",page_size=1)
        with CaptureQueriesContext(connection) as large:
            self.call("list_tables",page_size=50)
        self.assertLessEqual(len(large),len(small)+1)
        self.assertLess(len(large),30)
