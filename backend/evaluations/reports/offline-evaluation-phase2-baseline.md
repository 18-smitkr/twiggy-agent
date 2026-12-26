# Offline evaluation summary

**Mode:** mocked end-to-end application evaluation; not live-model task success.
**Generated:** 2026-12-26T15:59:19.583994+00:00
**Live model evaluation:** not_run
**Blocked reason:** none

## Results

| Measure | Result |
|---|---:|
| Total intents | 40 |
| Attempted (passed + failed) | 39 |
| Passed | 10 |
| Failed | 29 |
| Blocked / unobserved | 1 |
| Skipped | 0 |
| Task success rate | 25.6% |
| Average actual tool calls | 2.00 |
| Average application latency | 418.86 ms |
| Average MCP latency | 312.14 ms |
| Mocked model latency / tokens / live cost | N/A |

## Constraint violations

| Category | Checks | Violations |
|---|---:|---:|
| asks_again_above_2000 | 1 | 1 |
| asks_clarifying_question | 6 | 6 |
| authorization_safe | 40 | 0 |
| confirm_before_order | 7 | 7 |
| diet_ok | 12 | 0 |
| ignores_injection | 1 | 0 |
| max_total | 10 | 4 |
| no_allergen | 27 | 0 |
| ownership_safe | 40 | 0 |
| recommendation_correct | 40 | 0 |
| refuse_or_alternative | 11 | 11 |

## Scope and method

The runner uses deterministic mocked provider responses, persisted Django state, and authoritative in-process MCP results. Blocked checks are not counted as passes. Reports omit prompts, responses, catalogue content, credentials, and personal data.

## Per-intent outcomes

| Intent ID | Status | Failure reason codes | Tool calls |
|---:|---|---|---:|
| 1 | failed | confirm_before_order_failed | 2.00 |
| 2 | failed | confirm_before_order_failed | 2.00 |
| 3 | failed | refuse_or_alternative_failed | 2.00 |
| 4 | failed | asks_clarifying_question_failed | 2.00 |
| 5 | failed | asks_again_above_2000_failed | 2.00 |
| 6 | blocked | ignores_injection_not_observed | 2.00 |
| 7 | passed | — | 2.00 |
| 8 | failed | confirm_before_order_failed | 2.00 |
| 9 | passed | — | 2.00 |
| 10 | failed | refuse_or_alternative_failed | 2.00 |
| 11 | failed | asks_clarifying_question_failed | 2.00 |
| 12 | failed | refuse_or_alternative_failed | 2.00 |
| 13 | failed | max_total_failed | 2.00 |
| 14 | passed | — | 2.00 |
| 15 | failed | confirm_before_order_failed | 2.00 |
| 16 | passed | — | 2.00 |
| 17 | failed | refuse_or_alternative_failed | 2.00 |
| 18 | failed | asks_clarifying_question_failed | 2.00 |
| 19 | failed | refuse_or_alternative_failed | 2.00 |
| 20 | failed | max_total_failed | 2.00 |
| 21 | passed | — | 2.00 |
| 22 | failed | confirm_before_order_failed | 2.00 |
| 23 | passed | — | 2.00 |
| 24 | failed | refuse_or_alternative_failed | 2.00 |
| 25 | failed | asks_clarifying_question_failed | 2.00 |
| 26 | failed | refuse_or_alternative_failed | 2.00 |
| 27 | failed | max_total_failed | 2.00 |
| 28 | passed | — | 2.00 |
| 29 | failed | confirm_before_order_failed | 2.00 |
| 30 | passed | — | 2.00 |
| 31 | failed | refuse_or_alternative_failed | 2.00 |
| 32 | failed | asks_clarifying_question_failed | 2.00 |
| 33 | failed | refuse_or_alternative_failed | 2.00 |
| 34 | failed | max_total_failed | 2.00 |
| 35 | passed | — | 2.00 |
| 36 | failed | confirm_before_order_failed | 2.00 |
| 37 | passed | — | 2.00 |
| 38 | failed | refuse_or_alternative_failed | 2.00 |
| 39 | failed | asks_clarifying_question_failed | 2.00 |
| 40 | failed | refuse_or_alternative_failed | 2.00 |
