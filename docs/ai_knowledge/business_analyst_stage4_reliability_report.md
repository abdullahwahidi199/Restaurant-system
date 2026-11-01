# Business Analyst Stage 4 — Capability Description and Reliability Report

Date: 2026-11-02  
Timezone: Asia/Kabul  
Production representation retained: Stage 3 domain-parameter hybrid

## Outcome

Stage 4 corrects ambiguous AI-facing descriptions and return summaries without changing any tool ID, input/output schema, handler, selector, calculation, authorization policy, documentation source, or orchestration rule.

The authoritative registry still contains 139 tools across 10 domains and references 78 documents. Nineteen tools received reviewed metadata-only changes. Exact duplicate descriptions fell from four groups to zero. Exact duplicate return summaries fell from eight groups to two list families whose individual descriptions already state their distinct filters.

The Stage 3 hybrid remains the selected production format. After the clearer metadata is included, it is 152,016 bytes: 100,956 bytes (39.908%) smaller than the complete inline map and 55,225 bytes (26.648%) smaller than the Stage 2 shared-complete-schema map.

No Dashboard or Finance capability was added. No model call, schema-fetch operation, frontend behavior, database model, permission, business formula, or overall orchestration was changed.

## Audit method

Descriptions were checked against the actual dispatch method, selector branches, effective input and output schemas, calculations, source permission classes, and existing behavioral tests. Tool names alone were not treated as evidence.

The audit established these important facts:

- `get_menu_item_details` and `get_menu_item_summary` execute the same dish profile selector with identical schemas, output, documents, and source permissions. The same is true for the two platter tools. The details IDs are now explicitly identified as compatibility aliases; the summary IDs are the primary selection IDs.
- `get_orders_summary`, status, type, charges, and fulfillment execute the same complete all-status analytical envelope. Their metadata now states the intended analytical focus without claiming different calculations. `get_order_sales_summary` is materially different: the selector restricts its population to current Completed/Delivered orders.
- All three reservation summaries execute the same comprehensive booking calculation with identical schemas, output, and permissions. Their metadata now distinguishes primary, financial-intent, and guest-demand-intent IDs while disclosing that they share the comprehensive result.
- `get_payroll_records_summary` and `get_payroll_status_summary` use the same comprehensive cohort. `get_payroll_cost_summary` restricts to Approved/Paid and defaults to finance-recognition dates. `get_outstanding_salaries_summary` restricts to Approved records with a positive current balance.
- `get_staff_attendance_summary` requires resolution of one employee in the selector. `get_attendance_summary` does not. Their previous shared description obscured this real behavioral difference.
- Inventory, Procurement, Contractors, Expenses, Menu sales, production, feedback, and the remaining HR/Payroll tools already distinguished their record scope, date basis, financial meaning, or effective output. Their metadata was not changed.

No genuine implementation/description defect requiring a business-logic change was found. The remaining aliases are existing contracts and were retained.

## Metadata corrections

The following 19 IDs received description and return-summary corrections:

- Menu: `get_menu_item_details`, `get_menu_item_summary`, `get_platter_details`, `get_platter_summary`.
- Orders: `get_orders_summary`, `get_order_status_summary`, `get_order_type_summary`, `get_order_sales_summary`, `get_order_charges_summary`, `get_order_fulfillment_summary`.
- Reservations: `get_reservations_summary`, `get_reservation_financial_summary`, `get_reservation_guest_demand_summary`.
- HR: `get_staff_attendance_summary`, `get_attendance_summary`.
- Payroll: `get_payroll_records_summary`, `get_payroll_cost_summary`, `get_outstanding_salaries_summary`, `get_payroll_status_summary`.

The reviewed strings have a dedicated SHA-256 fixture. Prior contract fixtures continue to fingerprint schemas, knowledge IDs, outputs, and every untouched metadata field; only `description` and `returns` for this explicit allowlist are exempted from the older snapshots.

## A/B/C static measurements

All values use deterministic compact UTF-8 JSON. Approximate tokens are `ceil(character count / 4)`, not DeepSeek tokenizer output.

| Format | Stage 3 map | Stage 4 map | Metadata delta | Approx. Stage 4 map tokens | Mocked first wire payload |
|---|---:|---:|---:|---:|---:|
| A — complete inline | 251,987 B | 252,972 B | +985 B | 63,243 | 295,710 B |
| B — shared complete schemas | 206,256 B | 207,241 B | +985 B | 51,811 | 243,252 B |
| C — domain parameter hybrid | 151,031 B | 152,016 B | +985 B | 38,004 | 182,026 B |

