# Business Analyst response-writing evaluation

The production change is a final-answer writing block in `prompts.py`. It asks
the analyst to answer first, use everyday words, explain necessary terminology,
keep factual counts/totals brief, and use small tables for analysis. Common
explanations have a soft 100–200 word target, with more detail when accuracy or
the user's request requires it. Examples must be labelled as illustrations and
kept separate from restaurant observations. Material warnings remain required;
routine repetitions of scope, currency and snapshot caveats are discouraged.

The block also requires checking status filters, date basis, matching records,
the level at which a balance is calculated, and arithmetic in examples. A paid
non-draft invoice remains a cost. Unpaid does not mean overdue. Unusual records
must not automatically be labelled errors or refunds.

All previous prompt instructions are preserved verbatim. The engine, provider,
model configuration, Capability Map, tools, selectors, authorization, citations
and answer validator are unchanged. No rewriting model call or tool was added.
The Admin knowledge pack and Operator Mentor were not edited.

In the final five-question comparison, total answer length fell from 2,384 to
950 words (60.15%). All requested monetary totals and returned citation IDs passed
the automated checks. All seven final-prompt scenarios completed successfully,
including the factual count and the explicitly requested technical example.

| Question | Before words | After words | Reading improvement |
|---|---:|---:|---|
| Why balances differ | 404 | 196 | Three main points instead of a long catalogue of edge cases |
| Contracts, invoices, payments and balances | 710 | 196 | Short definitions in a table and two practical rules |
| Contractor financial overview | 335 | 246 | Main money totals first, with a compact table |
| September spending | 384 | 93 | Amount and period first; necessary scope and adjustment notes |
| Contractor costs versus ordinary expenses | 551 | 219 | Separate cost/payment columns and a short interpretation |
| Contractor count (extra check) | 80 | 57 | Count and active/inactive breakdown first |
| Technical formulas/example (extra check) | No accepted answer | 438 | More depth on request; correctly labelled illustration, 80 versus 60 |

The definitions baseline had a provider connection failure and was rerun. The
technical baseline failed the unchanged JSON/evidence validator, so it has no
accepted before answer and is excluded from the five-question length comparison.
Across the five main questions, model calls were 11 before and 12 after. Two final
answers used the existing validation-repair call; no new rewrite stage exists.
This sample supports a readability improvement, not a latency/call-count claim.

Financial review is **not a clean pass for every sentence**. Final answers kept
the requested monetary totals correct, and the added financial reminders fixed
several earlier mistakes about headline formulas, zero-balance Open invoices,
combining cost categories and example arithmetic. Manual review still found:

- The balance explanation said "across all branches" although the tools remain
  restricted to the authorized active branch.
- The overview included rounding as a cause of the balance gap without evidence.
  The fixture gap comes from retained overpayment and separate zero floors.
- The cost comparison said there were two negative-rate entries; the data has
  one negative-rate entry and a separate negative-amount adjustment.
- The September answer said spending across other areas would be larger without
  reading those categories. Their excluded amounts are unknown, not proven positive.

These are remaining generated-answer errors, not changes to the calculations or
permissions. The prompt explicitly prohibits unsupported claims and preserves
accuracy requirements, but the live results do not establish that prompt changes
alone eliminate financial explanation errors. Successful citations establish
which evidence was retrieved; they do not guarantee a correct interpretation.

The opt-in `tests/test_response_style_live.py` uses the actual conversation
service, registry, read-only executor, audit trail and configured DeepSeek
provider. Both prompts receive the same synthetic fixtures and trusted server
date, 1 November 2026. There is no production database access. The existing
Contractor fixture includes retained payments after a charge correction;
existing January Expense records are moved into September in the test database.

The five requested questions cover balance differences; contract/invoice/payment
definitions; a financial overview; September spending; and contractor costs
versus ordinary expenses. Two extra questions check a concise contractor count
and explicitly requested technical formulas. The latter specifies an
illustrative corrected bill of AFN 100 with AFN 120 paid, plus an unpaid bill of
AFN 80: invoice balances sum to 80, while the overall net amount is 60. These
numbers describe the hypothetical example, not the test restaurant's records.

Known synthetic restaurant figures are AFN 425 in non-draft contractor invoice
costs, 150 in recorded payments, 275 in overall net debt, and 285 when individual
contractor balances are summed. Contract values total 2,000 and a separate draft
invoice is 70. Ordinary expenses total 1,850 across all dates, including saved USD
conversions; September alone is 1,810. The directory has three contractors, two
active and one inactive. These figures are test data, not a live business report.

Automated checks validate successful completion, the relevant known amounts,
the September tool date filters, successful cited evidence IDs, and continued
use of `retrieve_business_context`. Word counts measure length, not readability
or financial truth. Manual review separately checks explanation quality and
whether claims agree with the evidence. Citation validity alone cannot prove
that every sentence or example is correct.

The full regression command found 173 tests: 170 passed and three opt-in live
tests were skipped. A focused run of the engine, behavior, chat integration and
Capability Map suites passed all 31 tests. The original prompt was also compared
with the edited prompt after removing the new block; they matched exactly.

Live results and complete before/after answers are saved under the ignored
`artifacts/business_analyst_response_style/` directory: `comparison.md` contains
the full reviewed transcript, `reviewed.comparison.json` retains source/audit
metadata and per-row prompt hashes, and `summary.json` records the measurements
and manual findings. Raw attempts remain available beside them. Provider connectivity
failures and timeouts are recorded separately from answer-quality checks. The
opt-in evaluation allows a 60-second provider timeout and 180-second turn limit
for slow remote runs; production timeouts and limits are unchanged. Live outputs
are nondeterministic, and retrieved document selections can differ between
turns, so this is a small practical comparison rather than a controlled benchmark.

To repeat from `backend/backend`, configure the existing provider credential,
save the old `SYSTEM_PROMPT` text as
`artifacts/business_analyst_response_style/before.prompt.txt` at the repository
root (the baseline used here is from commit `91f50e86`), then run:

```powershell
$env:BUSINESS_ANALYST_LIVE_RESPONSE_STYLE = '1'
E:/pakhlai/.venv/Scripts/python.exe manage.py test business_analyst.tests.test_response_style_live --settings=business_analyst.tests.settings --noinput
```

`BUSINESS_ANALYST_RESPONSE_STYLE_BASELINE` can point to another exported baseline.
`BUSINESS_ANALYST_RESPONSE_STYLE_AFTER_ONLY=1` evaluates only the new prompt;
`BUSINESS_ANALYST_RESPONSE_STYLE_CASES=1,3` limits a rerun to selected questions.
`BUSINESS_ANALYST_RESPONSE_STYLE_OUTPUT` selects an alternate JSON artifact path.
The live test is skipped by default and never substitutes fabricated model text
when a provider request fails.
