# Menu, Kitchen, Production, Feedback and Sales implementation report

Verified on 1 November 2026. All 29 requested tools are registered, implemented
and exercised against real Django models in an isolated synthetic database. The
registry now contains 77 read-only tools. The original 48 tool contracts and all
78 knowledge documents retain their baseline fingerprints.

## Architecture and changed files

The existing flow remains: compact Capability Map -> model selects documents and
tools -> `retrieve_business_context` executes a batch -> model returns a grounded
answer. There is no second registry, discovery call or response-rewriting call.
Additional retrieval and answer-validation repairs still use the existing bounded
orchestrator. Provider/model configuration, persistence, audit and citation
validation are unchanged. Business data reads remain protected by the executor's
SQL write guard; normal conversation/audit persistence is preserved.

Paths below are relative to the repository root:

| File | Change |
|---|---|
| `backend/backend/business_analyst/tools.py` | Central definitions, full input/output schemas, concise discovery descriptions, permission bindings and thin handlers for all 29 tools; source-policy visibility for the associated guides. |
| `backend/backend/menu/selectors.py` | New authorized Menu, recipe, station, availability, costing, current-production and review selectors. |
| `backend/backend/reports/selectors.py` | New authorized product-sales selectors using the existing report calculations. |
| `backend/backend/business_analyst/prompts.py` | Focused interpretation guidance: dish/platter scope, stock versus selling availability, estimated versus historical values, trend buckets and the tools' Kabul dates. Existing simple-first answer style remains. |
| `docs/ai_knowledge/restaurant_admin_knowledge_pack/business_ai_capability_map.json` | Compact metadata for the 29 new tools; all existing document entries and tool contracts preserved. |
| `backend/backend/business_analyst/README.md` | Updated tool count, selector locations and report link. |
| `backend/backend/business_analyst/MENU_KITCHEN_SALES.md` | This implementation and verification report. |
| `backend/backend/business_analyst/tests/menu_data.py` | Synthetic shared/branch/foreign records, fractional recipes/components, batches, private customer fields, reviews and dated orders. |
| `backend/backend/business_analyst/tests/test_menu_tools.py` | 45 model-backed contract, calculation, authorization, privacy, read-only and orchestration tests. Every new handler is executed and output-validated. |
| `backend/backend/business_analyst/tests/test_menu_live.py` | Explicitly opted-in real DeepSeek evaluation, audit capture and synthetic-data assertions. |
| `backend/backend/business_analyst/tests/test_capability_map.py` | Preserves original-48 fingerprint checks and compactness comparison while accepting the expanded registry. |
| `backend/backend/business_analyst/tests/test_contractor_tools.py` | Updated domain expectations. |
| `backend/backend/business_analyst/tests/test_expense_tools.py` | Updated total/Finance tool counts; existing Expense contracts and calculations retained. |
| `backend/backend/business_analyst/tests/test_documents.py` | Updated domain counts while retaining document identity/content verification. |

No models, migrations, existing calculation services, frontend or Operator Mentor
files were changed. The verified business knowledge articles were not rewritten.
Evaluation JSON/transcripts under `artifacts/business_analyst_menu/` are local,
ignored artifacts containing synthetic data, not additional application files.

## Tools and exact supported inputs

Each row below is implemented, registered, executed and output-schema validated.
All inputs are closed schemas: arbitrary branch, restaurant, role, SQL and method
overrides are rejected. The following abbreviations expand to exact parameter
names, not extra callable tools:

| Set | Parameters |
|---|---|
| P | `page`, `page_size` |
| H | `recipes_page`, `components_page`, `platters_page`, `problems_page` |
| D | `menu_item_id`, `menu_item_name` |
| L | `platter_id`, `platter_name` |
| C | `category_id`, `category_name` |
| S | `station_id`, `station_name` |
| I | `ingredient_id`, `ingredient_name` |
| F | `product_id`, `product_name`, C, S, `product_type`, `search`, `manual_available`, `stock_available`, `selling_available`, `price_min`, `price_max` |
| T | `date`, `date_from`, `date_to` |
| R | D, T, `review_id`, `delivery_id`, `rating`, `responded`, `target_type` |
| A | `product_id`, `product_name`, C, `product_type`, `search`, T, `category_ids`, `include_zero_sales`, `sort` |
| G | `group_by`, `trends_page`, `limit` |

