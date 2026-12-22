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
  Connector**, a managed identity, so storage uses no account key or stored secret, and access is
  short-lived and delegated. The connector can read the container (`Storage Blob Data Reader`) and
  request the user delegation keys that access needs with shared keys off (`Storage Blob Delegator`).
  In Unity Catalog, a read-only storage credential and an external location sit on top of it.
- **A separate agent identity.** Agents run as the service principal `claude-agents`, not as the
  owner. It is not an admin. Its token is requested with the `sql` and `unity-catalog:read` scopes
  only, and it is granted `USE` and `SELECT` on `lab` and `Can use` on one 2X-Small SQL warehouse.
- **One way in.** Agents reach Databricks only through the managed `databricks-sql` MCP server (MCP
  is the protocol an agent uses to call outside tools), never the `databricks` CLI. They may use
  `execute_sql_read_only` and `poll_sql_result`; `execute_sql`, which can write, is denied.
- **A token per connection.** A headers helper script fetches a token each time the connection
  starts, so none is stored on disk or in config. The client secret stays in the owner's password
  manager. The repo's [helper scripts](../../scripts/databricks/README.md) are generic versions, never
  run against a real workspace from this repository; any copies the owner installed are separate.
- **Audit.** The owner checks what agents ran in Databricks Query History, filtered to the
  `claude-agents` user.

## Consequences

- Agent queries should appear in the audit trail under the agents' own identity, which has no write
  grant. Reading governed tables rather than raw storage paths is an agent rule, so that grants and
  audit apply.
- The client secret lasts 90 days. The owner has to rotate it, and rotation is tracked on the board.
- Agent access depends on managed MCP, a Public Preview feature. If it is switched off, Claude Code
  shows misleading OAuth scope errors instead of saying the feature is disabled.
- The agent identity is read only, and agents may not check the setup with the `databricks` CLI.
- The deny rules for the CLI and `execute_sql` live in the owner's user settings. The repository
  only records them, so another machine or user needs its own.
- The one 2X-Small SQL warehouse stops after 5 minutes idle. That setting limits idle time, not total
  run time or spend.
- There will be two silver builds, local and Databricks, to keep in step through the shared contract.
- Open owner checks: one access-grant check and the budget alert, both tracked on the board.

## Not built

- A Databricks asset bundle.
- A lake container with its own write credential, and a dev schema with write grants for
  `claude-agents`.
- Auto Loader.
- The bronze-to-silver slice on Databricks.

## Alternatives considered

The sources do not record that the owner weighed each of these. Text marked "drafting" is reasoning
added while writing this record.

- **The owner's login, or the `databricks` CLI.** No extra identity to set up (drafting), but
  both act as an admin, so an agent mistake could do far more.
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
