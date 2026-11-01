# Orders tools implementation and verification

The Orders increment adds 36 registered read-only tools to the existing 77:
113 total, across the same 10 domains and 78 knowledge document IDs. All tool
contracts, registration and thin handlers remain in `business_analyst/tools.py`.
Queries live in `orders/selectors.py`. This report describes the Orders increment;
the earlier Menu implementation and its report remain in the workspace.

## Files changed for Orders

Paths are relative to the repository root:

| File | Purpose |
|---|---|
| `backend/backend/orders/selectors.py` | New trusted-context selectors, SQL charge projections, lists/details, full-population analytics, schedules and discount inspection. |
| `backend/backend/business_analyst/tools.py` | 36 closed input/output contracts, source permission bindings, thin dispatch handlers and registration. |
| `backend/backend/business_analyst/prompts.py` | Orders interpretation guidance within the existing simple-first prompt; no extra calls or rewriting stage. |
| `docs/ai_knowledge/restaurant_admin_knowledge_pack/business_ai_capability_map.json` | Full input parameters and concise selection/return metadata for all 113 tools; full output schemas remain internal. |
| `backend/backend/business_analyst/README.md` | Tool count, selector location and this report. |
| `backend/backend/business_analyst/ORDERS.md` | This report, including the per-tool contract inventory below. |
| `backend/backend/business_analyst/tests/test_orders_tools.py` | Deterministic model, schema, authorization, precision, privacy, read-only, query-count and orchestration checks. |
| `backend/backend/business_analyst/tests/fixtures/orders_previous_contracts.sha256.json` | Pre-Orders fingerprints of the existing 77 definitions, including full inputs/outputs, descriptions, domains, knowledge IDs and returns. |
| `backend/backend/business_analyst/tests/test_menu_tools.py` | Total registry expectation changes from 77 to 113; the 29 Menu contracts remain unchanged. |
| `backend/backend/business_analyst/tests/test_expense_tools.py` | Total registry expectation changes from 77 to 113. |
| `backend/backend/business_analyst/tests/test_documents.py` | Finance count changes from 9 to 13. |
| `backend/backend/business_analyst/tests/test_capability_map.py` | A larger test-only context budget for the deliberately verbose pre-optimization control; production limits remain unchanged. |
| `backend/backend/orders/tests.py` | Two existing WebSocket timestamp assertions compare timezone-aware instants instead of UTC/Kabul strings representing the same instant. No broadcast serialization change. |

No models, migrations, lifecycle/payment/reservation workflows, existing financial
services, frontend, provider/model configuration or Operator Mentor files were
changed for this increment. Existing verified knowledge articles were not edited.

## Architecture, authorization and privacy

The initial compact Capability Map remains the single discovery entry point.
The model selects documents/tools, `retrieve_business_context` executes a batch,
and the existing engine validates the final answer and citations. No discovery
endpoint, routing agent, embeddings, extra ordinary selection call, separate
registry or response-rewriting stage was added. Conversation/audit persistence
is retained; business-record writes are prohibited.

`tools.authorize_tool`/`business_tool` revalidate the account and authorization
binding before dispatch. `orders.selectors.authorize_orders` independently reloads
the current user and compares the trusted principal, including direct selector
calls. `orders_operation_views` uses actual source GET permission classes:

- Order lists/items/active lists use `orders.views.order_list_create`; order and
  line details use `OrderRetrieveDestroyView`. The source order-list endpoint is
  broad, but the analyst additionally requires a current authenticated staff
  principal, restaurant, assigned active branch and valid binding.
- Analytics additionally check `reports.views.generate_report`. Staff activity
  independently requires `users.views.staffApi`; other tools withhold staff
  identity when that policy is unavailable. A scoped membership lookup excludes
  foreign-tenant or unassigned staff references.
- Tables use `table_list_create` / `TableRetrieveUpdateDestroyView`; reservations
  use `reservation_list_create` / `ReservationRetrieveUpdateDestroyView`. Schedule
  inspection requires both sources; booking details with linked orders also
  require the Orders source.