| # | Tool | Inputs | Implemented result / status |
|---|---|---|---|
| 1 | `list_menu_categories` | C, `search`, `rank`, `sort`, P | Complete: multilingual configuration, rank/scope and full child counts. |
| 2 | `get_menu_category_details` | C, P | Complete: one category, full counts and paginated products. |
| 3 | `list_menu_items` | F, D, I, `uses_daily_production`, `has_recipe`, `sort`, P | Complete: dishes only, prices, routing and separate availability flags. Recipe filters require recipe permission. |
| 4 | `get_menu_item_details` | D, P, H | Complete: current dish profile, recipe/shortage pages, estimates, containing platters and independently authorized current batch metadata. |
| 5 | `list_platters` | F, L, `sort`, P | Complete: platter configuration, own price/station, availability and component count. |
| 6 | `get_platter_details` | L, P, H | Complete: platter profile, fractional components, estimates and unavailable components. |
| 7 | `list_menu_item_recipes` | D, I, C, P | Complete: exact per-portion requirements, reverse ingredient lookup and independently permitted stock/cost information. |
| 8 | `list_platter_components` | L, D, P | Complete: exact component quantities and reverse dish lookup; cost fields require additional permission. |
| 9 | `list_kitchen_stations` | S, `search`, `is_active`, `is_default`, `sort`, P | Complete: station configuration with assigned and effective-routing counts. |
| 10 | `get_kitchen_station_details` | S, P, `routed_page` | Complete: one station, separate assigned/effective product pages and current user's actual assignment filter. No invented full staff roster. |
| 11 | `get_menu_availability` | `products`, P, H | Complete: at most five explicit typed products, actual selling status, reasons and permitted shortage/component evidence. |
| 12 | `get_menu_cost_estimates` | `products`, P, H | Complete: at most five explicit typed products, current estimates and bounded breakdowns/completeness warnings. |
| 13 | `get_menu_catalog_summary` | F, P | Complete: full filtered catalogue totals including uncategorized products; separate unfiltered category-based UI totals. |
| 14 | `get_menu_item_summary` | D, P, H | Complete: primary full dish-profile tool; same complete profile contract as dish details. |
| 15 | `get_platter_summary` | L, P, H | Complete: full platter-profile tool; same complete profile contract as platter details. |
| 16 | `get_menu_category_summary` | C, P | Complete: one/all categories, full counts, price ranges/extreme products and permitted cost/profit/margin extremes; empty categories retained. |
| 17 | `get_kitchen_station_summary` | S, `search`, `is_active`, `is_default`, `sort`, P | Complete: current active/default/custom counts, assigned/effective product counts and routing warnings. |
| 18 | `get_menu_availability_summary` | F, P | Complete: full totals, non-overlapping reason counts, dish/platter splits and category pages. |
| 19 | `get_menu_cost_summary` | F, P, `limit` | Complete: full complete/incomplete counts, cost/price ranges, separate unit-profit and margin rankings, incomplete-product pages. |
| 20 | `get_recipe_coverage_summary` | D, C, S, `uses_daily_production`, `has_recipe`, P | Complete: configured/missing recipes, ingredient coverage and production dishes without recipes; inaccessible references distinguished from missing recipes. |
| 21 | `list_production_batches` | D, C, `production_status`, P | Complete: current state per tracked dish, including explicit no-batch rows. |
| 22 | `get_production_details` | D, `production_id` | Complete: one current batch or dish; explicit `no_batch`/`not_tracked` states; permitted actor metadata. |
| 23 | `get_production_summary` | D, C, `production_status`, P | Complete: full tracked/sold-out/no-batch counts, produced/remaining portions and net prepared consumption. |
| 24 | `list_customer_reviews` | R, `sort`, P | Complete: scoped opinions, response metadata and actual dish/order/both/general targets, without customer account/contact fields. |
| 25 | `get_customer_reviews_summary` | R, P, `group_by`, `trends_page` | Complete: full averages/distribution/response/target counts, dish groups and explicitly labeled day/month trends. |
| 26 | `list_menu_product_sales` | A, P | Complete: product sales rows plus full-population totals and data-quality flags. |
| 27 | `get_menu_sales_summary` | A, P, G | Complete: full totals, rankings, dish/platter comparisons, category contributions and trends. |
| 28 | `get_menu_product_sales_summary` | A, P, G | Complete: one typed product, current price separated from historical realized price; never-sold products return verified identity and zero activity. |
| 29 | `get_menu_category_sales_summary` | A, P, G | Complete: one/multiple/all current categories, contributions, rankings and trends; explicitly selected empty categories remain identifiable. |

