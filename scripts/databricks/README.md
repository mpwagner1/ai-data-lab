# Databricks helper scripts

Two small bash scripts that let Claude Code connect to the Databricks SQL MCP server as the
`claude-agents` service principal, with no token stored on disk. The setup they belong to is in
[docs/DATABRICKS.md](../../docs/DATABRICKS.md).

## The scripts

- `dbx-sp-token` prints one OAuth access token to stdout and nothing else. It reads the service
  principal's client ID and secret from the 1Password CLI, then asks the workspace for a token with
  the client-credentials grant.
- `dbx-mcp-headers` runs `dbx-sp-token` from the same folder and prints
  `{"Authorization": "Bearer <token>"}`, the JSON that Claude Code's MCP headers helper expects. If
  the token step fails it prints nothing to stdout and exits non-zero.

## Environment variables

| Variable | Required | Meaning |
| --- | --- | --- |
| `DBX_WORKSPACE_HOST` | yes | Workspace host name only: no `https://`, no port, no path. |
| `DBX_SP_OP_ITEM` | yes | Name or ID of the 1Password item holding the credentials. |
| `DBX_SP_OP_VAULT` | no | Vault to search, if the item name is not unique. |

The item must have two fields with these exact labels: `client_id` and `client_secret`.

The scripts trust the caller's `PATH`, the host variable and the settings that `curl` inherits, such
as proxy variables, certificate bundle settings and `SSLKEYLOGFILE`. The scripts do not control any
of these, so the owner is responsible for them.

Start the scripts from a normal shell: shell settings inherited from the caller that a script cannot
undo (such as one that stops commands running) are the caller's responsibility.

A missing or empty required variable stops the script with a message naming the variable (never a
value). Nothing is printed to stdout on any failure.

## Using it with Claude Code

Set the variables in the environment Claude Code starts from, then point the MCP server's headers
helper at the script. The server entry lives at user scope, not in this repo:

```
headersHelper: <path-to-repo>/scripts/databricks/dbx-mcp-headers
url: https://<workspace-host>/<managed-mcp-path>
```

The helper runs each time the connection starts, so the token is always fresh.

## Why the scope is narrow

The token request asks for `sql` and `unity-catalog:read` only. A service principal secret with
limited scopes is rejected by tools that ask for `all-apis`, so this keeps the identity read-only
even if the script were misused. The client secret is sent to curl on stdin, never as an argument,
because process arguments are visible to every user on the machine. The token and secret are never
written to disk or a log.

## Installed copies are separate

The owner may have their own installed copies of these scripts elsewhere on the machine. Those are
not managed from here; changing this folder does not change them.

## Checks

The tests in `tests/scripts/test_databricks_helpers.py` use fake `op` and `curl` programs. These
scripts have never been run against a real workspace or password manager from this repository.