- All-request history uses the existing Admin/BranchAdmin
  `all_discount_requests` policy. The Manager pending queue does not grant access
  to all requests. Cards use `discount_cards` / `discount_card_details` policies
  (Manager/Cashier/Admin/BranchAdmin under the existing role rules).
- `check_object` enforces applicable source object permissions after resolution;
  line/request objects are checked through their parent order where the source
  restaurant policy requires it. Missing and inaccessible detail IDs share the
  same unavailable result. Names must resolve unambiguously for details.

All Orders, tables, reservations, requests and cards remain restricted to the
trusted active branch. Restaurant-wide Menu configuration is used only to resolve
permitted product/station references; it never broadens Order scope. No branch,
restaurant, role, SQL or Python scope override is an input. Parent orders with
unsafe cross-scope table/reservation/card/product links are excluded rather than
costed using inaccessible data; order summaries report the period's exclusion
count. Filters narrow the authorized population.

Lists return saved customer display names, not account/profile records or
coordinates. Exact customer-ID filters narrow owned orders without reading a
global Customer profile. Phone/address saved on an order are returned only in its
authorized detail; reservation contact is returned in authorized booking details.
Card numbers and card customer contacts are omitted by default and require
explicit `include_sensitive=true` inside the existing card-read permission.
This flag cannot grant permission. Staff identity and related discount access
have explicit accessibility flags. No separate payment methods/transactions or
global customer account data are invented. Free-form notes remain stored content,
not automatically redacted text.

The existing executor SQL write guard remains active. A test deliberately patches
an Orders selector to attempt an update and verifies `READ_ONLY_VIOLATION` and an
unchanged order. Every new tool is also executed in read-only batches.

## Reused code and calculation definitions

No requested tool already had an equivalent registered ID, so all 36 requested
names are registered. Existing capabilities are reused rather than duplicated:

- Existing Menu Sales tools remain the product-sales/ranking/category-sales
  interface. Orders item activity tools describe ordered lines, not a competing
  sales ranking. `MenuItemSalesReportService._money_expressions` supplies the
  snapshot/legacy price basis to the SQL line projection.
- `Order.get_total`, `OrderItem.get_subtotal`,
  `OrderReportService._order_total` and `FinanceReportService._order_total` are the
  authoritative definitions used by parity tests. The new `order_annotations`
  function is a SQL projection of those same rules so summaries can aggregate in
  the database. It does not introduce a different charge policy or change those
  existing services.
- `DiscountRequestSerializer.get_original_total/get_final_total` directly supply
  request preview calculations. Preview actual-order totals use the existing
  prefetched `OrderReportService` helper.
- `TablePanelSerializer` directly supplies current/next reservation precedence
  over bounded, authorized prefetches. The current active order uses the panel's
  latest-creation ordering. `get_order_item_station` supplies actual line routing.
- Existing trusted principal/date helpers, registry defaulting/validation,
  executor guard, batching, persistence and citation validation are retained.

Order charges follow the current model exactly:

1. Sum non-cancelled line quantity times saved `price_at_order`; only null snapshots
   fall back to current dish/platter price.
2. Add current duration rounded up to whole hours times current table rate for
   linked Fee/Prepaid reservations. Free adds zero; reservation status is not a
   separate exclusion and prepayment is not deducted from this charge.
3. Add the delivery fee only for delivery-type orders.
4. Apply `discount_percent` once to the whole subtotal. Stored `discount_amount`
   is returned as ignored metadata, not subtracted again.

Monetary arithmetic never uses Python floats. SQL uses integer cents for stored
two-decimal prices and integer millionths of AFN for percentage-adjusted values;
Python uses Decimal for serialization and averages. Unrounded model totals can
contain up to six decimal places and are preserved; averages are shown to two
places. For example, 300.33 item charges + 200 reservation + 20.05 delivery, less
12.50%, gives 455.332500 AFN. The deterministic test checks equality with the
model, Orders report helper and Finance helper.

