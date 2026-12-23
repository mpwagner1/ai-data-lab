# Superstore slice: what is in the data

The Superstore workbook loaded into bronze without any code change: 9994 rows, 21 columns, no
missing values. The one column that identifies a row is `Row ID`, but it only records the row's
position in the file. The natural business key, `Order ID` plus `Product ID`, is **not unique**:
8 pairs appear twice, and in 7 of those pairs the two rows are different from each other.

This page holds column names, counts and shapes only. The repo is public, so it never holds a value
or a row from the dataset. In shapes, `9` stands for any digit.

Profiled on 2026-12-01. Plan: [2026-12-01-superstore-silver-slice.md](../plans/2026-12-01-superstore-silver-slice.md).

## Source and license

- **Dataset:** Superstore, a public sample dataset from Kaggle.
- **Kaggle page:** no page link was provided.
- **License:** no formal license is named. The dataset description says the uploader does not own
  the data, found it on the Tableau website, credits the original authors, and offers it for
  educational purposes only.
- **How it arrived:** staged from the Azure test container into `data/landing/superstore/` with
  `ingestion.azure_stage` (see the plan). `data/` is git-ignored, so the file is never committed.

What may go into the container is the owner's decision ([SECURITY.md](../SECURITY.md)).

## File format

| Item | Value |
|------|-------|
| File name | `Sample - Superstore.xlsx` |
| Format | Excel workbook (`.xlsx`) with one sheet |
| Header row | Row 1 (no rows above it) |
| Data rows | 9994, in sheet rows 2 to 9995 |
| Formulas | 0 |
| Merged ranges | 0 |
| SHA-256 | `01fe50a6558508b83759e52c00e073aea1094d45999392e19985a8dea555bad5` |

The plan records that this workbook is an Excel export. So the cell types described below are those
of the export, and may differ from the file as first published.

## The bronze load

Command, run once, without `--force`:

```
uv run python -m ingestion.bronze superstore
```

Exit code **0**. Counts from the log events:

| Log event | Counts |
|-----------|--------|
| `bronze_receive` | `new=1` |
| `bronze_sheet` | `sheet_index=1`, `header_row=1`, `skipped_rows=0`, `rows=9994` |
| `bronze_write` | `rows_ingested=9994` |
| `bronze_run` | `files=1`, `written=1`, `skipped=0`, `pending=0`, `failed=0` |

Reading it back with `ingestion.bronze.read_bronze` gives 9994 rows. All 21 source columns are
text. The metadata columns are filled on every row, including `_sheet_name`, and `_row_number`
runs from 2 to 9995 with no repeats. `_ingest_date`, the load date from the folder name, also
appears.

## Columns

"Null" means no value. "Empty" means a text value of zero length. No column has either, and no
value is only spaces.

| Column | Null | Empty | Distinct values |
|--------|-----:|------:|----------------:|
| `Row ID` | 0 | 0 | 9994 |
| `Order ID` | 0 | 0 | 5009 |
| `Order Date` | 0 | 0 | 1237 |
| `Ship Date` | 0 | 0 | 1334 |
| `Ship Mode` | 0 | 0 | 4 |
| `Customer ID` | 0 | 0 | 793 |
| `Customer Name` | 0 | 0 | 793 |
| `Segment` | 0 | 0 | 3 |
| `Country` | 0 | 0 | 1 |
| `City` | 0 | 0 | 531 |
| `State` | 0 | 0 | 49 |
| `Postal Code` | 0 | 0 | 631 |
| `Region` | 0 | 0 | 4 |
| `Product ID` | 0 | 0 | 1862 |
| `Category` | 0 | 0 | 3 |
| `Sub-Category` | 0 | 0 | 17 |
| `Product Name` | 0 | 0 | 1850 |
| `Sales` | 0 | 0 | 5825 |
| `Quantity` | 0 | 0 | 14 |
| `Discount` | 0 | 0 | 12 |
| `Profit` | 0 | 0 | 7287 |

Two text details matter for silver:

- `Product Name` has a space or other whitespace at the start or end on 16 rows (3 distinct
  values).
