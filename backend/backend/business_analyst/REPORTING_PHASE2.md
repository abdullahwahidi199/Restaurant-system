# Advanced Reporting Phase 2: Operational Intelligence and Flexible Analytics

Phase 2 adds nine read-only tools to the existing `reporting` domain. The
Business Analyst layer owns contracts and dispatch; database aggregation lives
in `system/reporting_selectors.py` and the controlled metric planner lives in
`system/analytical_reporting.py`.

## Registered tools

1. `get_order_peak_hours_report`
2. `get_menu_profitability_estimates`
3. `get_purchase_cost_intelligence_report`
4. `get_inventory_cost_analysis_report`
5. `get_staff_performance_report`
6. `get_staff_compensation_report`
7. `get_branch_comparison_report`
8. `get_reporting_data_quality`
9. `run_analytical_report`

The production registry now contains 155 tools. All Phase 1 IDs remain
unchanged and the normal selection/execution path still uses the existing two
model requests and batch executor. No metric discovery or query-generation
model request was added.

## Files created or modified

New implementation files:

- `system/reporting_selectors.py` — the eight specialized operational reports.
- `system/analytical_reporting.py` — metric catalogue, compatibility validation
  and deterministic analytical planner.
- `business_analyst/tests/test_reporting_phase2.py` — isolated Phase 2 fixtures
  and cross-tool/security tests.
- `business_analyst/REPORTING_PHASE2.md` — this implementation report.

Updated integration files:

- `business_analyst/reporting_tools.py` — nine contracts, dispatch and
  server-owned source-permission dependencies.
- `business_analyst/README.md` — registry count and Phase 2 documentation link.
- `docs/ai_knowledge/restaurant_admin_knowledge_pack/business_ai_capability_map.json`
  — the existing reporting domain now declares all 16 reporting tool IDs.
- Existing capability, schema, metadata, document and domain registration tests
  were updated from 146 to 155 tools. No business model or migration changed.

## Reused authoritative calculations

| Phase 2 area | Reused implementation |
|---|---|
| Peak hours and staff order roles | `OrdersQueries.order_queryset`, `order_annotations`, `metrics`, Completed/Delivered `SUCCESS` definition |
| Menu profitability | `MenuSalesQueries.rows` historical price/discount attribution and `MenuQueries.cost` dish/platter cost completeness |
| Purchase intelligence | `InventoryQueries.filtered_lines(history=True)` recognized-purchase scope and saved invoice-line quantities/prices/charges |
| Inventory cost analysis | `InventoryQueries.positions`, `filtered_movements`, `filtered_lines`, current stock status/value annotations |
| Staff performance | `OrdersQueries` role associations and `HRPayrollQueries.attendance_queryset` |
| Compensation | `HRPayrollQueries.payroll_queryset`, `payroll_values`, payment/advance querysets and finance-recognition rules |
| Branch comparison | Existing order charge annotations, payroll earned-cost annotation, saved AFN expense, recognized invoice and current balance rules |
| Data quality | Menu cost completeness, inventory unknown-position semantics and procurement draft recognition |
| Flexible finance metrics | Phase 1 `_financial_metrics` for estimated gross/net profit; independent domain aggregation for ordinary, contractor and payroll expense |

## Approved analytical metrics

The Python-owned `METRIC_REGISTRY` is the single catalogue used for validation,
execution metadata and initial Capability Map parameter enums.

| Family | Metrics | Supported dimensions | Supported filters |
|---|---|---|---|
| Orders | `successful_order_revenue`, `successful_order_count`, `total_order_count`, `cancelled_order_count`, `average_successful_order_value`, `successful_items_quantity` | day, week, month, branch, order type, order status | order type, order status, authorized branch IDs |
| Menu | `menu_net_sales_revenue`, `menu_sold_quantity`, `menu_estimated_cogs`, `menu_estimated_gross_profit` | product, product category | product type/ID/name, category ID |
| Finance | `ordinary_expense` | day, week, month | none |
| Finance | `contractor_expense` | day, week, month, contractor | contractor ID/name |
| Finance | `payroll_expense` | day, week, month, employee role | employee role |
| Finance | `estimated_gross_profit`, `estimated_net_profit` | day, week, month | none |
| Procurement | `purchase_charges`, `purchased_quantity` | ingredient, supplier, day, month | ingredient and supplier IDs/names |
| Procurement settlement | `supplier_payment_amount` | supplier, day, month | supplier ID/name |
| Inventory movement | `recorded_consumption_quantity`, `recorded_waste_quantity` | ingredient, day, month | ingredient ID/name |
| Inventory current state | `current_stock_value` | ingredient, branch | ingredient ID/name, authorized branch IDs |
| HR | `attendance_record_count` | employee role, day, month | employee role |
| Payroll settlement | `salary_payment_amount`, `salary_advance_amount` | employee role, month | employee role |

Every metric definition includes its unit, value type, event/current-state basis,
aggregation rule, permission source and limitations. A request is limited to six
unique metrics, two unique dimensions and 200 returned groups.