Input details:

- P defaults to page 1 / 10 rows, maximum 50 rows. Independent child page inputs
  fall back to `page`. Summary totals are calculated before pagination. Ranking
  `limit` is at most 10 for cost summaries and 5 for sales summaries.
- `products` contains 1-5 objects, each requiring `product_type` (`dish` or
  `platter`) and either `product_id` or an unambiguous `product_name`. The single
  product-sales profile also requires `product_type`. Other detail tools require
  an ID or resolvable name at execution time.
- Names search English/Dari/Pashto where the underlying model has those fields.
  Detail resolution prefers exact names, then a unique partial match. Multiple
  matches produce `AMBIGUOUS_RECORD`; no first-match guessing. Ingredient has only
  its actual name field. IDs and names supplied together constrain each other.
- Product-list sort: name/ID/price, ascending or descending. Category-list sort:
  ID/name/rank; station sort: ID/name; review sort: ID/rating/creation time. Sales
  sort: name, units, net/gross revenue, distinct orders or realized average, in
  either direction. Sales default to descending net revenue.
- Station filters select the **assigned** station. Effective/default routing is
  separately reported by station profiles, preventing the two meanings from
  being silently merged.
- `price_min`/`price_max` are nonnegative decimal strings. Availability filters
  distinguish manual, stored stock and final selling status. Dish/platter list
  tools enforce their own type even though their common input set includes
  `product_type`.
- Production statuses: `remaining`, `sold_out`, `no_batch`. Review targets:
  `dish`, `order`, `both`, `general`; ratings 1-5. `delivery_id` is the existing
  review model's order link, not proof of delivered/successful service.
- T is available **only** on Reviews and Sales. A single `date` cannot be combined
  with range bounds. Bounds are inclusive Kabul calendar days; open bounds are
  supported, omitted bounds mean all history, and reversed/invalid dates fail.
  Review grouping is day/month; sales grouping is day/week/month (Monday weeks).
  Trend labels are bucket starts, not every underlying event's exact date.
- `category_ids` accepts at most 20 unique authorized categories. Optional
  `include_zero_sales` defaults to false. `matched_product_count` counts returned
  product cohorts before pagination, not the entire current catalogue.

## Selectors, reused rules and permission enforcement

New `menu.selectors.MenuQueries` implements shared/branch visibility, list/detail
resolution, bounded relationships, profiles, full-population summaries, recipe
coverage, current production and customer reviews. New
`reports.selectors.MenuSalesQueries` owns the OrderItem queries and sales
aggregation. The central handler factory dispatches only server-owned method
names and contains no ORM queries.

Existing rules are reused directly:

- `MenuItem` / `Platter` effective pricing, manual/stock/selling availability and
  current production methods in `menu/models.py`.
- `MenuItem.get_cost_per_unit`, Inventory's `get_effective_cost_per_unit` and
  `get_effective_quantity` in `inventory/services.py`, and
  `PlatterSerializer.get_total_cost` in `menu/serializers.py`.
- `get_order_item_station` in the existing `orders/seriailizers.py` and
  `get_staff_assigned_stations` in `orders/views.py`.
- `MenuItemSalesReportService` in `reports/services/menu_items.py`: money
  expressions, product/cancelled-line aggregates, Decimal normalization, zero-sale
  products and merge. Its calculations/services were not modified. The new
  selectors supply authorized scope and inclusive Kabul bounds instead of the
  UI adapter's date defaults/boundaries.
- Existing trusted principal resolver, registry validation/defaults, batch
  executor/read-only guard, provider transport, conversation service and
  citation/audit machinery.

Enforcement locations:

1. `business_analyst/tools.py`: `authorize_tool` and `business_tool` revalidate
   the current account/context and every source GET policy; the compact map is
   never treated as permission. `can_read_business_document` binds relevant
   guides to their source read policy, without changing guide contents.
2. `menu/selectors.py`: `authorize_menu` independently reloads the account and
   compares its trusted principal binding, even for a direct selector call.
   `menu_operation_views` binds each new operation to the actual API classes;
   `require_object` applies object permission checks after detail resolution.