Successful revenue includes Completed/Delivered orders by creation date. All-status
values remain separately labeled. Food, reservation and delivery revenue
components are each after the order's percentage reduction. Whole-order revenue
reconciles to Menu Sales' item-only net plus eligible discounted extra charges,
subject to the existing Menu report's per-product rounding/cap behavior. Invalid
stored percentages are counted, not silently repaired; the whole-order model does
not apply the Menu report's aggregate discount cap. A precision test documents
sub-cent rounding differences rather than inventing a new reconciliation formula.

Recorded receiver/paid timestamp/bill-printing state are metadata, not an
independent collection ledger. Displayed order balance is max(current total minus
linked reservation prepayment, 0), and can remain positive on completed orders.
Canceled-order current value is potential order value; canceled-line value is
neither recognized sales, refunded cash nor confirmed food waste.

Reservation amounts remain separate: stored amount, recorded prepayment, current
duration/rate total, eligible non-Free charge and unfloored displayed balance.
Free bookings can display a rate-based balance despite having no actual booking
fee. A negative display balance is retained. Booking-level totals count a booking
once even when multiple orders link to it; whole-order revenue preserves the
source behavior of including an eligible charge on each qualifying linked order.

Preparation uses valid recorded start/end intervals, excluding missing and
negative intervals from average/min/max/rankings; counts identify both cases.
It measures preparation only, not queue, guest-wait or delivery time. Creator,
receiver and driver groups remain separate; overall totals count orders once.
Tool durations use two-decimal recorded intervals; the operational UI's individual
preparation property rounds to whole minutes. The preparation tool defaults to
all matching statuses, while the existing Orders report's preparation average
uses successful orders. Explicit status filters narrow the tool population.
Staff groups default to highest order count across the full population before
pagination, with explicit name/revenue/count sorting available.

Request previews deliberately include canceled lines and a linked Free booking's
displayed rate charge, unlike actual order totals. They are current calculations,
not immutable request-time snapshots, applied savings, expenses or refunds.
An approved request matching a current percentage is only an association.

Cards distinguish stored status, current expiry, usage exhaustion, minimum order,
phone match, existing order discount and finalized-order restrictions. Only a null
limit is unlimited. A zero limit is displayed as unlimited by the current UI but
allows no applications. The existing application checks expiry using **UTC Today**,
permits the last validity day and does not enforce displayed `valid_from`.
Tools disclose those behaviors without changing them. Used count is an application
counter, not a paid-order count; current links need not match it and cancellation
does not restore a use. Configuration preconditions alone never establish full
eligibility without the actual order and exact registered phone check.

## Dates, pagination and output shapes

Timestamp filters use inclusive Asia/Kabul calendar days; omitted bounds mean all
history. `date` is mutually exclusive with range bounds; one bound can be omitted,
and invalid/reversed dates fail. Orders and lines use parent order creation;
optional `cancelled_date*` independently filters recorded line cancellation time.
Reservations/schedules use `reservation_date`; requests use request creation, with
decision timestamps separate. Current table/card configuration has no historical
activity date filters. Card expiry's UTC business rule is the explicit exception.

Lists/child pages default to page 1 and 10 rows, with a maximum page size of 50.
Full-population SQL totals are independent of visible pages. Group/trend/child
pages are bounded separately; no truncated page is treated as a full aggregate.
Order trends support Kabul day/week/month (Monday weeks). Booked guest demand
groups by reservation date and scheduled Kabul hour, not actual attendance.
Schedule overlaps inspect active reserved/arrived intervals of the same table and
booking date; adjacent intervals and zero-duration records do not overlap. They
do not establish whether a new booking will be accepted.

Every tool returns scope, AFN currency, timezone, as-of, date basis, applied period,
interpretation basis, staff-identity access and limitations. Lists return
`results` plus `pagination {page,page_size,total,has_more}`. Order rows contain
identity/type/status, non-canceled and all-line counts/quantities, precise charges,
associations, preparation and payment metadata. Analytics return full `totals`
with bounded relevant groups/trends. Full closed nested schemas remain in the
central registry; discovery supplies concise returns rather than those schemas.

