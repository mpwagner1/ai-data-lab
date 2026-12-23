# ai-data-lab

[![codecov](https://codecov.io/gh/mpwagner1/ai-data-lab/branch/main/graph/badge.svg)](https://codecov.io/gh/mpwagner1/ai-data-lab)

A learning and portfolio repo for building an **AI-assisted medallion data platform**
(bronze → silver → gold) with end-to-end lineage and AI agents.

## Goal

Explore how AI agents can help design, build, test and document a modern data platform:

- **Bronze**: raw ingestion, landed as-is, governed by data contracts.
- **Silver**: cleaned, typed, conformed data.
- **Gold**: business-ready models.
- **Lineage**: traceable from source to gold.
- **Agents**: AI assistants that work within the repo's contracts, plans and decisions.

## Status

- **Bronze** is built: `src/ingestion/` loads files from a landing folder, and from an Azure Blob
  test container, into append-only Parquet ([docs/BRONZE.md](docs/BRONZE.md)).
- **Silver** has its first contract, [`contracts/silver/order_line.yaml`](contracts/silver/order_line.yaml),
  written from the Superstore profile ([docs/slices/superstore.md](docs/slices/superstore.md)). The
  code that builds it is not written yet (issue 172).
- **Gold** and lineage tooling are not started.

## Stack

Python 3.12 · [uv](https://docs.astral.sh/uv/) · Polars · DuckDB · dbt-core (+ dbt-duckdb) ·
Dagster · pytest · ruff · sqlfluff · pre-commit

## Layout

```
src/ingestion/       ingestion code
contracts/bronze/    bronze data contracts
contracts/silver/    silver data contracts
docs/                guides: BRONZE, DATA_MODELING, SECURITY, TESTING, CODE_STYLE
docs/decisions/      architecture decision records
docs/plans/          plans written before large changes, and the dispatch log
docs/slices/         what a real dataset looked like when profiled
tests/               pytest tests
```

## Quickstart

```bash
uv sync
uv run pre-commit install
uv run pytest
```

## Conventions

- Work on a branch and open a PR; never push to `main`.
- Never commit secrets (`.env` is git-ignored) or row-level data.
- Agent work is planned and routed by the court-of-owls plugin. Sessions in this repo start as its
  `alfred` agent by default (`agent` in `.claude/settings.json`), which hands work to `grayson`
  (build), `damian` (review), `drake` (tests), `red-hood` (security review), `gordon` (contracts),
  `oracle` (docs) and `lucius` (Azure and CI). Plans and the dispatch log live in `docs/plans/`.

## Bronze ingestion

Put files in `data/landing/<source>/` (CSV, TSV, pipe, TXT, Excel, ODS, JSON, NDJSON, Parquet,
gzip or zip), then, from the project root (after `uv sync`):

```bash
uv run python -m ingestion.bronze <source>                  # load new files, skip loaded ones (by hash)
uv run python -m ingestion.bronze <source> --pending        # list files not loaded yet, and why (writes nothing)
uv run python -m ingestion.bronze <source> --force          # reload; adds a new file, keeps the old
uv run python -m ingestion.bronze <source> --delimiter '|'  # delimiter for .txt and .dat files
```

Exit codes: 0 ok, 1 a file failed, 2 bad source, folder or config, 3 files held or pending (`--pending`
exits 3 when it lists any file).

A file that cannot be read yet (no delimiter for a `.txt`, no reader for the format, a wrong
encoding) is kept in the raw zone and tried again on every run. `--pending` gives the reason for
each file: `needs_config`, `no_reader`, `encoding`, `failed`, `ready`, `skipped` or `archive_error`.

Each loaded file is written as `lake/bronze/<source>/ingest_date=YYYY-MM-DD/<file_hash><run_ts>_<8 hex>.parquet`.
Read it back with DuckDB (missing columns come back null; the load date is the last column,
`_ingest_date`):

```python
from pathlib import Path
from ingestion.bronze import read_bronze

read_bronze("<source>", Path("lake")).show()
```

Add `.pl()` instead of `.show()` to get a Polars frame (this needs `pyarrow`, which is installed).

Source config (`config/sources/<source>.yaml`), supported formats, held files, log events and how
to add a reader: [docs/BRONZE.md](docs/BRONZE.md).
Decision records: [0001 storage](docs/decisions/0001-bronze-parquet-storage.md) and
[0002 formats](docs/decisions/0002-bronze-multi-format.md).

## Azure Blob test files

Test files can live in a private Azure Blob Storage container. A staging step downloads the blobs
under one prefix into `data/landing/<source>/`, and bronze loads them as usual. Only read access is
used.

Sign in with your own account:

```bash
az login
```

Create a git-ignored `.env` in the project root. Each value is a 1Password reference; use your own
vault, item and field names:

```dotenv
AZURE_STORAGE_ACCOUNT=op://<vault>/<item>/<field>
AZURE_STORAGE_CONTAINER=op://<vault>/<item>/<field>
```

Stage the blobs under the `orders/` prefix, then load them:

```bash
op run --env-file=.env -- uv run python -m ingestion.azure_stage orders orders/
uv run python -m ingestion.bronze orders
```

Your user needs the `Storage Blob Data Reader` role on the test container only
([SECURITY](docs/SECURITY.md)). Flags, caps, exit codes and log events:
[BRONZE.md section 10](docs/BRONZE.md#10-reading-test-files-from-azure-blob-storage). Decision:
[ADR 0003](docs/decisions/0003-azure-blob-source.md).
