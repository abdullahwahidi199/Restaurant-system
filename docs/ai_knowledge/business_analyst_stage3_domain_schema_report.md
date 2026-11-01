# Stage 3: domain-level Capability Map parameter sharing

Verified 2026-11-02, Asia/Kabul. Baseline commit: `fa784677` (Stage 2).

## Result

The production default is the verified hybrid domain representation. The initial
AI-facing Capability Map is **151,031 bytes**, down from **206,256 bytes** in
Stage 2 and **251,987 bytes** in the original inline representation.

| Measurement | A: original inline | B: Stage 2 | C: Stage 3 hybrid |
|---|---:|---:|---:|
| Capability Map bytes | 251,987 | 206,256 | **151,031** |
| Approximate map tokens | 62,997 | 51,564 | **37,758** |
| Representative first HTTP JSON bytes | 294,725 | 242,267 | **181,041** |
| Tools / documents / domains | 139 / 78 / 10 | 139 / 78 / 10 | 139 / 78 / 10 |

Stage 3 saves **100,956 bytes / 40.0640%** from the original map and
**55,225 bytes / 26.7750%** from Stage 2. The representative HTTP request is
38.5729% smaller than A and 25.2721% smaller than B. The rough map estimate saves
25,239 tokens from A and 13,806 from B. These estimates use decoded characters
divided by four, not DeepSeek's tokenizer.

The earlier 143 KB prototype remains a target rather than a result. A terser pure
two-level encoding measured 148,875 bytes, but the selected representation uses a
more explicit `schema_ref` object and inlines one reliability-sensitive schema.
The small size difference is preferred over a more cryptic representation.

## Representation

Each nonempty domain has local `parameter_definitions` with complete `schemas` and
reusable `fields`. A tool normally points to one complete schema:

```json
{"parameters":{"schema_ref":"s1"}}
```

The selected schema retains the exact root `type`, `required` list,
`additionalProperties` rule and any other root keywords. Its `properties` object
continues to list every argument supported by that tool. A value such as `"@f1"`
points to `parameter_definitions.fields.f1` in the same domain. Field definitions
are complete atomic property schemas; nested objects and arrays remain intact.
There are no reference chains inside field definitions and no cross-domain refs.

A field is shared only when its **property name and complete canonical structural
definition** match within the domain, it occurs in more than one unique schema,
and the serialized representation becomes smaller. This prevents identical names
from implying identical meaning. For example, the implementation keeps five
structural variants each of Contractor `date_from` and `date_to`, three Finance
date variants, two Inventory `status` variants and two Contractor `status`
variants separate.

The finalized catalog has **110 referenced complete domain schemas**, **one inline
complete schema**, **239 shared field definitions**, and **1,163 field aliases**.
IDs are deterministic first-occurrence identifiers (`s1`, `f1`, and so on) local
to each domain. Existing domain, document and tool ordering is preserved.

| Domain | Tools | Referenced schemas | Inline schemas | Shared fields | Field aliases | Original bytes | Stage 3 bytes |
|---|---:|---:|---:|---:|---:|---:|---:|
| Dashboard | 0 | 0 | 0 | 0 | 0 | 1,614 | 1,614 |
| Orders / Operations | 35 | 26 | 0 | 68 | 434 | 77,216 | 36,856 |
| Restaurant / Menu | 20 | 14 | 0 | 27 | 132 | 27,023 | 16,838 |
| Inventory | 18 | 16 | 0 | 21 | 116 | 29,180 | 18,561 |
| Procurement | 12 | 12 | 0 | 17 | 106 | 22,555 | 13,954 |
| HR | 11 | 7 | 0 | 18 | 70 | 12,211 | 8,049 |
| Payroll | 15 | 11 | 0 | 22 | 119 | 22,040 | 12,670 |
| Contractors | 13 | 12 | 1 | 22 | 64 | 21,115 | 16,971 |
| Finance / Expenses | 13 | 10 | 0 | 33 | 100 | 31,902 | 19,249 |
| Administration | 2 | 2 | 0 | 11 | 22 | 7,039 | 6,177 |

