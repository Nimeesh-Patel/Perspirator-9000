---
name: perspirate
description: >-
  Bootstrap for Perspirator, an agent-neutral research toolkit for an
  Obsidian vault of problem notes. Refresh on every invocation, including
  follow-ups in an existing conversation.
---

# Perspirator bootstrap

Vault root: `{{VAULT_PATH}}`
Structural tools: `{{TOOLS_DIR}}`

Start every invocation with both reads in separate tool calls.

1. `python '{{TOOLS_DIR}}/role_harness.py' refresh --vault '{{VAULT_PATH}}' --part research`
2. `python '{{TOOLS_DIR}}/role_harness.py' refresh --vault '{{VAULT_PATH}}' --part runtime`

Read both in full before working. If clipped, open the saved output
or read the affected originals. Follow Bootstrap and the runtime.
Add other instructions with `refresh --only` and their paths.

Without the tool, reopen `{{VAULT_PATH}}/memory/perspirator/Bootstrap.md`
and follow it. Stop dependent work and report any required path you
cannot read.
