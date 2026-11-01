# Stage 2: identical complete input schemas

Verified 2026-11-01, Asia/Kabul. Baseline commit: `0336f7b3` (Stage 1).

## Result

The initial AI-facing Capability Map falls from **251,987 to 206,256 bytes**:
**45,731 bytes / 18.15% smaller**. All **139 tools, 78 documents and 10 domains**
remain available in the first request. The registry retains every original
complete schema. There is no schema-discovery call and no new model-call step.

The current registry has **108 unique complete schemas**, **19 duplicate groups**
and **31 repeated occurrences** beyond the first copy. Fifty tools belong to those
duplicate groups; the other 89 schemas are singletons. Every tool uses a reference,
including tools with a unique schema, so the representation has one consistent
lookup format. The earlier approximate 252 KB to 203 KB estimate is superseded by
these repository measurements.

## Representation and authoritative validation

`input_schemas.compact_input_schemas()` runs at the model-request boundary. It
deep-copies the expanded catalog, stores each unique whole schema under `$defs`,
and replaces each tool's `parameters` object with a local pointer, for example:

```json
{"parameters":{"$ref":"#/$defs/p1"}}
```

The same map contains the complete definition at `$defs.p1`. Definitions are
whole input schemas with their properties, types, required fields, defaults,
enums, patterns, numeric/string/array limits, nested objects, additional-property
restrictions and all other keywords/annotations. No field fragments, domain
bundles, inheritance, external references or per-tool follow-up fetches are used.

Identity is deterministic compact JSON with recursively sorted object keys,
UTF-8 text and nonfinite numbers rejected. Arrays and values retain their original
order/type. Required/enum array permutations, annotation differences, `false`
versus `0`, and `1.0` versus `1` are conservatively kept distinct. The compiler
does not attempt broader semantic equivalence or discard less familiar keywords.

IDs `p1` through `p108` follow first occurrence in the existing catalog order.
Lookup uses complete canonical strings, avoiding truncated-hash collisions.
Definitions are appended to the catalog; document/domain/tool ordering and all
non-parameter metadata remain unchanged. A short explanation is appended once to
the system instructions, preserving the existing instruction prefix.

These pointers are inside the catalog text sent to the model. The provider's
native `retrieve_business_context` function definition remains unchanged. No new
provider JSON Schema feature or server-side reference resolver is required.

`DocumentRepository.capability_map()` and `ToolRegistry` still expose expanded
authoritative schemas. `Engine` keeps that expanded catalog locally, so Stage 1
synthesis retains selected-tool metadata with full inline parameters and no
dangling references. Initial selection, paginated continuation and repair requests
carry the compact self-contained map, including all definitions.

Backend dispatch still calls the original registry validation/default handling
and original handlers. The test that broadens a presented `page_size` maximum to
99,999 still receives `INVALID_PARAMETERS` when the actual executor is given
9,999: the registered maximum remains 50. Model-facing metadata cannot replace
backend validation or authorization.

The source `business_ai_capability_map.json` is unchanged. Shared definitions are
generated from the authoritative registered schemas, rather than maintained in a
second schema file.

## Measurements

[Offline measurements](business_analyst_stage2_measurements.json) were generated
from the current registry and verified by a second identical run.

| Measurement | Before | After |
|---|---:|---:|
| Source JSON file bytes | 254,820 | 254,820 |
| Compact AI-facing map bytes | 251,987 | 206,256 |
| Complete schema occurrences / stored definitions | 139 | 108 |
| Tools / documents / domains | 139 / 78 / 10 | 139 / 78 / 10 |
| Approximate map tokens | 62,997 | 51,564 |
| Representative first HTTP JSON payload bytes | 294,725 | 242,267 |
| Model calls for an ordinary successful turn | 2 | 2 |

The map reduction is **18.1482%**. The complete first HTTP JSON body falls by
**52,458 bytes / 17.80%**, including the new reference explanation. HTTP bytes use
the actual HTTPX serializer and exclude headers. Token estimates are
ceiling(decoded character count / 4), giving approximately **11,433 map tokens
saved**; they are not DeepSeek tokenizer or billing measurements.

Map SHA-256 values:

- Expanded: `8fed599dce208444cdd248a71c726823cad7ee087f84c4a81bf375ffe27c7cd8`.
- Shared complete schemas: `e9b502f3f3f0644c02dfa96f29082a3574ffe886b8bf26eb3b8794d98b3094bc`.

Reproduce without paid calls, credentials or project-database reads:

```powershell
& .\backend\backend\venv\Scripts\python.exe docs/ai_knowledge/measure_business_analyst_stage2.py --output artifacts/business-analyst-stage2/reproduced.json
```

The command uses isolated test settings and mocked HTTP transport. It reads the
Stage 1 prompt from Git for its control and generates both catalogs from the same
current authoritative registry. It reports all duplicate groups and their tool IDs.

## Equivalence and regression tests

**69 targeted tests passed**, 342.273 seconds, exit code 0, with no skips. After
strengthening nested-key ordering and the executor validation check, all **seven
Stage 2 tests passed again**, 12.293 seconds. `manage.py check` reports no issues.

The independent test reference reader expands every tool and compares the entire
reconstructed catalog against the original. Tests cover all 139 registered
schemas, all 78 documents, purposes, return descriptions, knowledge IDs, stable
ordering, exact scalar types, defaults, required fields, constraints, absence of
unresolved/unused references, collision-free IDs and copy isolation. Twenty-four
constraint/annotation/type/order variants remain distinct; changes only to
object-key order share one definition, including nested object-key order.

Representative Orders, Inventory, Payroll, Contractors and Expense schemas accept
the same valid arguments, apply the same defaults, and reject the same invalid
enums, date patterns, numeric/page limits, string lengths and scope fields. A real
service regression selects all five domains from references, executes their
original handlers with documents in one batch and finishes in two model calls.

