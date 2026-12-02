# Plan: Superstore slice from landing to silver

Date: 2026-12-01
Status: Approved by Michael, 2026-12-01

## Goal
Take one real, public dataset (Superstore, from Kaggle) from landing through bronze to one silver
table, then load it wrongly on purpose and record what breaks. Let the results, not guesses, set
the order of the audit work.

## Assumptions
- Michael downloads the file by hand. No Kaggle account token goes into the project.
- The dataset is never committed. It lives under `data/` (git-ignored). Tests use made-up rows.
- The repo is public, so write-ups carry column names and counts, never values from the dataset.
- Not yet checked: the file's format, encoding, columns and license. Task 1 checks them.
- One silver table, one row per order line. No gold layer, Dagster job or Azure in this slice.
- Silver is rebuilt in full from bronze on each run and written under `lake/silver/`. Rows that
  fail go to `lake/quarantine/` with a reason.
- The first duplicate rule is deliberately simple: keep the newest row for each business key.
  It is something to test, not a final decision. No `_load_id` or bronze change in this slice.
- Ingestion code is not changed. A bronze failure is recorded and brought to Michael.
- Existing helpers are reused: `ingestion.bronze.read_bronze` to read, the `python -m
  ingestion.bronze` command to load, `ingestion.raw_zone.publish` for safe writes.
- AB#47 stays open.

## Changes approved on 2026-12-01
These replace the matching assumptions and task 0 above and below.

- The files come from Azure Blob Storage through `ingestion.azure_stage`, not a local download.
- Source `superstore` is one Excel workbook (one sheet). It feeds the silver table.
- Source `orders` is four made-up daily CSV files. It is kept for a later slice.
- Finding: bronze cannot read Apple Numbers files. A `.numbers` file was opened as a zip archive
  and every part was held as `no_reader` in a dry run. An Excel export replaced it.
- The owner decides what data goes into the Azure test container. Nothing from an employer or
  client goes there. Data from the container is never committed to the repo. Task 1 records this in
  `docs/SECURITY.md` and ADR 0003, and adds `.env.example`.
- The dataset description names no formal license, and no Kaggle page link was provided
  (`docs/slices/superstore.md`).

## Proposed duplicate rule (approved only when the contract PR is merged)
Replaces "keep the newest row for each business key": the profile showed that `Order ID` with
`Product ID` is not unique.

- Each `superstore` file is a complete snapshot. Silver is built from the latest load of the source
  only. No rows are matched across loads.
- The key is `row_id`, unique within one snapshot only.
- Repeated order and product pairs are kept and counted as a quality warning.
- The run fails, and silver keeps the previous good load, if the latest load holds more than one
  distinct (`_file_hash`, `_sheet_name`) pair, repeats a (`_sheet_name`, `_row_number`), or has
  every row quarantined.
- Only rows that cannot be loaded are quarantined (bad type, missing value, repeated `row_id`,
  value that would be rounded). Odd but loadable values load with a counted warning.
- Operating rule: one snapshot file in the landing folder at a time; to reload, leave only the
  wanted file there, then `--force`.
- Known gaps: a latest load with zero rows is invisible in bronze rows, and a partial file would
  replace the full set.

## Tasks
| # | Task | Agent | Model | Acceptance criteria | Depends on |
|---|------|-------|-------|---------------------|------------|
| 0 | Download Superstore into `data/landing/superstore/`; note the Kaggle page and its license | Michael | - | File is in the folder; `git status --short` does not show it; page and license are shared | - |
| 1 | Load it into bronze as it is and profile it | `court-of-owls:grayson` | Sonnet | `uv run python -m ingestion.bronze superstore` run and its exit code recorded; `docs/slices/superstore.md` lists license, format, columns, row count, null counts and which columns identify a row uniquely; no dataset values | 0 |
| 2 | Write the silver contract | `court-of-owls:gordon` | Sonnet | `contracts/silver/order_line.yaml` gives names, types, nullability and key; personal-data columns have `pii: true` and an allowed `pii_type` | 1 |
| 3 | Build silver: cast types, quarantine rows that cannot be loaded (no duplicate removal) | `court-of-owls:grayson` | Sonnet | Tests in `tests/silver/` show the output matches the contract, a bad row is quarantined with a reason, and the run checks in the contract fail the run and leave silver unchanged; logs hold counts only; a real run reports rows in = silver + quarantined; the checks in `AGENTS.md` pass | 2 |
| 4 | Break it on purpose | `court-of-owls:grayson` | Sonnet | A script builds local copies under `data/`: a workbook with rows above the headers, a zip, and a file with bad values. For each, the findings note records the expected result, the actual result and counts. The workbook is loaded with the wrong `header_row`, then fixed and reloaded with `--force` | 3 |
| 5 | Write up findings and map them to the audit | `court-of-owls:oracle` | Sonnet | `docs/slices/superstore.md` says what broke, what was awkward and what is still untested; a private comment on AB#47 says which audit items the slice showed, did not show or never exercised | 4 |

Each PR from tasks 1 to 4 is reviewed by `court-of-owls:damian`. `gordon` also checks the task 3
PR against the contract. Branches are stacked: each task branches from the one before.

After approval: one User Story in area `arkham-asylum\ai-data-lab`, and one GitHub issue per
agent task.

## Risks
- **The license may limit reuse.** The data is never committed; task 1 records the license.
- **The file may not load as it is** (Kaggle copies are often not UTF-8). That is a useful
  finding. A config file under `config/sources/` is the first fix to try.
- **The data may be too clean to break anything.** Task 4 adds the faults.
- **`header_row` only applies to workbooks,** so task 4 has to make a workbook if the download is
  a CSV.
- **The wrong load may behave differently than expected.** Its column names will not match the
  contract, so its rows may be quarantined rather than linger. Task 4 records what happens.
- **A new `src/silver` package needs a packaging change** in `pyproject.toml`, in task 3.
- **A working slice can look like a clean bill of health.** Task 5 lists what was never exercised.
- **A finding may be a security issue.** Only area and severity go in the repo; Critical or High
  gets no fix PR and waits for Michael.

## Open questions
- Which Kaggle upload will you use? Copies of Superstore differ in columns and license.
- Is one order-line table the right first silver table? (Assumed yes.)
