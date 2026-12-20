# Prompt Loading and Versioning

Prompts are stored as plain Markdown files under `backend/app/ai/prompts/` with an explicit semantic version header on line 1:

```markdown
<!-- version: 1.0.0 -->
```

## Rules
- Never embed confidential or sample legal text into system or action prompt files.
- Bump the header version whenever prompt instructions change in a way that affects output structure or behaviour.
- `loader.py` reads prompt files relative to its own directory, parses the version header, computes a SHA-256 hash of the prompt body, and returns a `PromptTemplate` record suitable for recording on `ai_attempts` in Milestone 4.
- When updating prompts, add/update evaluation cases in `docs/ai/AI_EVALUATION.md` before promoting to production.