Existing regressions verify initial complete selection, document access, mixed
batches/partial denial, pagination-to-another-tool selection, malformed arguments,
JSON/citation repair, identical whitespace retry payloads, transient thinking-mode
protocol, follow-ups, stale evidence, actual HTTP/audit agreement, JWT revocation,
owner/restaurant/branch/role isolation and all eight model/effort wire combinations.
Tests that inspect model-facing parameters now resolve the test-only reference
reader before comparing them; direct registry/catalog tests still inspect the
original complete schemas.

Local logs are `artifacts/business-analyst-stage2/focused-tests.log` and
`final-equivalence-tests.log`. Routine tests never invoke the live comparison.
Run the new equivalence/execution tests with:

```powershell
cd backend/backend
& .\venv\Scripts\python.exe manage.py test business_analyst.tests.test_input_schemas --settings=business_analyst.tests.settings
```

## Actual DeepSeek validation

The authorized allowance covered **60 Stage 2 HTTP attempts**. The session ledger
now conservatively counts **133/400**, leaving **267**. This includes prior Stage 1
usage; the new Stage 2 attempts were counted individually before transport.

All **28 live turns completed** against isolated synthetic SQLite data using
`deepseek-flash`, thinking disabled. The primary comparison covers six questions
twice per representation, reversing before/after order on the second repeat.
Four additional turns exercise explicit order IDs and Finance's schema-required
`expense_id`. The original service, handlers, authorization, persistence, provider
and audit ran; model choices were not scripted. No real restaurant records were
transmitted.

The [live measurements](business_analyst_stage2_live_measurements.json) contain
per-request sizes/hashes, actual usage/latency, selections, operation outcomes and
source verification, excluding credentials, full prompts, reasoning and record
contents. Raw synthetic results and the opt-in harness are preserved under
`artifacts/business-analyst-stage2/`.

| Question | Before HTTP calls | After HTTP calls |
|---|---|---|
| Delivered delivery orders with date, order and page filters | 2, 2 | 2, 2 |
| Active kg Low Stock inventory summary | 2, 2 | 3, 2 |
| Approved payroll overlapping October 2026 | 2, 2 | 2, 3 |
| Active contractors' January activity and current balance | 2, 2 | 2, 2 |
| January original-USD expenses and saved AFN amounts | 2, 2 | 2, 2 |
| Combined five-domain batch | 3, 2 | 3, 2 |
| Explicit order ID details | 2 | 2 |
| Required expense ID details | 2 | 2 |

Every turn used **one retrieval batch**. There were **zero operation/argument
validation errors**, zero schema-discovery calls and no unresolved reference
requests. Every full compact map in the actual requests independently expanded
to the complete original catalog. All five requested domains were covered in
each combined batch, with appropriate list/summary variants. Final citations
were successful current-turn evidence IDs; cited document hashes matched the
retrieved files.

There was one existing JSON repair before compaction, two after compaction, and
one existing whitespace transport retry after compaction. The rejected drafts
had an omitted citations field or an unescaped control character, rather than
schema-reference/parameter errors. These account for **29 before / 31 after**
physical calls across 14 turns per representation. Normal execution still uses
two logical calls; the code introduces no extra routing, discovery or expansion
call. The existing bounded repair/retry behavior is preserved.

Actual initial input usage decreased by **12,171 provider tokens for every paired
question**, including the instruction overhead. For example, Orders selection
fell from 66,672 to 54,501 tokens. This is the directly comparable input saving;
different evidence selections and generated outputs affect later requests.

## Cache and latency observations

| All 14 turns per representation | Before | After |
|---|---:|---:|
| Prompt tokens | 1,414,858 | 1,284,406 |
| Cache-hit input tokens | 1,363,456 | 1,177,856 |
| Cache-miss input tokens | 51,402 | 106,550 |
| Completion tokens | 5,570 | 6,268 |
| Median turn latency, ms | 5,904.015 | 5,718.398 |
| Total turn latency, ms | 86,558.625 | 96,454.475 |

The existing inline prefix was already warm. The first optimized Orders selection
reported 2,176 cache hits and 52,325 misses; its later repetition reported 54,272
hits and 229 misses. First-selection response latency was about 6.5 seconds on the first new
prefix versus 2.5 seconds on its warm repetition. DeepSeek documents matching
persisted prefixes and best-effort reuse in its [caching guide](https://api-docs.deepseek.com/guides/kv_cache/).

IDs, normalization and catalog ordering are deterministic; initial payload hashes
matched exactly for every repeated question/representation. No cache-busting IDs,
random schema order or extra caching API call were added. The format change warms
a new prefix; appending the explanation preserves the prior system-text prefix
as far as possible. The existing trusted-date placement and Stage 1 context
lifecycle remain unchanged.

The sample contains more uncached input and more generated/repair output after
compaction. Payload and initial-token reductions therefore do not establish a
billing saving for this run. Different tool/document selections and repairs also
affect timing; the sample is too small to establish a latency improvement.

## Scope and limitations

Production changes are the new presentation helper, its invocation in `Engine`,
and the brief system explanation. Registry validation/defaults, tool descriptions,
IDs, handlers, arguments, output validation, authorization, models, selectors,
business formulas, documentation and native provider function definitions are
unchanged. Dashboard tools and domain/field-level schema sharing were not started.

Live comparisons cover the Flash non-thinking mode; other model/effort combinations
have offline transport/protocol coverage. Citation identity and schema equivalence
do not certify every generated sentence. Existing answer-grounding limitations
described in Stage 1 remain, including possible overgeneralization from filtered
results. This stage preserves those inputs and boundaries and adds no answer judge.
