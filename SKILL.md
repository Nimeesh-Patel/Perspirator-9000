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

Start each invocation with
`python '{{TOOLS_DIR}}/role_harness.py' refresh --vault '{{VAULT_PATH}}'`.
Follow Bootstrap and the runtime. For additional instructions in the
same invocation use `refresh --only` with their paths. Reuse `path=sha256`
only for full text still in context for this problem. Read all changes.

Without the tool, reopen `{{VAULT_PATH}}/memory/perspirator/Bootstrap.md`
and follow it. Stop dependent work and report any required path you
cannot read.
