# 0004: Databricks workspace with keyless storage and read-only agent access

Date: 2026-12-22
Status: Proposed. Plan: `docs/plans/2026-12-20-databricks-setup.md`.

## Context

The project needs a place to run the medallion layers on Databricks, and agents that can look at the
data there without being able to change it. The test storage account has shared key access disabled
(see [ADR 0003](0003-azure-blob-source.md)), so Databricks cannot use an account key. The owner's own
Databricks login is an admin, which is far more power than an agent needs.

The owner built and verified the setup. No agent has checked it. Settings, rules and names are in
[`DATABRICKS.md`](../DATABRICKS.md); this record covers the choices.

The local path still comes first. The local silver build (issue 172) is built first, and the
Databricks bronze-to-silver slice follows and reuses the same contract,
[`contracts/silver/order_line.yaml`](../../contracts/silver/order_line.yaml).

## Decision

- **Workspace and catalog.** One Azure Databricks workspace (Premium tier, serverless) with the
  catalog `lab` in Unity Catalog, the Databricks layer that controls who can read what.
- **Keyless storage access.** Databricks reaches the landing container through an **Access
  Connector**, a managed identity, so no account key or SAS token is involved. The connector can read
  the container (`Storage Blob Data Reader`) and request the short-lived user delegation keys that
  access needs with shared keys off (`Storage Blob Delegator`). In Unity Catalog, a read-only storage
  credential and an external location sit on top of it.
- **A separate agent identity.** Agents run as the service principal `claude-agents`, not as the
  owner. It is not an admin. Its token is requested with the `sql` and `unity-catalog:read` scopes
  only, and it is granted `USE` and `SELECT` on `lab` and `Can use` on one 2X-Small SQL warehouse.
- **One way in.** Agents reach Databricks only through the managed `databricks-sql` MCP server (MCP
  is the protocol an agent uses to call outside tools), never the `databricks` CLI. They may use
  `execute_sql_read_only` and `poll_sql_result`; `execute_sql`, which can write, is denied.
- **Short-lived tokens.** Two [helper scripts](../../scripts/databricks/README.md) fetch a token each
  time the connection starts. The client secret stays in the owner's password manager, and neither
  the secret nor the token is written to disk by the scripts.
- **Audit.** The owner checks what agents ran in Databricks Query History, filtered to the
  `claude-agents` user.

## Consequences

- An agent has its own name in the audit trail and no write grant. Reading governed tables rather
  than raw storage paths is an agent rule, so that grants and audit apply.
- The client secret lasts 90 days. The owner has to rotate it, and rotation is tracked on the board.
- Agent access depends on managed MCP, a Public Preview feature. If it is switched off, Claude Code
  shows misleading OAuth scope errors instead of saying the feature is disabled.
- Agents cannot write to Databricks, and they cannot verify the setup, because they may not use the
  CLI. Changes to the setup are the owner's work.
- The deny rules for the CLI and `execute_sql` live in the owner's user settings. The repository
  records them but cannot enforce them, so another machine or user needs its own.
- Serverless compute costs money while it runs. One small warehouse that stops after 5 minutes idle
  limits this but does not cap it.
- There will be two silver builds, local and Databricks, to keep in step through the shared contract.
- Open owner checks: whether `READ FILES` on the landing external location is revoked from
  `claude-agents`, and whether the budget alert exists.

## Not built

- A Databricks asset bundle.
- A lake container with its own write credential, and a dev schema with write grants for
  `claude-agents`.
- Auto Loader.
- The bronze-to-silver slice on Databricks.

## Alternatives considered

The sources do not record that the owner weighed each of these. Text marked "drafting" is reasoning
added while writing this record.

- **The owner's login, or the `databricks` CLI.** No extra identity to set up, but both act as an
  admin, so an agent mistake could do far more.
- **A personal access token.** Simple to set up, but it is a secret to store and renew, and it acts
  as whoever it was issued to (drafting).
- **Account keys or SAS tokens for storage.** Shared key access is disabled, so account keys and
  key-based SAS cannot be used. Another kind of SAS would still be a secret to pass around and renew
  (drafting).
- **Letting agents write.** It would let agents build tables themselves, but a mistake could then
  change data, and reading is all they need today (drafting).
- **A self-hosted MCP server or a SQL driver.** More control and no reliance on a preview feature,
  but it is more code to build, secure and keep running (drafting).
- **Staying local with DuckDB only.** No cloud cost or secret, but no practice with Unity Catalog,
  grants or serverless compute (drafting).