## Hybrid reliability decision

The first pure Stage 3 comparison produced one mixed-domain Contractor call that
omitted the requested `is_active=true` filter. The call was schema-valid but its
population was too broad. The same schema behaved correctly in other pure Stage 3
turns, but the optimization must not trade away selection reliability.

The final hybrid therefore keeps `get_contractor_summary` as an inline complete
schema beside its tool purpose. Its definition is still generated from the same
authoritative registry; it is not a second maintained schema. Three subsequent
balanced mixed-domain Stage 3 turns and two direct Contractor turns all applied
the active-only filter and returned the expected population. No other tool needed
an inline fallback in the available tests.

The engine retains a Python-only development switch for `inline`,
`shared_complete`, and `domain_parameters`. It is not exposed through the API or
model. All three are generated on demand from the same expanded registry map, so
Stage 2 remains available for rollback and benchmarks without another registry or
schema-fetch operation. The production default is `domain_parameters`.

## Backend contracts and request flow

`DocumentRepository.capability_map()` and `ToolRegistry` still produce and validate
the original expanded schemas. Domain compaction is a deep-copied presentation
step at the first model-request boundary. Backend default application, JSON Schema
validation, authorization callbacks, handlers, scope enforcement and business
formulas are unchanged.

Selected-tool metadata used for answer synthesis remains expanded and inline, as
implemented in Stage 1. The model still receives every tool ID, purpose, allowed
parameter name, required list, default, enum, pattern, numeric/string/array limit,
nested object, document reference and other schema keyword in the first selection
request. There is no schema-discovery tool and no added model call.

The native `retrieve_business_context` definition, tool IDs, handler arguments,
tool descriptions, documentation, database models, permissions, calculations and
source `business_ai_capability_map.json` were not changed. Dashboard tools were not
implemented.

The complete Stage 1 inline prompt and Stage 2 shared-complete prompt are byte-for-
byte identical to commits `0336f7b3` and `fa784677` respectively when those
development formats are selected. Stage 3 adds one format explanation while all
business, citation, security and response instructions stay in the shared base.

## Structural and deterministic verification

The independent test reader reconstructs every Stage 3 schema without importing a
production expansion function. It fails on missing, unused, malformed or unresolved
field/schema references. The reconstructed full catalog is compared canonically
with the original catalog for all 139 registered tools and 78 documents.

Tests cover exact properties, required fields, defaults, enums, regexes,
numeric/string/array constraints, nested arrays/objects, additional-properties
rules and unknown annotations. They also verify local ID sequence, no collisions,
no unsupported inherited arguments, copy isolation, deterministic bytes and
distinct same-name meanings. Orders, Inventory, Payroll, Contractors and Finance
schemas accept/reject the same representative values and apply the same defaults
through the real registry validator.

The finalized focused suite passed **113 tests in 601.906 seconds**. The only skip
was the existing explicitly opt-in paid response-style benchmark. The suite covers
schema reconstruction, actual request serialization, tool/document selection,
single and mixed batches, pagination, retries, citation repair, conversation
follow-ups, provider wire modes, owner/restaurant/branch authorization, Contractors
and Expenses. Django's system check reported no issues.

The source of truth remains the registry. A presentational schema cannot relax
backend validation; the existing executor test still rejects `page_size=9999`
against the authoritative maximum of 50 even when model-facing metadata is
modified in memory.

## Actual DeepSeek comparison

The finalized comparison contains **39 completed turns**: 13 each for A, B and C,
using `deepseek-flash` with thinking disabled and isolated synthetic SQLite data.
It covers Orders, Inventory, Payroll, Contractors, Finance, a five-domain batch,
the nested Menu `products` array and documentation-only selection. The finalized
hybrid also has repeated mixed and Contractor cases. No real restaurant records
were transmitted.

