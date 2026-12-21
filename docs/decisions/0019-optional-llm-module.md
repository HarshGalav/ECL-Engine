# 0019 — Optional LLM module

- Status: accepted
- Date: 2026-12-22

## Decision
- Off by default; the only network code in the engine. Providers: Ollama (local, default),
  Anthropic (official SDK, optional extra `llm`), OpenAI (plain HTTPS). Keys come from the
  environment. `llm.model` must be set explicitly.
- **Commentary**: the model gets portfolio totals and must write `{key}` for each figure. Any
  digit, number word or unknown key outside a placeholder rejects the draft. This is stricter
  than the build prompt, which only bans digits that are not in the input. Code fills in the
  figures. The board note shows the text under "Draft commentary: review required".
- **Mapping**: see ADR 0020.
- Neither feature sends loan-level data, so `allow_loan_level_data` has nothing to switch on
  yet. It stays in the config as a guard for later features.
- Logs hold provider, model, prompt hash and token counts, never the text.

## Consequences
The text is saved in the run folder, so the report pack stays reproducible although the model is
not. The number guard cannot detect a wrong statement in words ("ECL fell" when it rose), which
is why review is required. The providers are tested with fakes only, not against live services.