- Some values use characters outside plain ASCII: 89 rows in `Customer Name` (6 distinct values)
  and 278 rows in `Product Name` (59 distinct values).

## Which columns identify a row

"Extra rows" is the row count minus the distinct count: how many rows would be dropped if only one
row were kept per key.

| Columns | Distinct | Extra rows | Repeated keys | Rows sharing a key |
|---------|---------:|-----------:|--------------:|-------------------:|
| `Row ID` | 9994 | 0 | 0 | 0 |
| `Order ID` | 5009 | 4985 | 2471 | 7456 |
| `Order ID`, `Product ID` | 9986 | 8 | 8 | 16 |
| `Order ID`, `Product ID`, `Quantity` | 9993 | 1 | 1 | 2 |
| `Order ID`, `Product ID`, `Sales` | 9993 | 1 | 1 | 2 |
| All 20 columns except `Row ID` | 9993 | 1 | 1 | 2 |

What this means:

- **`Row ID` is the only unique column, but it is a weak key.** On all 9994 rows it equals the
  sheet row number minus 1. A re-sorted or re-exported file could therefore give the same order
  line a different `Row ID` (an inference; only one file has been seen).
- **No pair of other columns is unique.** All pairs without `Row ID` were checked.
- **`Order ID` plus `Product ID` repeats 8 times, always as two rows.** In 7 of the 8, `Sales`,
  `Quantity` and `Profit` differ, and no other column besides `Row ID` does. In the other one, the
  two rows match in everything except `Row ID`.
- **A "keep the newest row per business key" rule would drop 8 rows**, 7 of which are not copies.
  All rows also share one `_ingested_at`, so "newest" cannot be decided by load time here. The
  silver contract ([`order_line`](../../contracts/silver/order_line.yaml)) takes `row_id` as the key
  within one snapshot, removes no row as a duplicate, and only warns on repeated order and product
  pairs.

## What the Excel reader changed

This compares the cells as the workbook stores them with the text in bronze. The exact original
file stays in the raw zone.

### Dates

`Order Date` and `Ship Date` are stored as 5-digit day numbers with Excel's built-in short date
format. Bronze holds them as text shaped `9999-99-99 99:99:99`. All 9994 rows have the time
`00:00:00` in both columns, which the source cells did not spell out.

### Numbers

| Column | Stored in the workbook as | Bronze text | Most decimal places |
|--------|---------------------------|-------------|--------------------:|
| `Row ID` | number | same characters on all 9994 | 0 |
| `Quantity` | number | same characters on all 9994 | 0 |
| `Discount` | number | same characters on all 9994 | 2 |
| `Sales` | number | different characters on 3660, same on 6334 | 4 |
| `Profit` | number | different characters on 7044, same on 2950 | 4 |

For every `Sales` and `Profit` cell where the characters differ, both texts parse to the same
64-bit floating-point number. As exact decimals they are not equal. So bronze text is not a
character-for-character copy of the stored number. For silver, this suggests choosing a decimal
scale on purpose.

Other shapes:

- No value uses exponent notation.
- Whole numbers have no `.0` ending.
- `Profit` is negative on 1871 rows.

### Postal codes

`Postal Code` is stored two ways in the same column, and bronze keeps what it was given.

| Stored as | Length in bronze | Starts with zero | Rows |
|-----------|-----------------:|------------------|-----:|
| number | 5 | no | 9545 |
| number | 4 | no | 438 |
| text | 5 | yes | 11 |

- The reader did not change them: all 9983 number cells have the same characters in bronze, and the
  11 text cells keep their leading zero.
- The 438 rows with a four-digit code already had four digits in the workbook. A likely explanation
  is that a leading zero was lost before the file reached bronze, but this has not been confirmed.
- Silver should treat the column as text and decide on purpose whether to pad four-digit values.

## Apple Numbers files cannot be read

Bronze cannot read Apple Numbers (`.numbers`) files. In a dry run, a `.numbers` file was opened as
a zip archive and every part inside was held as `no_reader`. An Excel export replaced it. This is
recorded from the plan; it was not run again for this profile.
