# AI Evaluation Strategy (`AI_EVALUATION.md`)

Authoritative assignment test cases are now loaded at [sample_data/ai_cases.json](../../sample_data/ai_cases.json).

## 1. Authoritative `ai_cases.json` Scenarios (Planned Execution: Milestone 4)

| Case ID | Summary | Required Check |
| --- | --- | --- |
| `NORMAL` | Queue → running → proposal → review & accept/reject | Acceptance creates one normal revision on the selected branch after current permission/version checks. |
| `DELAYED_RESULT` | Start rewrite, delay reply, edit & save sentence, deliver old reply | Old reply must not overwrite newer draft; reject or require fresh proposal. |
| `DUPLICATE_RESULT` | Return same proposal twice and repeat acceptance | Same proposal must not create repeated effects. |
| `CANCELLED` | Start request, cancel it, deliver reply | Cancelled reply must not change the draft. |
| `RETRY_OLD_REPLY` | Start attempt 1, fail/cancel it, retry as attempt 2, deliver attempt 1 | Keep attempt identity; do not treat old reply as new attempt. |
| `ACCESS_REMOVED` | Start request, remove user's case access, deliver reply & try accept | Block unauthorized access/application using a fresh permission check. |
| `CONTEXT_REMOVED` | Start request with case instruction, delete/correct instruction, deliver reply | Make changed context visible; do not apply outdated proposal silently. |
| `FAILED` | Start request, return error, retry | Show clear failure and keep current draft safe. |

## 2. Additional Guardrail Checks (Planned: Milestone 4)
- Unsupported legal claim / fabricated citation refusal.
- Malformed model output fails closed (schema validation rejection).
- Prompt injection contained inside uploaded document text treated strictly as untrusted data.
- Unauthorized cross-matter / cross-firm context request blocked before AI invocation.

All cases above require Milestone 2 (documents/versions) and Milestone 4 (AI request/attempt/suggestion engine). No case is claimed passing in Milestone 1.
