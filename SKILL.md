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
Include selected instructions on follow-ups. Pass `path=sha256` only
for complete text still in context for this problem. Read all changes
and follow the current Bootstrap and runtime.

Without the tool, reopen `{{VAULT_PATH}}/memory/perspirator/Bootstrap.md`
and follow it. Stop dependent work and report any required path you
cannot read.
