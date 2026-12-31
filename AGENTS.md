# shared-agent-memory

## Workflow

- **Always use the Superpowers `brainstorming` workflow** before any creative or non-trivial work in this repository (new features, new endpoints/tools, schema changes, architectural changes, or behavior modifications):
  1. Invoke the `brainstorming` skill first — explore context, ask clarifying questions, and get explicit approval on the design before writing code.
  2. Follow through with `writing-plans` (for multi-step changes) and `verification-before-completion` (run the full `pytest` suite and verify output before claiming done).
  3. Keep pure questions, tiny typos, or one-line doc tweaks lightweight without unnecessary ceremony.
- **Specs & plans:** store internal Superpowers design docs and plans under `docs/superpowers/` (gitignored).
- **Branches & releases:** never push directly to `main` (PR-only, `pytest` required). For cutting releases, follow `.agents/skills/release-bugfix` or `.agents/skills/release-minor`.