3. Querysets constrain restaurant and active branch. Shared Menu configuration
   is allowed only within that restaurant. Production, reviews and orders are
   constrained to the active branch. Foreign/missing detail IDs return the same
   unavailable error. Malformed cross-scope recipe/components are filtered and
   cost completeness is flagged; inaccessible category/station references are
   withheld. A mismatched Production restaurant cannot leak batch quantities.
4. Recipe access uses `inventory.views.MenuItemIngredientListCreateView`; stock
   access separately uses `IngredientListCreateView`. Cost estimates need both.
   Menu profiles withhold inaccessible child/financial fields rather than infer
   zero. Production details independently use the existing production policy;
   creator identity additionally requires the existing staff-read policy and
   matching tenant/branch membership.
5. Review tools independently check `menu.views.review_list_create`; Sales tools
   independently check `reports.views.generate_report`. These existing GET
   policies are broad authenticated staff/restaurant policies. They were reused,
   not replaced with a new role list. A FinanceManager can therefore read the
   report while being denied Menu configuration; a Menu-reading waiter is denied
   recipe costs and detailed production. Menu access does not imply either
   Reviews or Sales access.
6. `business_analyst/executor.py` retains its SQL guard and per-operation context
   checks. Tests force a selector mutation and verify `READ_ONLY_VIOLATION` with
   no changed business record.

Reviews never select customer accounts/contact data for output. Linked dish/order
references must themselves be in scope. User-written review/response text is
returned as review content; there is no claim of automatic redaction of contact
details someone may have typed into a comment.

## Calculations and model limits

- Dish recipe estimate = sum(required ingredient quantity x current effective
  unit cost). Platter estimate = sum(component dish estimate x exact component
  quantity), including fractions. Estimated unit profit = current price minus
  estimate. Percentage margin = unit profit / current price x 100, rounded to
  two decimals when price is positive. Decimal values retain precision/scale
  through serialization. These estimates exclude wages, overhead, discounts,
  other expenses and historical ingredient costs.
- Missing recipes, empty platters, unsafe references, nonpositive component
  quantities and zero/negative ingredient costs are explicitly incomplete.
  Incomplete estimates do not become high-profit rankings: unit profit/margin
  are withheld and rankings use only complete costs. An estimated raw cost can
  still be shown as incomplete rather than silently replaced with an invented
  figure.
- The existing Menu cost service currently reads shared Ingredient definition
  values rather than branch IngredientStock overrides. This behavior is reused
  and disclosed. A fixture with definition cost 0.25 and branch override 0.75
  confirms that the Menu result follows 0.25. It can therefore differ from an
  Inventory valuation tool; this implementation does not change that service.
- Selling availability follows existing stored stock/manual flags and, for
  production dishes, positive current branch prepared portions. Diagnostic
  shortages or missing components can expose stale flags, but tools do not
  recalculate/write availability. Recipe stock is about preparing another
  portion; it does not remove already prepared portions from sale. Platter
  checks do not guarantee sufficient multiplied ingredients for arbitrary
  quantities.
- Availability counts use one reason per product: available, manual hiding,
  production sold out/no batch, stock shortage, other. Catalogue totals include
  uncategorized products; separately labeled unfiltered UI totals exclude them.
  A filtered product type is explicitly identified in the evidence basis, and
  availability type groups omit types excluded by that filter. A dish-only zero
  platter count does not establish that the restaurant has no platters.
- Effective routing uses the active branch default before a shared default.
  Assigned inactive stations follow actual application routing. Platters use
  their own station, not separate component stations. Station status/counts are
  configuration, not workload or preparation-speed evidence. The assignment
  service supplies only the current user's filter, not a complete staff roster.
- Production is current mutable per-dish batch state, with no midnight reset or
  reliable historical batch ledger. Net prepared consumption = produced minus
  remaining; it is not completed/paid sales or measured waste. No-batch rows have
  null quantities, distinct from a zero remaining balance. Batch clearing,
  corrections and cancellation behavior prevent historical reconstruction.
- Reviews are opinions, not verified purchases or proven issue resolution.
  Average rating is over the entire matching population. Low ratings are 1-2,
  high ratings 4-5; every 1-5 distribution bucket is returned. Response counts
  mean a nonempty reply exists. There is no direct platter-review foreign key.
