# Stage 1: DeepSeek request pipeline audit

Measured 2026-11-01, Asia/Kabul. Baseline: `f52ee1d9`. Stage 2 is outside this change.

## Result

After a completely successful first retrieval batch without paginated record
results, the next synthesis request
omits the full Capability Map. It preserves the complete system prompt and trusted
server date, question, authorized conversation history, assistant function calls,
tool results, document bodies, source provenance, evidence IDs and citation rules.
Metadata for successfully selected tools is retained verbatim, including descriptions,
parameter schemas, return semantics and knowledge IDs. This protects interpretation
and continued use of those tools without repeating unselected contracts.

The initial request still receives every visible capability. The engine retains
the original map locally, and sends it for paginated record results, partial/failed retrieval, additional
retrieval rounds and JSON/citation repair. Automatic tool choice, execution limits
and all existing retry paths remain enabled. No new model-call transition was added.

The deterministic documentation case reduces final HTTP JSON from **297,852 to
16,966 bytes (94.30%)**. A mixed document/contractor-summary case reduces it from
**300,176 to 20,964 bytes (93.02%)**, including the selected tool's unchanged metadata.
Both still use two model requests and one retrieval batch. These are payload
measurements, not claims of equivalent token, cost or latency reductions.

## Pipeline traced

1. The authenticated Business Analyst view calls `ConversationService.reply`.
   The service resolves the existing staff principal, validates model/effort,
   reserves an owner/restaurant/branch/authorization-bound conversation and lease,
   persists the pending question and starts the shared encrypted audit.
2. History contains at most 12 complete prior messages in chronological order.
   It contains user/assistant content, not past maps or tool transcripts. Changed
   documentation and prior live tool observations are redacted before model replay.
3. `DocumentRepository.capability_map` filters visible documents and combines their
   selection metadata with authoritative registry capabilities. The initial message
   order remains system plus date, map, history, current question. The provider
   receives only the unchanged `retrieve_business_context` function definition;
   business tool contracts are in the map, not separate provider function definitions.
4. The model selects document IDs and tool invocations together. `BatchExecutor`
   validates the envelope, resolves scope again for each operation, fetches exact
   document bytes and dispatches existing authorized read-only handlers. Independent
   outcomes have `bN:index` evidence IDs, `ok`, data/provenance or a safe error.
5. The next request includes the assistant calls and matching tool-result messages.
   Successful first-batch synthesis now replaces the full map with selected-tool
   metadata only; documentation-only synthesis needs no replacement message.
6. The engine accepts only final JSON with exactly `kind`, `content`, `citations`.
   Every answer needs successful evidence from the current turn. One existing
   JSON/citation repair is allowed, with the full map and successful-ID feedback.
   Unsupported draft prose is not replayed. Additional model-selected retrieval
   still runs through the existing batch function and restores the full map for
   the following request. Default budgets remain five logical requests and three
   retrieval rounds, with no additional discovery or routing call.
7. The service rechecks the principal and document provenance, persists the answer
   and verified sources, finishes the audit and releases the existing lease.

`DeepSeekProvider` still uses HTTPX Chat Completions, JSON output, the selected
model/thinking mode and unchanged output budget. Its narrowly classified whitespace
retry can make one more physical HTTP attempt with the identical payload and the
remaining timeout. It does not rerun tools or add an orchestrator step. Other
provider failures retain their existing behavior.

## Which requests carry the full map

| Request | Before | After |
|---|---|---|
| Initial selection, including each follow-up turn | Yes | Yes |
| Synthesis after a successful first batch without paginated records | Yes | No; selected tool metadata survives |
| Paginated record selection, including resolving names/IDs before another tool | Yes | Yes |
| After malformed, failed or partially denied retrieval | Yes | Yes |
| After an additional retrieval round | Yes | Yes |
| JSON/citation repair | Yes | Yes |
| Whitespace transport retry | Yes | Identical to the request being retried |
| Initial clarification or limitation without retrieval | Yes | Yes; can finish in one request |

An automatic-choice request is a synthesis candidate, not an irrevocable final
phase. It can still request more evidence using IDs and selected tool contracts
in its current context. The complete discovery catalog is absent from that one
request; arbitrary cross-domain rediscovery there is not guaranteed. The next
continuation/repair has the full catalog. Tests establish known-document expansion,
selected-tool protocol continuity and error recovery; they do not certify every
autonomous reselection strategy. No schema, discovery API or additional model call
was introduced to hide that limitation.

## Reproducible byte baseline

The source map is unchanged. Admin scope has 10 domains, 78 documents and 139 tools.
Earlier repository reports with 48 tools or an empty registry describe older
revisions and are not this baseline.

The configured PostgreSQL database was also inspected in an explicit read-only
transaction. Its [latest five existing Analyst audits](business_analyst_stage1_existing_audit_measurements.json),
from 00:26-00:30 Kabul on November 1, contain **14 recorded requests**. Every one
contains the full map, including repeated ordinal-2 attempts. Those maps have
48 tools and 78 documents, so their sizes cannot serve as the current 139-tool
counterfactual. Existing turns used 1-4 HTTP requests, 22,784-119,728 prompt tokens
and 3.732-31.202 seconds, with actual cache hit/miss usage available. Their exported
sizes reconstruct sanitized audit payloads; they are not raw wire measurements,
especially for thinking-mode reasoning omitted from audits. No existing question,
business record or user/conversation identifier is included in the summary.