## Performance and source limits

Financial/count/status/type/time aggregation is in SQL. Correlated OrderItem
subqueries prevent join multiplication when orders have multiple requests or
related records. Filtering/sorting/pagination happens before model serialization.
Order detail lines and linked booking orders are paginated. Related products,
tables/reservations and actors use `select_related`; request previews prefetch only
bounded parent orders with SQL line sums. An aggregate adapter feeds those sums
to the existing preview methods, avoiding an unbounded fetch of line objects while
preserving their rounding and canceled/Free rules. Table pages fetch at most one current booking, one upcoming booking
and one active order per table with sliced prefetch/window queries. Staff analytical
names use scoped subqueries instead of loading an entire staff roster.

Query-count regressions compare one-row/table pages with larger pages and permit
at most one additional shared staff-membership lookup, not one query per row.
The tests cap order-list reads below 25 queries and table-list reads below 30.
Existing FK indexes support correlated child lookups; no speculative schema or
index migration was added. Large all-history requests still require work over
their full eligible population and remain subject to existing operation deadlines.

Known limits: no payment transaction/refund ledger, historical status transitions,
immutable reservation prices, card-application events, reliable actual attendance,
arrival/delivery distance or cash handover source exists here. No such data is
invented. Sensitive coordinates are not returned. Discount-source attribution is
limited to current links/matching requests. Whole-order discount summaries do not
allocate discounts to requested product categories; existing Menu Sales tools
provide product/category sales instead.
Deleted product/line cascades cannot reconstruct an order's original item value.

Existing report UI defaults, UTC daily grouping, PDF staff joins and request
preview differences are not copied as new policies: these tools use explicit
all-history defaults, Kabul trend buckets, distinct role associations and labeled
previews. The existing Table model property's unspecified first active order can
differ from the panel's documented latest-created order; tools follow the panel.
No source business workflow or verified knowledge document is silently rewritten.

## Capability Map and verification

Orders adds 32 Operations and 4 Finance tools. Finance now has 13 tools; the other
77 tool definitions retain their pre-Orders fingerprints. All 78 document IDs,
titles/content and catalogue mappings are preserved. Relevant Operations/Orders
guides follow their existing read policies for specialist staff. The production
map is still complete, compact and checked against the runtime registry; its
final byte size and test results are recorded below.

Deterministic tests use isolated SQLite/cache/channel settings, actual Django
models, source permission classes and a scripted provider. There are no real
restaurant database reads or paid DeepSeek calls. Live testing requires separate
explicit authorization under this task. Production PostgreSQL and live-model
answer quality are not claimed as evaluated by these isolated tests.

The broad command covers previous analyst domains and existing Orders lifecycle
tests:

```powershell
python manage.py test business_analyst inventory contractors expenses menu reports orders --settings=business_analyst.tests.settings --noinput --verbosity=1
```

The focused suite covers every new handler/input/output, all 77 frozen previous
contracts, read-only batch execution, source/object permissions, branch/tenant
isolation, contacts, fractional money, snapshots/fallbacks, full totals, dates,
active/final statuses, reservations/overlaps, card limits/UTC validity, preparation,
independent staff roles, cancellations, Menu reconciliation and query counts.
A real ConversationService scripted turn verifies two calls, one batch, four
operations and two valid tool citations without making a provider request.

The final map is **219,545 bytes** in compact UTF-8 form (221,820 bytes on
 disk), below the existing 256,000-byte loader limit. Static/runtime equality and
 the frozen original-77 contracts are verified.

Verification was performed across these runs, not claimed as one new full-suite
run after every small addition:

- Broad app selection: 277 tests in 668.480 seconds; 272 passed, four explicit live
  tests skipped, and one import error because the environment lacked Daphne.