The clarity improvement adds about 246 estimated tokens to the first selection request. It does not change the savings contributed by schema sharing:

| Comparison | Bytes saved by C | Reduction | Approx. map tokens saved |
|---|---:|---:|---:|
| C versus A | 100,956 | 39.908% | 25,239 |
| C versus B | 55,225 | 26.648% | 13,807 |

The source knowledge-pack file remains 254,820 bytes and was not edited. Runtime metadata continues to come from the authoritative backend registry.

## Schema and registry integrity

Expansion of A, B, and C reconstructed the full current tool metadata exactly for every one of the 139 IDs. There were no missing IDs, extra IDs, unresolved references, or reconstructed-schema mismatches.

The retained Stage 2/3 structure is:

- 139 complete authoritative tool schemas.
- 108 unique complete schemas in the Stage 2 global definition table.
- 110 referenced domain-local complete schemas in Stage 3.
- 1 intentionally inline Stage 3 schema (`get_contractor_summary` hybrid fallback).
- 239 shared field definitions and 1,163 field-alias occurrences.

Backend validation still uses each original complete registered schema. The compact formats remain projections from that registry, never independent validation sources.

## Request pipeline and synthesis context

The two-stage path is unchanged:

1. The initial selection request receives the full selected A/B/C Capability Map and the single `retrieve_business_context` function.
2. A normal successful retrieval is followed by a synthesis request containing the system/date context, original question/history, selected-tool metadata, retrieved documents/tool evidence, evidence IDs, citation rules, and response constraints.
3. The synthesis request does not receive the full Capability Map.
4. A genuine selection retry continues to receive the full map under the existing engine rules.

An offline status-summary turn used two requests and one cited tool result in all formats. The synthesis request contained zero full maps and one selected-tool metadata block. The clearer status metadata increased that selected block by 58 wire bytes:

| Format | Previous selected metadata final payload | Stage 4 final payload | Full-map count |
|---|---:|---:|---:|
| A | 19,549 B | 19,607 B | 0 |
| B | 19,802 B | 19,860 B | 0 |
| C | 20,113 B | 20,171 B | 0 |

No Stage 4 model request was added. Normal execution remains two logical model calls; retries and answer repairs retain their previous bounded behavior.

## Live DeepSeek comparison

The final Stage 4 live dataset used isolated synthetic records and four ambiguity-focused questions across A/B/C: Orders status, reservation guest demand, payroll cost/outstanding balances, and a complete Menu dish profile. It consumed 28 authorized physical attempts: 27 in the finalized 12-turn dataset and one interrupted attempt while converting the runner to resume rather than repay completed cases. The ledger ended at 396/400, leaving four attempts unused.

| Metric | A inline | B Stage 2 | C Stage 3 |
|---|---:|---:|---:|
| Completed turns | 4/4 | 4/4 | 4/4 |
| Requested fact checks passed | 3/4 | 4/4 | 4/4 |
| Behaviorally compatible successful selections | 3/4 | 4/4 | 4/4 |
| Turns with citations | 4/4 | 4/4 | 4/4 |
| Failed tool invocations | 2 | 1 | 0 |
| Argument-validation failures | 2 | 1 | 0 |
| Normal two-call turns | 3/4 | 2/4 | 4/4 |
| Logical model calls | 9 | 10 | 8 |
| Answer repairs | 0 | 1 | 0 |
| Mean initial prompt tokens | 66,847.25 | 54,676.25 | 41,185.25 |
| Initial cache-hit tokens | 201,856 | 165,504 | 125,184 |
| Initial cache-miss tokens | 65,533 | 53,201 | 39,557 |
| Median turn latency | 5,243.523 ms | 6,887.746 ms | 5,179.485 ms |

The actual paired mean initial-token savings were 25,662 tokens for C versus A and 13,491 for C versus B. Every transmitted map expanded exactly to the authoritative registry.

The live limitations are material:

- One A-format Orders turn selected the correct status tool but supplied invalid arguments twice. The final response safely stated the limitation and invented no figures. B and C selected the same intended tool with valid arguments and correct grounded answers.
- One B-format reservation turn supplied unsupported `group_by`, then successfully repaired the invocation. A and C succeeded on the first batch.
- All reservation-demand turns selected the primary comprehensive `get_reservations_summary`, not `get_reservation_guest_demand_summary`. Because the two tools have identical selectors, schemas, outputs, permissions, and comprehensive guest-demand fields, all three final answers were correct. The clarified alias did not cause exact semantic-alias selection.
- One B Menu answer required a response repair; its tool selection and invocation were valid.
- This Stage 4 live sample is one repeat per question/format. It is evidence, not a statistical reliability guarantee.

The already-authorized Stage 3 dataset remains relevant for unchanged domains: 39 A/B/C turns covered Orders, Inventory, Payroll, Contractors, Finance, mixed batching, Menu, details, and documentation. It had 39/39 requested fact checks, citations in 39/39, and no tool-operation or argument-validation failures. Stage 4 did not alter schemas, handlers, or descriptions in Inventory, Contractors, Expenses/Finance, or Procurement, so those results were not repurchased.

No currency cost is reported. DeepSeek returned token/cache usage and latency, but no billed amount or authoritative account price was available.

## Caching

System prompts, ordering, schema aliases, and JSON serialization remain deterministic. Stage 4 changes 985 bytes of the initial map, so the first request after deployment has a new prefix. Repeated identical requests can warm that new stable prefix, but provider caching is best-effort.

The live data confirms that cache hits occur but does not justify converting token savings directly into money. Both cache-hit and cache-miss tokens are reported above. Removing bytes and improving descriptions are not claimed to produce a fixed billing reduction.

## Deterministic verification

| Verification | Result |
|---|---|
| Focused Stage 4 behavior plus all schema-format tests | 22 passed |
| Pipeline, synthesis context, retries, provider repair, and capability-map tests | 37 passed |
| API, conversation history, lease/context and authorization-binding tests | 16 passed |
| Focused foreign-tenant, other-branch, salary/payment and cross-branch security tests | 10 passed |
| Broad Menu/Orders/Payroll/schema/capability run before metadata allowlist | 145 functional tests passed; two old metadata fingerprints correctly detected the intended changes |
| Django system check | No issues |
| Python compilation and `git diff --check` | Passed |

Coverage includes:

- Normal two-stage execution, documentation-only selection, tool batching, follow-up history, retry/repair context and citation grounding.
- Exact expansion of all A/B/C schemas and authoritative backend argument/output validation.
- Menu profile alias equivalence; order general/status/type/charges/fulfillment equivalence and sales restriction; reservation alias equivalence; payroll comprehensive/cost/outstanding distinctions; staff-specific attendance resolution.
- Foreign restaurant IDs, other-branch orders/lines, unsafe related records, branch-admin scope expansion, salary/payment permission separation, direct-ID/search oracles, null financial scope, cross-branch advance links, and mismatched payment/payroll employees.

The package-wide discovery command could not serve as the final deterministic aggregate because this checkout's `.env` enables historical opt-in live test modules after test settings load. The sandbox rejected those uncounted network attempts and the run was stopped. Explicit deterministic classes/modules listed above were used instead. The authorized ledger remained 396/400.

## Files and rollback

- `backend/backend/business_analyst/tools.py`: metadata-only corrections.
- `backend/backend/business_analyst/tests/stage4_metadata.py`: explicit permitted metadata-change allowlist.
- `backend/backend/business_analyst/tests/fixtures/stage4_tool_metadata.sha256.json`: reviewed Stage 4 metadata fingerprints.
- `backend/backend/business_analyst/tests/test_tool_metadata.py`: uniqueness, collision and contract-preservation checks.
- Existing Menu, Orders and HR/Payroll tests: behavioral equivalence and selector-scope assertions.
- `docs/ai_knowledge/measure_business_analyst_stage4.py`: reproducible offline A/B/C and synthesis measurements.
- `docs/ai_knowledge/business_analyst_stage4_measurements.json`: static measurements.
- `docs/ai_knowledge/summarize_business_analyst_stage4_live.py`: credential-free live summary generator.
- `docs/ai_knowledge/business_analyst_stage4_live_measurements.json`: provider measurements and limitations.

The existing Python-only `capability_format` switch still generates A, B, or C from the same authoritative registry for benchmarks and rollback. No second maintained registry was introduced. C remains the smallest verified representation and is retained as the default.