| Representation | Before bytes | After bytes |
|---|---:|---:|
| Capability Map file on disk | 254,820 | 254,820 |
| Compact JSON file | 251,987 | 251,987 |
| Compiled Admin map | 251,987 | 251,987 |
| Documentation: first HTTP JSON request | 294,562 | 294,725 |
| Documentation: synthesis HTTP JSON request | 297,852 | 16,966 |
| Mixed batch: first HTTP JSON request | 294,583 | 294,746 |
| Mixed batch: synthesis HTTP JSON request | 300,176 | 20,964 |
| Normal logical requests / batches | 2 / 1 | 2 / 1 |

The initial 163-byte increase is the accurate map-lifecycle instruction and selected
metadata explanation. Other system/business/response instructions are unchanged.
The compact map's SHA-256 is
`8fed599dce208444cdd248a71c726823cad7ee087f84c4a81bf375ffe27c7cd8`.
Its approximate size is **62,997 tokens**, using ceiling(decoded characters / 4),
not a DeepSeek tokenizer. Actual observed selection prompts were about 66,600
provider tokens, including instructions, function definition and question.

HTTP sizes use actual `httpx.Request.content`, including escaped map content,
provider tool envelope and generation parameters, excluding HTTP headers. This
explains why removing a 251,987-byte map removes a larger wire message. Dates and
execution timestamps are fixed for the offline comparison; document bytes and
real synthetic tool execution are retained. Mock completions test construction,
not answer quality. No fake provider token usage is reported.

The committed [offline measurements](business_analyst_stage1_measurements.json) are
reproducible with the project's Python, entirely in isolated SQLite and mocked HTTP:

```powershell
& .\backend\backend\venv\Scripts\python.exe docs/ai_knowledge/measure_business_analyst_stage1.py --output artifacts/business-analyst-stage1/reproduced.json
```

## Actual provider measurements and caching

The user explicitly authorized up to 100 paid API attempts. The allowance ledger
conservatively records **73/100**, including a blocked connection and two slots
reserved for an interrupted measurement. Thirty-three calls tested intermediate
implementations; they count toward the allowance. The selected-metadata cohort
also preserves the first new-prefix cache observations and an actual JSON repair.
Raw isolated audit exports and the ledger remain under ignored
`artifacts/business-analyst-stage1/`. No real restaurant records were transmitted.

The [committed live summary](business_analyst_stage1_live_measurements.json) contains
per-request wire sizes/hashes, actual usage, model-response latency, selections,
operation errors and source verification. It excludes credentials, full prompts,
private reasoning and record contents. It preserves the failed baseline sample.

The existing shared audit captures constructed requests at `deepseek_http` before
transport. Custom/mock providers have a separately labeled `provider_contract`
boundary. Physical retries reuse the logical model ordinal but each increment the
request counter. Responses retain reported prompt/completion/total and cache-hit/
cache-miss tokens; turn usage accumulates them, including observable rejected
responses. Missing usage stays unknown. Response/attempt timing and full turn
latency remain distinct. No audit schema, counter or usage interpretation changed.

| Scenario | Baseline observed HTTP requests | Final implementation observed HTTP requests |
|---|---|---|
| Contractor definitions | 2, 2 | 2, 2 |
| Contractor count | 3, 3 | 2, 2 |
| Mixed documentation and current summary | 2, 2 | 2, 2 |
| Follow-up in the same conversation | 3 (failed), 4 | 2, 2 |

One final count turn selected a paginated contractor list and therefore retained
the full map; it reported 134,379 prompt tokens. The optimization deliberately
does not remove selection context from that path just to reduce the byte count.

All eight final-version turns completed in two requests each. An earlier
selected-metadata cohort included a mixed turn that needed the existing JSON
repair because a draft contained invalid escaping. Its repair restored the full
map, preserved evidence and succeeded. The baseline
follow-up returned whitespace twice and failed; the warm baseline retried one
whitespace response, then selected another retrieval round. These are observed
stochastic model behaviors, not new engine calls or a guaranteed call-count saving.
All final citations were successful current-turn evidence IDs and all cited
document hashes matched the exact retrieved files. No operation errors occurred
in these final live cases.

Manual review still found an answer-quality defect in the first follow-up in that
earlier selected-metadata cohort: although its AFN 285 invoice balance and AFN 275 headline were supported,
it gave an inconsistent status breakdown and attributed the AFN 10 gap to a
mobile-money payment without evidence linking that payment to the discrepancy.
Its second follow-up correctly stated that the summary does not identify the
responsible record. These are protocol-complete turns, not eight certified
semantically correct answers. This stage preserves the grounding inputs and
validation boundaries; it does not change business tools or add an answer judge.

Provider usage demonstrates why bytes alone cannot establish savings:

| Documentation turn | Prompt tokens | Cache-hit tokens | Cache-miss tokens | Turn latency ms |
|---|---:|---:|---:|---:|
| Baseline, first observed run | 134,519 | 67,328 | 67,191 | 6,792.102 |
| Baseline, warm run | 135,345 | 133,120 | 2,225 | 7,185.500 |
| New synthesis prompt, first observed run | 72,189 | 2,688 | 69,501 | 6,586.765 |
| Final version, first verification run (already warm) | 72,214 | 69,120 | 3,094 | 6,494.068 |
| Final version, second verification run | 70,786 | 69,120 | 1,666 | 5,292.656 |

The first new-prompt sample precedes the conservative pagination guard; that guard
does not affect this documentation path or its prompt. Live document selections
and completion lengths vary, so the rows are observations rather than identical
evidence replays.

DeepSeek describes automatic, best-effort caching of persisted matching prefixes;
its response reports hit and miss token counts. Cache construction is asynchronous
and reuse is not guaranteed. See the [official caching guide](https://api-docs.deepseek.com/guides/kv_cache/).

Map/domain/document/registry order and compact JSON formatting are unchanged.
Selected metadata follows original catalog order, not set iteration. No random
IDs, timestamps or per-question reordering were added to the stable prefix. The
existing trusted date remains before the map, so a new date can still invalidate
later prefix reuse. That placement was deliberately left outside this stage.

The necessary prompt wording change invalidates part of the old prefix at rollout.
Removing the map also ends the long common prefix between selection and synthesis;
system/tool prefixes can still be reused, and subsequent synthesis prompts can warm
their own prefix. The table shows fewer total tokens but slightly more uncached
tokens for the first new-version documentation turn. Using the published weekend
Flash input rates, the illustrative input-only estimates are $0.010281 before
versus $0.010433 after for those first samples; warm samples are approximately
$0.000733 versus $0.000457. These exclude output charges and are not billing
receipts or controlled causal estimates. See [official pricing](https://api-docs.deepseek.com/quick_start/pricing/).
Retrieval/output differences and repairs can reverse savings. No cache-busting
requests were added to manufacture an uncached benchmark.

## Verification and scope

- Business Analyst suite: **295 run, 291 passed, four opt-in live checks skipped**,
  1,391.058 seconds, exit code 0. After the final conservative pagination change,
  all **eight focused request-context regressions passed**, 27.898 seconds. The
  focused run includes selected-tool reuse and list-to-different-tool selection.
- Shared Assistant/Knowledge suite in an isolated committed-source export:
  **251 run; 248 passed and three failed only the frozen dataset byte hash**.
  The exported dataset contained CRLF; LF normalization in that isolated copy
  exactly reproduced the unchanged configured SHA-256
  `3a6321bd5150f8d5758d630219e9b8a4a04732245677b9d53a00f8d54143b53e`.
  All three affected checks then passed, 33.788 seconds. The other 248 checks
  include transport, auditing, model configuration, persistence and authorization.
- The initial shared 57-test run in the normal checkout had 13 failures and one
  error from the already documented private-index/source mismatch. The isolated
  export built a valid index and resolved those checks. The working index,
  source documents, frozen annotations and their configured checksums were left
  unchanged. The isolated build matched existing generation
  `b15bdde63843ace05ea83121a012fc8aaaf027d6f210b522e47cfdee98ea32f9`.
- `manage.py check --settings=business_analyst.tests.settings`: no issues.
  Python compilation and `git diff --check`: passed. The committed offline
  comparison reproduced exactly on a second run against the final source.
- Final live verification: **eight protocol-complete turns, 16 HTTP requests,
  eight retrieval batches**, with successful-ID and document-hash checks. This
  is distinct from the semantic-quality limitation recorded above.

Local logs are `final-analyst-tests.log`, `final-context-tests.log`,
`isolated-assistant-knowledge-tests.log` and `isolated-frozen-dataset-tests.log`
under `artifacts/business-analyst-stage1/`. To run routine Analyst regressions:

```powershell
cd backend/backend
& .\venv\Scripts\python.exe manage.py test business_analyst --settings=business_analyst.tests.settings
```

Production changes are confined to request-context construction in `engine.py`
and the map-lifecycle explanation in `prompts.py`. Existing tests that
required a map in every request now check the initial complete catalog and the
appropriate continuation behavior. New request-boundary regressions check exact
history/evidence preservation, selected metadata equality, partial-error recovery,
additional retrieval, citation repair, follow-ups and actual HTTP/audit agreement.
The existing whitespace tests verify identical compacted retry payloads and a
single tool execution under thinking mode.

Tool definitions/descriptions/parameter schemas, registry, executor, documentation,
business selectors/calculations, database models, permissions, shared provider and
Operator Mentor code are unchanged. Dashboard tools and Stage 2 were not started.

Limitations: these small live samples do not establish latency percentiles, future
cache reuse or a production cost reduction. Citation identity and provenance
validation do not prove every sentence or numerical explanation is entailed;
full semantic, multilingual and arbitrary cross-domain reselection evaluation
remains separate work. SQLite exercises the existing authorization/persistence
boundaries; this stage makes no new PostgreSQL or browser certification claim.