- Installed the Daphne/Channels test dependencies at the versions already pinned
  in backend requirements (including Daphne 4.2.1 and Twisted 25.5.0), without
  changing requirement files. The follow-up 96-test selection initially exposed
  two equivalent-instant timestamp assertions and the zero-duration decimal
  output edge case. These were corrected.
- New Orders tools plus all six existing real-time regressions: **42 passed** in
  87.059 seconds.
- Final all-36 handler/schema/read-only checks, booking links, status/type averages,
  zero-duration and conversation integration: **6 passed** in 21.250 seconds.
- Request actor isolation: **2 passed** in 4.731 seconds.
- Latest all-36 registration/previous-contract preservation, read-only batching
  and full-population staff ranking: **3 passed** in 10.153 seconds.

All **39 current new test methods** and **34 existing Orders test methods** have
successful results across the recorded runs. Map/document/engine checks also
passed in the follow-up selection. No known failing test remains. The original
non-Orders regression coverage passed in the broad run. `manage.py check`, syntax
and whitespace checks complete the local verification. Actual PostgreSQL execution
and paid/live DeepSeek evaluation were not performed.

Local ignored artifacts under `artifacts/business_analyst_orders/` contain raw
logs, `contracts.json` and `verification_summary.json`. The summary identifies
coverage across runs and retains the initial dependency/test failures rather than
presenting the first broad command as green.


## All 36 tools: status, exact inputs and top-level results

The following inventory is generated from the registered contracts. Common filter
sets expand to exact parameter names. `P` means `page,page_size`. A result's
common envelope described above is omitted from the result-field column.

| Set | Exact filter names |
|---|---|
| Lines | `order_id`, `order_number`, `date`, `date_from`, `date_to`, `table_id`, `table_name`, `created_by_id`, `created_by_name`, `received_by_id`, `received_by_name`, `delivery_boy_id`, `delivery_boy_name`, `order_type`, `status`, `customer_id`, `customer_name`, `customer_phone`, `search`, `reservation_id`, `discount_card_id`, `station_id`, `station_name`, `amount_min`, `amount_max`, `discount_percent_min`, `discount_percent_max`, `menu_item_id`, `menu_item_name`, `platter_id`, `platter_name`, `category_id`, `category_name`, `order_item_id`, `line_status`, `added_by_id`, `added_by_name`, `cancelled_by_id`, `cancelled_by_name`, `cancelled_date`, `cancelled_date_from`, `cancelled_date_to` |
| Orders | `order_id`, `order_number`, `date`, `date_from`, `date_to`, `table_id`, `table_name`, `created_by_id`, `created_by_name`, `received_by_id`, `received_by_name`, `delivery_boy_id`, `delivery_boy_name`, `order_type`, `status`, `customer_id`, `customer_name`, `customer_phone`, `search`, `reservation_id`, `discount_card_id`, `station_id`, `station_name`, `amount_min`, `amount_max`, `discount_percent_min`, `discount_percent_max` |
| Bookings | `reservation_id`, `reservation_number`, `table_id`, `table_name`, `date`, `date_from`, `date_to`, `customer_name`, `customer_phone`, `search`, `reservation_status`, `reservation_type`, `guests_min`, `guests_max` |
| Requests | `request_id`, `order_id`, `order_number`, `date`, `date_from`, `date_to`, `request_status`, `discount_percent_min`, `discount_percent_max`, `requested_by_id`, `requested_by_name`, `approved_by_id`, `approved_by_name` |
| Cards | `discount_card_id`, `discount_card_name`, `card_status`, `customer_name`, `customer_phone`, `discount_percent_min`, `discount_percent_max`, `past_validity`, `usage_state` |
| Tables | `table_id`, `table_name`, `table_status`, `capacity_min`, `capacity_max`, `hourly_price_min`, `hourly_price_max` |