- Sales use Completed/Delivered orders, non-cancelled product lines and **order
  creation** time. Gross = quantity x `price_at_order`, with the report's current
  product price fallback only when the saved price is null. Order percentage
  discount is attributed to product gross; normalization/rounding and the
  existing aggregate discount cap are reused. Net revenue = gross minus
  attributed discount. Fallback rows/units and invalid percentages are flagged.
  Delivery/reservation charges are excluded; platter components are not counted
  as independent sales.
- Distinct orders are counted across matching lines, never summed across product
  rows. Average realized price = net revenue / units. Average revenue per selling
  product uses distinct positive-selling products, not all configured products.
  Revenue shares are shares of the authorized filtered population, not profit.
  Bottom rankings use positive-selling products; optional zero-sale rows remain
  available separately. Per-period rounding differences are returned explicitly.
- Sales category/name labels are current, not historical snapshots. Product
  deletion cascades can erase historical lines. Malformed dual/empty product
  targets and inaccessible targets are excluded with period-level counts and a
  completeness flag. Missing/deleted data cannot be reconstructed.

All 29 tools are functional within these model limits. Unsupported historical
production, historical ingredient costs/category snapshots, direct platter
reviews and full staff rosters are not represented as populated capabilities.

## Capability Map

The compact runtime/static map has 10 domains, 78 existing document entries and
77 tool entries: original 48 plus 20 Restaurant, 3 Operations, 2 Administration
and 4 Finance tools. Finance has 9 total tools including the 5 existing Expense
tools. Dashboard, HR and Payroll remain documentation-only.

Each new entry supplies full input parameters, concise purpose/returns and
knowledge IDs. Full output schemas stay server-side for validation. The final
compact UTF-8 map is 135,807 bytes. Static and runtime maps are checked for exact
equality. The frozen original-48 contract/catalogue baseline is not rewritten.

## Verification

Commands run from `backend/backend`, using the workspace virtual environment:

```powershell
python manage.py test business_analyst inventory contractors expenses menu reports --settings=business_analyst.tests.settings --noinput --verbosity=1
python manage.py test business_analyst.tests.test_menu_tools business_analyst.tests.test_capability_map business_analyst.tests.test_documents business_analyst.tests.test_engine --settings=business_analyst.tests.settings --noinput --verbosity=1
```

The broad run completed 241 tests: 237 passed, 4 explicitly opted-in live tests
skipped, in 373.684 seconds. This preceded the final trend-label regression and
prompt clarifications. An intermediate focused run passed 58 tests. The focused
command above then passed all 71 tests in 162.512 seconds, including all 44 Menu
tests present at that point, compact-map/document checks and the engine suite.

After the last filtered-population clarification, 15 targeted tests passed in
31.381 seconds: execution/output validation of all 29 handlers, the new
filtered-dish/platter regression, the existing category/type breakdown test and
all 12 engine tests. There are now 45 Menu tests in the file. No failing offline
test remains. `manage.py check` reported no issues; Python syntax and
`git diff --check` also passed. Existing image-less model signal messages in test
output did not fail the tests.

Coverage includes all 29 handler contracts and read-only batch execution; original
48 contract/document fingerprints; shared/branch/foreign isolation; fresh actor
and forged/stale-context rejection; object-policy denial; independent data-source
permissions; customer privacy; multilingual/ambiguous names; bounded child pages
with full totals; fractional/Decimal costs; missing/stale configuration;
production/no-batch states; routing defaults; inclusive Kabul dates; report
parity, snapshots, discounts, cancellation and distinct orders; zero sales;
cross-period/category analytics; malformed references; SQL write blocking; and
real ConversationService persistence/citation handling with a scripted provider.
The scripted mixed-domain turn uses 2 model calls, 1 batch, 8 operations and 4
verified tool citations.

### Real DeepSeek evaluation

These runs use `deepseek-flash`, reasoning `none`, thinking disabled, the existing
provider transport and an isolated synthetic database. No real restaurant
database was used. Only evaluation timeouts were raised (60-second provider /
180-second turn); production configuration and model-call architecture are
unchanged. Relative-date context was fixed to 1 November 2026 in Kabul.

The initial 16-turn run passed 14 protocol/fact checks. Its two lookup failures
led to explicit non-production dish states and unique partial-name resolution.
The complete second run passed all 16 scenarios with successful operations,
valid current-turn citations and expected fixture facts. This is not a claim that
every sentence of model prose is automatically checked for entailment.