### Deliberately unsupported combinations

- Current stock value cannot be mixed with period activity or requested with a
  date range. It is a present-state value, not a historical time series.
- Purchased, consumed and wasted quantities require the ingredient dimension or
  a single ingredient filter. Quantities in unlike units are never combined.
- Menu COGS/profit estimates do not expose a time dimension because the current
  recipe cost is not a historical cost snapshot. Product/category grouping is
  supported and incomplete cost values remain null.
- Arbitrary fields, model names, ORM lookups, SQL, expressions and code are not
  accepted. The filter object is closed and allowlisted.
- Metrics reject any dimension or filter not declared by every requested
  metric. Different domains are aggregated independently and merged only on
  explicit shared grouping keys.
- A sort metric must be one of the requested metrics. Multiple temporal
  dimensions in one request are rejected.

## Branch comparison metrics

The specialized branch report supports successful revenue/count/average value,
estimated COGS/gross/net profit, ordinary/contractor/payroll expense, current
stock value, recorded waste cost, current supplier/contractor liabilities and
current outstanding salaries. Every branch ID is checked against the current
staff member's authoritative available-branch queryset.

Cost-derived branch metrics become null when that branch has incomplete recipe
coverage. They are not ranked as if unknown cost were zero, and the combined
cost-derived total is also null if any included branch is incomplete.

## Analytical examples

Daily order metrics:

```json
{
  "metrics": ["successful_order_revenue", "successful_order_count"],
  "date_from": "2026-10-01",
  "date_to": "2026-10-31",
  "dimensions": ["day"],
  "sort": {"metric": "successful_order_revenue", "direction": "desc"},
  "limit": 50
}
```

Compatible cross-domain monthly metrics:

```json
{
  "metrics": ["successful_order_revenue", "payroll_expense", "contractor_expense"],
  "date_from": "2026-05-01",
  "date_to": "2026-10-31",
  "dimensions": ["month"],
  "limit": 12
}
```

Current stock by ingredient (no period is permitted):

```json
{
  "metrics": ["current_stock_value"],
  "dimensions": ["ingredient"],
  "limit": 50
}
```

The response contains `metric_metadata`, complete-query `totals`, bounded
`rows`, `total_group_count`, `returned_group_count` and `truncated`. A row has
two maps: approved `dimensions` and requested `metrics`. Totals are computed
before the visible row limit.

## Capability Map impact

Measured as compact UTF-8 JSON for an Admin-visible map:

| Artifact | Phase 1 | Phase 2 | Change |
|---|---:|---:|---:|
| Registered tools | 146 | 155 | +9 |
| Runtime Capability Map | 261,401 bytes | 279,580 bytes | +18,179 |
| Stage 4 shared-input projection | 159,646 bytes | 174,927 bytes | +15,281 |
| Checked-in source catalogue | 255,795 bytes | 254,421 bytes | -1,374 |

The source catalogue decreased because it was losslessly compacted while the
nine IDs and selection hints were added. It remains below the enforced 256,000
byte loader limit. Runtime contracts still come only from the authoritative
registry and reconstruct exactly.

## Security and performance

- Reporting authorization expands each tool to its existing source-operation
  policies. Flexible analytics expands permissions per requested metric.
- Payroll, staff, supplier, contractor, menu-cost and inventory access remain
  independent. An unauthorized metric fails closed rather than returning zero.
- Multi-branch requests independently validate every branch and never include
  unauthorized names, totals or differences.
- Hour, weekday, purchase, movement, payroll and most analytical groups execute
  as database aggregates. Menu products and branch recipe costing merge compact
  per-product aggregates in Python; raw cross-domain transaction rows are never
  joined together.
- Pagination limits visible groups only. Full authorized totals are calculated
  before limiting rows.

## Verification

- 333 deterministic Business Analyst tests passed in one run. All live-provider
  modules were explicitly excluded.
- The ten Phase 2 functional tests passed again after the final hardening review;
  the source-policy and mocked two-call workflow tests also passed.
- Django system checks passed.
- `makemigrations --check --dry-run` reported no changes.
- Capability reconstruction, selection metadata, cross-branch denial, metric
  permission denial, output validation and the existing two-request/one-batch
  workflow all passed.
- No live DeepSeek request was made; provider transport logs in the suite came
  from deterministic mock transports.

## Known data limitations

- Historical recipe/component cost snapshots are not available. Menu and profit
  COGS are current-cost management estimates.
- Successful-order revenue is not verified cash collection.
- Current stock cannot reconstruct historical stock balances.
- Waste uses preserved movement cost where present; any current-cost estimate is
  labeled separately.
- Attendance status records do not establish worked hours. Order associations do
  not establish preparation, collection, commission or causal productivity.
- Purchase unit-price comparisons preserve stored units; no unsupported unit
  conversion is invented.
- Current liabilities are current state and are not backdated into period
  reports.

No Phase 1 calculation defect was identified. Expected differences arise from
explicit date bases and from applying current recipe costs to historical sales;
the new reports disclose those bases rather than forcing false reconciliation.