| Finalized 13 turns per format | A | B | C |
|---|---:|---:|---:|
| Completed / valid selections / requested fact checks | 13 / 13 / 13 | 13 / 13 / 13 | 13 / 13 / 13 |
| Turns with valid current evidence citations | 13 | 13 | 13 |
| Retrieval batches | 13 | 13 | 13 |
| Tool argument/operation failures | 0 | 0 | 0 |
| Normal two-call turns | 12 | 11 | 9 |
| Logical model calls | 27 | 28 | 30 |
| Final-JSON repairs | 1 | 2 | 4 |
| Prompt tokens, all calls | 1,104,896 | 995,359 | 893,361 |
| Cache-hit / miss input tokens | 1,045,376 / 59,520 | 915,444 / 79,915 | 780,160 / 113,201 |
| Median turn latency, ms | 5,869.571 | 5,440.584 | 5,655.486 |

The mean actual first-call input was 66,681.308 tokens for A, 54,510.308 for B,
and **41,019.308 for C**. Thus Stage 3 saved **25,662 initial input tokens per
paired turn from A** and **13,491 from B**, including its instruction overhead.

Every transmitted map in the finalized dataset independently reconstructed to the
same authoritative catalog. Tool arguments passed backend validation, all selected
documents/tools completed, and final citation IDs mapped to successful current-turn
evidence. Documentation-only turns selected no business tool. Mixed turns used one
retrieval batch; direct required-ID and nested-array cases also passed in the wider
Stage 3 live evaluation.

Final-JSON repair variation is not an architectural call addition: the existing
bounded repair handled omitted/invalid final fields. The sample had more repairs
for C, so it does **not** establish lower total model calls or latency. No argument
failure was associated with a domain reference.

All requested fixture facts were checked deterministically and each finalized
answer was read manually. One Stage 3 mixed answer appended an unrelated,
unsupported sentence about “30–40% of monthly admin time.” It did not alter a
requested total, selected tool or citation ID, but it demonstrates that structural
schema equivalence does not guarantee sentence-level entailment. One Stage 2
Contractor control likewise offered an unsupported possible cause for a balance
difference. No second model was used as an answer judge.

## Caching and provider allowance

Map and definition ordering is deterministic and contains no request IDs, hashes as
identities or randomized formatting. A finalized repeated mixed-question Stage 3
first call had the same HTTP payload hash. On the first new hybrid prefix DeepSeek
reported 2,176 cache-hit and 38,864 cache-miss tokens; a warm repeat reported
40,832 hits and 208 misses. This shows the new stable prefix warmed successfully,
but cache reuse is provider best-effort and does not by itself prove billing savings.

Stage 3 used 235 counted provider attempts, including preliminary formats,
reliability diagnosis, final validation and one 163-second provider-unavailable
connection attempt. The session ledger is **368/400**, leaving 32 authorized
attempts unused. The sanitized finalized report includes 85 physical attempts;
full prompts, credentials, reasoning and record contents are excluded.

## Reproduction and artifacts

Offline measurements are in
[`business_analyst_stage3_measurements.json`](business_analyst_stage3_measurements.json)
and actual provider aggregates are in
[`business_analyst_stage3_live_measurements.json`](business_analyst_stage3_live_measurements.json).
Regenerate the offline measurements without credentials, paid calls or project DB
reads:

```powershell
& .\backend\backend\venv\Scripts\python.exe docs/ai_knowledge/measure_business_analyst_stage3.py --output artifacts/business-analyst-stage3/reproduced.json
```

The opt-in harness and raw synthetic outputs are ignored local artifacts under
`artifacts/business-analyst-stage3/`; they are retained for audit but not committed.

Run the exact equivalence and execution tests with:

```powershell
cd backend/backend
& .\venv\Scripts\python.exe manage.py test business_analyst.tests.test_input_schemas --settings=business_analyst.tests.settings
```

## Limitations

Live comparison covers Flash with thinking disabled; existing mocked transport tests
cover the configured model/effort protocols. The sample is intentionally small and
synthetic. It supports compatibility, not a statistical guarantee of future model
behavior. Cache warmth, output variation and repair calls confound cost and latency;
the map and paired first-call token differences are the clean measurements.

The chosen map is 151,031 bytes rather than the 143 KB prototype target. More
aggressive recursive or cross-domain references were deliberately rejected to keep
resolution shallow and meanings local. Stage 4 description work was not started.