| # | Scenario | Expected synthetic result / check |
|---|---|---|
| 1 | Available dishes | Chicken Burger, French fries, Qabuli and Tea; 4 dishes. |
| 2 | Chicken Burger full profile | Price 120, cost 13.50, estimated unit profit 106.50; recipes/routing. |
| 3 | Qabuli recipe | Rice 0.300 kg per portion. |
| 4 | Dishes using rice | Six configured dish recipes; exact quantities, not actual consumption. |
| 5 | Platters containing French fries | Family Platter, fractional component quantity preserved. |
| 6 | Oil dish unavailable | Ingredient oil stock shortage; no guessed batch/sales explanation. |
| 7 | Prepared portions | 7 currently remaining. |
| 8 | Highest dish unit profit | Qabuli at 144 AFN; incomplete costs excluded. |
| 9 | Missing recipes | Recipe missing and Uncategorized. |
| 10 | Grill station products | Chicken Burger; actual station configuration/routing. |
| 11 | Burger feedback | Fresh/cold opinions, 2 reviews, no customer identity fields. |
| 12 | October review count | 4, average 3/5, 2 replies; inclusive Kabul dates. |
| 13 | September top dishes | Tea 2 units / Burger 1 unit; period-specific figures. |
| 14 | October dishes versus platters | Dish net 370, platter net 225, combined 595 AFN; 2 distinct orders. |
| 15 | Highest-revenue category | Meals, 815 AFN across all history. |
| 16 | Estimated versus financial profit | Current recipe estimates exclude wages/overhead and cannot establish actual historical net profit. |

The full second run used 35 model calls and 18 batches across 16 turns. Thirteen
turns used the normal 2 calls / 1 batch; two needed additional evidence and one
used the existing answer-validation repair. Observed turn times were 7.36-18.02
seconds. Every model function call was `retrieve_business_context`.

Manual answer review found dish/platter scope mixing, an Inventory stock flag
mistaken for selling availability, a monthly trend label mistaken for an event
date, a wrong currency word and an inherited UI date warning. The final prompt
guidance and explicit review trend granularity address these interpretations
without changing old tool contracts or adding model calls. The availability
payload now also explicitly labels filtered types and omits excluded type groups
instead of presenting a misleading all-zero group.

Four interpretation follow-ups (cases 1, 4, 8, 12) passed their numeric/source
checks, but manual review still caught an unsupported zero-platter claim and an
obsolete UI date warning. Later scope/date checks corrected the warning; a
presence-only test initially also rejected a valid sentence explaining that
platters were excluded. The test was refined to reject actual false absence
claims. Manual review caught a further unsupported platter statement, which led
to the explicit population metadata and regression above. The final available-
dishes check passed in 10.223 seconds, with the correct four dishes and no false
platter absence claim (2 calls / 1 batch). The final October comparison check
passed in 10.052 seconds and correctly separates unit averages from period totals
(2 calls / 1 batch). These follow-ups are not a second full 16-case run under the
last prompt revision.

The latest answer for each of the 16 representative cases passes the automated
fact/operation/citation checks (34 model calls / 18 batches combined across those
selected turns). They come from the full run plus the explicitly identified
follow-ups. Manual review still records two wording issues in unrepeated answers:
case 10 calls 11 fallback **products** "dishes", and case 16 describes historical
"prices" too broadly instead of distinguishing saved selling prices from current
recipe costs. Some responses also volunteer more commentary than requested.
These are model answer-quality limits, not incorrect selector totals. Citation
validity alone does not guarantee that every sentence is supported.

Local raw evidence: `artifacts/business_analyst_menu/live.json` (initial run),
`live.final.json` (complete 16-turn rerun), `live.followup.json` (four interpretation
checks), `live.date_scope.json` and `live.scope.final.json` (scope/date iterations),
`live.comparison.final.json` and `live.availability.final.json` (last targeted
checks). They contain selections, validated tool evidence, answers, sources, usage
and call timings. `verification_summary.json` and `latest_review.md` identify the
latest selected answer for each case and separate automated checks from manual
observations; intermediate model failures have not been overwritten.

Remaining limits: current mutable snapshots are not historical accounting;
stored availability can be stale; shared cost overrides follow the existing Menu
service; and model prose remains probabilistic. Backend citation validation
checks authorized source identity/provenance, not every sentence's meaning.
These limits are kept separate from passing numeric, access and schema checks.