| # | Tool | Status | Domain | Filters / inputs | Result fields |
|---|---|---|---|---|---|
| 1 | `list_orders` | Implemented; registered; tested | operations | Orders, P, `sort` | `results`, `pagination` |
| 2 | `get_order_details` | Implemented; registered; tested | operations | P, `order_id`, `order_number`, `items_page`, `requests_page` | `order`, `customer_phone`, `address`, `note`, `discount_card`, `discount_card_accessible`, `discount_requests_accessible`, `items`, `discount_requests` |
| 3 | `list_order_items` | Implemented; registered; tested | operations | Lines, P, `sort` | `results`, `pagination` |
| 4 | `get_order_item_details` | Implemented; registered; tested | operations | `order_item_id` | `item` |
| 5 | `list_active_orders` | Implemented; registered; tested | operations | Orders, P, `sort` | `results`, `pagination` |
| 6 | `list_cancelled_order_items` | Implemented; registered; tested | operations | Lines, P, `sort` | `results`, `pagination` |
| 7 | `get_orders_summary` | Implemented; registered; tested | operations | Orders, P, `types_page`, `status_types_page`, `trends_page`, `group_by` | `totals`, `by_status`, `by_type`, `status_type_groups`, `trends`, `excluded_unsafe_order_count_in_period` |
| 8 | `get_order_summary` | Implemented; registered; tested | operations | `order_id`, `order_number` | `order` |
| 9 | `get_order_status_summary` | Implemented; registered; tested | operations | Orders, P, `types_page`, `status_types_page`, `trends_page`, `group_by` | `totals`, `by_status`, `by_type`, `status_type_groups`, `trends`, `excluded_unsafe_order_count_in_period` |
| 10 | `get_order_type_summary` | Implemented; registered; tested | operations | Orders, P, `types_page`, `status_types_page`, `trends_page`, `group_by` | `totals`, `by_status`, `by_type`, `status_type_groups`, `trends`, `excluded_unsafe_order_count_in_period` |
| 11 | `get_order_sales_summary` | Implemented; registered; tested | finance | Orders, P, `types_page`, `status_types_page`, `trends_page`, `group_by` | `totals`, `by_status`, `by_type`, `status_type_groups`, `trends`, `excluded_unsafe_order_count_in_period` |
| 12 | `get_order_charges_summary` | Implemented; registered; tested | finance | Orders, P, `types_page`, `status_types_page`, `trends_page`, `group_by` | `totals`, `by_status`, `by_type`, `status_type_groups`, `trends`, `excluded_unsafe_order_count_in_period` |
| 13 | `get_order_preparation_summary` | Implemented; registered; tested | operations | Orders, P, `trends_page`, `group_by`, `slowest_page` | `order_count`, `valid_duration_count`, `missing_duration_count`, `invalid_duration_count`, `average_minutes`, `minimum_minutes`, `maximum_minutes`, `by_type`, `trends`, `fastest`, `slowest` |
| 14 | `get_order_fulfillment_summary` | Implemented; registered; tested | operations | Orders, P, `types_page`, `status_types_page`, `trends_page`, `group_by` | `totals`, `by_status`, `by_type`, `status_type_groups`, `trends`, `excluded_unsafe_order_count_in_period` |
| 15 | `get_order_staff_activity_summary` | Implemented; registered; tested | operations | Orders, P, `staff_sort` | `totals`, `roles` |
| 16 | `get_order_cancellations_summary` | Implemented; registered; tested | operations | Lines, P, `actors_page` | `cancelled_order_count`, `cancelled_order_current_value`, `cancelled_line_count`, `cancelled_quantity`, `cancelled_line_value`, `products`, `actors`, `by_order_type` |
| 17 | `get_order_items_summary` | Implemented; registered; tested | operations | Lines, P | `totals`, `products`, `statuses` |
| 18 | `get_delivery_orders_summary` | Implemented; registered; tested | operations | Orders, P, `types_page`, `status_types_page`, `trends_page`, `group_by` | `totals`, `by_status`, `by_type`, `status_type_groups`, `trends`, `excluded_unsafe_order_count_in_period`, `out_for_delivery_count`, `assigned_staff_count`, `missing_assignment_count`, `preparation` |
| 19 | `list_tables` | Implemented; registered; tested | operations | Tables, P, `sort` | `results`, `pagination` |
| 20 | `get_table_details` | Implemented; registered; tested | operations | `table_id`, `table_name` | `table` |
| 21 | `get_tables_summary` | Implemented; registered; tested | operations | Tables, P | `table_count`, `configured_seats`, `effectively_reserved_count`, `stored_status_counts`, `capacity_status_groups` |
| 22 | `get_table_reservation_schedule` | Implemented; registered; tested | operations | Bookings, P | `results`, `pagination` |
| 23 | `list_reservations` | Implemented; registered; tested | operations | Bookings, P, `sort` | `results`, `pagination` |
| 24 | `get_reservation_details` | Implemented; registered; tested | operations | P, `reservation_id`, `reservation_number`, `orders_page` | `reservation`, `phone`, `notes`, `linked_orders` |
| 25 | `get_reservations_summary` | Implemented; registered; tested | operations | Bookings, P, `types_page`, `tables_page`, `trends_page`, `hours_page`, `capacity_page`, `orders_page` | `totals`, `by_status`, `by_type`, `by_table`, `by_date`, `by_start_hour`, `table_capacity_groups`, `linked_order_count`, `linked_orders` |
| 26 | `get_reservation_financial_summary` | Implemented; registered; tested | finance | Bookings, P, `types_page`, `tables_page`, `trends_page`, `hours_page`, `capacity_page`, `orders_page` | `totals`, `by_status`, `by_type`, `by_table`, `by_date`, `by_start_hour`, `table_capacity_groups`, `linked_order_count`, `linked_orders` |
| 27 | `get_reservation_guest_demand_summary` | Implemented; registered; tested | operations | Bookings, P, `types_page`, `tables_page`, `trends_page`, `hours_page`, `capacity_page`, `orders_page` | `totals`, `by_status`, `by_type`, `by_table`, `by_date`, `by_start_hour`, `table_capacity_groups`, `linked_order_count`, `linked_orders` |
| 28 | `list_reservation_orders` | Implemented; registered; tested | operations | Orders, P, `sort` | `results`, `pagination` |
| 29 | `list_discount_requests` | Implemented; registered; tested | operations | Requests, P, `sort` | `results`, `pagination` |
| 30 | `get_discount_request_details` | Implemented; registered; tested | operations | `request_id` | `request` |
| 31 | `get_discount_requests_summary` | Implemented; registered; tested | operations | Requests, P, `trends_page`, `group_by`, `requesters_page`, `reviewers_page` | `request_count`, `distinct_order_count`, `by_status`, `by_percentage`, `by_requester`, `by_reviewer`, `trends` |
| 32 | `list_discount_cards` | Implemented; registered; tested | operations | Cards, P, `sort` | `results`, `pagination` |
| 33 | `get_discount_card_details` | Implemented; registered; tested | operations | `discount_card_id`, `discount_card_name`, `order_id`, `order_number`, `customer_phone`, `include_sensitive` | `card`, `notes`, `card_number`, `customer_name`, `customer_phone`, `order_checks` |
| 34 | `list_discount_card_orders` | Implemented; registered; tested | operations | Orders, P, `sort`, `discount_card_name` | `results`, `pagination` |
| 35 | `get_discount_cards_summary` | Implemented; registered; tested | operations | Cards, P | `card_count`, `recorded_uses`, `past_validity_count`, `exhausted_count`, `unlimited_count`, `zero_limit_count`, `stored_status_counts`, `by_percentage` |
| 36 | `get_order_discounts_summary` | Implemented; registered; tested | finance | Orders, P, `types_page`, `status_types_page`, `trends_page`, `group_by` | `totals`, `by_status`, `by_type`, `status_type_groups`, `trends`, `excluded_unsafe_order_count_in_period`, `discounted_order_count`, `discounted_successful_order_count`, `total_applied_discount`, `successful_applied_discount`, `average_applied_percentage`, `card_linked_order_count`, `matching_approved_request_order_count` |
