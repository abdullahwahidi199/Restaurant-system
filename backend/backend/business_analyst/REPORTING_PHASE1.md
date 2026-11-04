# Advanced Reporting Phase 1: Financial Intelligence

Phase 1 adds seven read-only tools in the `reporting` capability domain. They
compose the existing domain selectors and preserve the normal two-model-call,
one-batch workflow. No migration, model, write operation, export generator,
dashboard tool, or additional model-provider request was added.

## Registered tools

| Tool | Intended selection |
|---|---|
| `get_financial_performance_report` | Complete period revenue, costs and estimated profit |
| `get_financial_cost_breakdown` | Cost shares and bounded contributing subcategories |
| `get_financial_obligations_report` | Current supplier, contractor and approved salary debt |
| `get_financial_cash_activity_report` | Sales inflow proxy versus recorded/assumed outflows |
| `get_profit_trend_report` | Daily, Monday-weekly or monthly estimated profit |
| `compare_reporting_periods` | Compatible financial metrics plus successful-order revenue, count and average across two explicit periods |
| `get_business_reconciliation_report` | Focused explanation of related totals that differ |

All tools use the trusted active branch. The current Business Analyst principal
does not expose a model-controlled branch override, so no `requested_branch_id`
or `all_branches` argument is accepted. Cross-domain authorization fails closed:
the user must pass every existing source operation policy required by the report.

## Selector and calculation reuse

| Financial component | Authoritative reuse | New `system` composition |
|---|---|---|
| Successful order revenue and charge components | `OrdersQueries`, including Completed/Delivered, discount, delivery and eligible reservation rules | Selects the exact safe successful-order cohort and combines it with other sources |
| Estimated COGS | Existing recipe records and `get_effective_cost_per_unit` | One complete authorized order-item/recipe pass, current-cost estimate, missing-recipe and unsafe-relation coverage |
| Waste | `InventoryQueries.filtered_movements` | Aggregates absolute waste quantity × recorded/current ingredient cost |
| Ordinary expenses | `ExpenseQueries.filtered` | Sums saved `amount_afn` once and builds bounded name groups |
| Contractor expense and balances | `ContractorQueries` | Non-draft invoice-date expense plus current account/provider/invoice representations |
| Payroll expense, balances, payments and advances | `HRPayrollQueries` and `payroll_values` | Finance recognition basis, current approved outstanding, and separate transaction-date activity |
| Supplier charges, balances and payments | `InventoryQueries` procurement methods | Net-first, per-supplier and per-invoice representations remain separate |
| Menu sales | `MenuSalesQueries` | Reconciles net menu sales with discounted delivery/reservation components |
| Trends, comparison and reconciliation | All sources above | Shared period metrics, zero-filled Kabul groups, comparison math and focused explanations |

The new database selector is `system/selectors.py`, as required. Business Analyst
registration and schemas are in `business_analyst/reporting_tools.py`.

## Capability map size

Measured with the registry after adding Phase 1; “before” removes only the new
reporting domain from the same registry so existing 139-tool contracts are held
constant.

| Representation | Before | After | Change |
|---|---:|---:|---:|
| Expanded runtime map (`json_bytes`) | 252,972 bytes | 261,401 bytes | +8,429 |
| Stage 4 domain-shared model map | 152,016 bytes | 159,646 bytes | +7,630 |
| Registered tools | 139 | 146 | +7 |
| Domains | 10 | 11 | +1 |
| Checked-in snapshot file | 254,820 bytes | 255,795 bytes | +975 |

The snapshot keeps only IDs and short selection hints for the new domain; the
registry supplies canonical descriptions, full input contracts, return metadata
and server-side output schemas. The snapshot remains below the existing 256,000
byte loader limit.

## Example calls and representative synthetic outputs

```json
{"tool_id":"get_financial_performance_report","parameters":{"date_from":"2026-01-01","date_to":"2026-01-31"}}
```

```json
{"report_type":"financial_performance","currency":"AFN","metrics":{"successful_order_revenue":"248.00","estimated_cogs":"40.00","estimated_net_profit":"-182.00"},"coverage":{"cogs_complete":false,"missing_recipe_product_count":1}}
```

```json
{"tool_id":"get_financial_obligations_report","parameters":{"include_details":true,"detail_limit":5}}
```

```json
{"report_type":"financial_obligations","combined_current_outstanding_obligations":"260.00","categories":[{"category":"supplier_payables","amount_afn":"90.00"},{"category":"contractor_payables","amount_afn":"60.00"},{"category":"approved_net_salaries","amount_afn":"110.00"}]}
```

```json
{"tool_id":"compare_reporting_periods","parameters":{"period_a_date_from":"2026-02-01","period_a_date_to":"2026-02-28","period_b_date_from":"2026-01-01","period_b_date_to":"2026-01-31","metrics":["successful_order_revenue","successful_order_count","average_successful_order_value"]}}
```

```json
{"comparisons":[{"metric":"successful_order_revenue","unit":"AFN","period_a_value":"0.00","period_b_value":"248.00","absolute_difference":"248.00","percentage_change":null,"direction":"increase"},{"metric":"successful_order_count","unit":"count","period_a_value":0,"period_b_value":2,"absolute_difference":2,"percentage_change":null,"direction":"increase"},{"metric":"average_successful_order_value","unit":"AFN","period_a_value":"0.00","period_b_value":"124.00","absolute_difference":"124.00","percentage_change":null,"direction":"increase"}]}
```

```json
{"tool_id":"get_business_reconciliation_report","parameters":{"reconciliation_type":"supplier_liabilities"}}
```

```json
{"measures":[{"name":"net_supplier_account_liability","value":"90.00"},{"name":"sum_floored_supplier_balances","value":"100.00"}],"comparisons":[{"difference":"-10.00","expected_to_match":false}]}
```

## Irreducible record limitations

- Successful-order revenue is a sales-based inflow proxy; there are no verified
  customer collection transaction records for an accounting cash statement.
- Recipe COGS and fallback waste values use current ingredient costs. The models
  do not preserve historical recipe versions or realized inventory layers.
- Missing recipes cannot be inferred as intentional zero cost; reports expose
  them as incomplete coverage.
- Current supplier, contractor and salary balances cannot be reconstructed as
  reliable historical period-end snapshots from mutable current records.
- Ordinary expenses carry the existing paid-on-expense-date assumption; there is
  no separate ordinary-expense settlement ledger.
- Supplier/provider payments can create legitimate account-, provider- and
  invoice-level floor differences. Those representations are never added.
- Payroll expense, net salary, payments, advances and outstanding balances have
  different recognition/event dates and are not expected to equal one another.
- Purchase invoices and stock movements have different populations and event
  dates. Linked movements are not added to invoice charges a second time.
- Estimated profit excludes unrecorded activity and accounting items not modeled
  here, including tax, depreciation, financing and verified bank/cash balances;
  it is not audited profit.
