"""Bronze write path: every landing file is kept in the raw zone, then parsed if we can.

Raw zone: `<lake_root>/raw/<source>/receive_date=YYYY-MM-DD/<file_hash><ext>`, the exact bytes.
Bronze: `<lake_root>/bronze/<source>/ingest_date=YYYY-MM-DD/<file_hash><run_ts>_<suffix>.parquet`.
`<suffix>` is 8 random hex chars so two loads in the same second never collide.
A file with no reader, missing config or an unusable encoding is held (pending): it stays in the
raw zone, `bronze_unparsed` is logged and the run exits 3. Pending is derived: no bronze file
starts with the file's hash. An unusable lake entry for a hash fails that file (see
`lake_entries.py`). See docs/decisions/0001-bronze-parquet-storage.md and 0002.
"""

import glob
import json
import logging
import os
import secrets
import stat
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import polars as pl

from ingestion.csv_reader import DEFAULT_SEPARATOR, read_csv_as_strings
from ingestion.detect import FileFormat, detect_format, validate_format
from ingestion.excel_reader import read_workbook
from ingestion.json_reader import read_json, read_ndjson
from ingestion.lake_entries import (
    error_fields,
    load_date_folder_problem,
    parquet_problem,
    usable_entries,
)
from ingestion.metadata import hash_file, with_metadata
from ingestion.parquet_reader import read_parquet_as_strings
from ingestion.parsed import ParsedPart
from ingestion.raw_zone import (
    SOURCE_PATTERN,
    landing_files,
    partition_files,
    publish,
    receive_raw,
)
from ingestion.source_config import (
    CONFIG_ROOT,
    SourceConfig,
    load_source_config,
)

logger = logging.getLogger(__name__)

_RUN_TS_FORMAT = "%Y%m%dT%H%M%SZ"
LANDING_ROOT = Path("data/landing")
LAKE_ROOT = Path("lake")
# Delimiter implied by the extension. `.txt` and `.dat` have none: they need config or --delimiter.
_EXTENSION_DELIMITERS = {".csv": DEFAULT_SEPARATOR, ".tsv": "\t", ".psv": "|"}
EXIT_HELD = 3

REASON_NO_READER = "no_reader"
REASON_NEEDS_CONFIG = "needs_config"
REASON_ENCODING = "encoding"
REASON_READY = "ready"


class MissingDelimiterError(ValueError):
    """A delimited file has no delimiter from the flag, config or extension."""


class FileHeld(ValueError):
    """The file is kept but cannot be parsed yet. `reason` is one of the REASON_* values."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


Reader = Callable[[Path, SourceConfig, str | None], list[ParsedPart]]


@dataclass(frozen=True)
class IngestResult:
    """Outcome of one `ingest_file` call."""

    file_name: str
    file_hash: str
    rows: int
    skipped: bool


@dataclass(frozen=True)
class RunSummary:
    """Outcome of one `ingest_landing` run."""

    failed: int
    pending: int


def _validate_source(source: str) -> None:
    # The source becomes a directory name, so keep it from escaping the lake.
    if not SOURCE_PATTERN.fullmatch(source):
        raise ValueError(f"invalid source name: {source!r}")


def _source_dir(lake_root: Path, source: str) -> Path:
    return lake_root / "bronze" / source


def _already_ingested(source_dir: Path, file_hash: str) -> bool:
    """True if bronze holds this hash; BadLakeEntryError if any entry for it is unusable."""
    matches = (
        p
        for p in partition_files(source_dir, "ingest_date")
        if p.name.startswith(file_hash) and p.name.endswith(".parquet")
    )
    return bool(usable_entries("bronze", file_hash, matches, _bronze_entry_problem))


def _bronze_entry_problem(path: Path) -> str | None:
    """Why a bronze entry cannot be used, or None: first its folder, then the file itself."""
    return load_date_folder_problem(path.parent) or parquet_problem(path)


def _target_path(source_dir: Path, file_hash: str, run_at: datetime) -> Path:
    partition = f"ingest_date={run_at:%Y-%m-%d}"
    run_ts = run_at.strftime(_RUN_TS_FORMAT)
    return source_dir / partition / f"{file_hash}{run_ts}_{secrets.token_hex(4)}.parquet"


def resolve_delimiter(path: Path, config: SourceConfig, flag: str | None) -> str:
    """Pick the delimiter: the flag (no-default extensions only), then config, then extension."""
    extension = path.suffix.lower()
    if flag is not None and extension not in _EXTENSION_DELIMITERS:
        return flag
    if config.delimiter is not None:
        return config.delimiter
    default = _EXTENSION_DELIMITERS.get(extension)
    if default is None:
        raise MissingDelimiterError(
            f"no delimiter for {path.name}: set `delimiter` in config or --delimiter"
        )
    return default


def _read_delimited(path: Path, config: SourceConfig, flag: str | None) -> list[ParsedPart]:
    separator = resolve_delimiter(path, config, flag)
    frame = read_csv_as_strings(path, separator=separator, encoding=config.encoding)
    return [ParsedPart(None, frame)]


READERS: dict[FileFormat, Reader] = {
    FileFormat.DELIMITED: _read_delimited,
    FileFormat.XLSX: read_workbook,
    FileFormat.XLS: read_workbook,
    FileFormat.ODS: read_workbook,
    FileFormat.JSON: read_json,
    FileFormat.NDJSON: read_ndjson,
    FileFormat.PARQUET: read_parquet_as_strings,
}


def _check_readable(
    path: Path, file_format: FileFormat | None, config: SourceConfig, flag: str | None
) -> FileFormat:
    """Return the format to parse with, or raise FileHeld saying why the file must wait."""
    if file_format is None or file_format not in READERS:
        raise FileHeld(REASON_NO_READER, f"no reader for {path.name}")
    if file_format is FileFormat.DELIMITED:
        message = ""
        try:
            resolve_delimiter(path, config, flag)
        except MissingDelimiterError as error:
            message = str(error)  # our own fixed text (file name only)
        if message:
            raise FileHeld(REASON_NEEDS_CONFIG, message)
    return file_format


def _load_with_metadata(
    path: Path,
    file_hash: str,
    run_at: datetime,
    config: SourceConfig,
    flag: str | None,
    file_format: FileFormat,
    file_name: str,
) -> pl.DataFrame:
    """Collect right after hashing, then re-hash to prove the file did not change.

    Otherwise a file edited mid-read could leave `_file_hash` not matching the rows.
    """
    undecodable = False
    try:
        parts = READERS[file_format](path, config, flag)
        frame = with_metadata(parts, file_name, file_hash, run_at)
    except UnicodeError:
        undecodable = True  # the error object holds the raw bytes: raise outside the block
    if undecodable:
        raise FileHeld(REASON_ENCODING, f"cannot decode {path.name}")
    if hash_file(path) != file_hash:
        raise RuntimeError(f"file changed during ingestion: {path.name}")
    return frame


def _quote(value: object) -> str:
    if isinstance(value, int | float):
        return str(value)
    return json.dumps(str(value))


# Events that are not INFO: a failed file is an error, a held file is a warning.
_EVENT_LEVELS = {"bronze_error": logging.ERROR, "bronze_unparsed": logging.WARNING}


def _log(event: str, **fields: object) -> None:
    # json.dumps quotes values so spaces or newlines in a file name cannot break key=value.
    pairs = (f"{key}={_quote(value)}" for key, value in fields.items())
    logger.log(_EVENT_LEVELS.get(event, logging.INFO), "%s", " ".join([f"event={event}", *pairs]))


def _elapsed(started: float) -> float:
    return round(time.monotonic() - started, 3)


def _publish_new_file(frame: pl.DataFrame, target: Path) -> None:
    # Absolute: the library takes the path as written.
    publish(target, lambda temp: frame.write_parquet(temp.absolute()))


def _warn_stale_temp_files(source: str, source_dir: Path) -> None:
    """Report `.parquet.tmp` files left by a killed run. They are never deleted here."""
    names = sorted(p.name for p in source_dir.glob("ingest_date=*/*.parquet.tmp"))
    if not names:
        return
    logger.warning(
        "event=bronze_stale_temp source=%s count=%d files=%s",
        json.dumps(source),
        len(names),
        json.dumps(names),
    )


def ingest_csv(
    path: Path,
    source: str,
    lake_root: Path,
    force: bool = False,
    run_at: datetime | None = None,
) -> IngestResult:
    """Load one CSV into bronze. Thin wrapper over `ingest_file` with default config."""
    return ingest_file(path, source, lake_root, force=force, run_at=run_at)


def ingest_file(
    path: Path,
    source: str,
    lake_root: Path,
    force: bool = False,
    run_at: datetime | None = None,
    config: SourceConfig | None = None,
    delimiter: str | None = None,
    file_hash: str | None = None,
    file_format: FileFormat | None = None,
    file_name: str | None = None,
    log_name: str | None = None,
) -> IngestResult:
    """Load one file into bronze; skip it if its hash was already loaded unless `force`.

    An unusable bronze entry for the hash raises BadLakeEntryError, with or without `force`.

    A header-only file is written as a zero-row Parquet file so later runs skip it too.

    `config` holds per-source settings (defaults if None). `delimiter` is the --delimiter flag
    value; it only applies to files with no extension default (`.txt`, `.dat`).

    The format comes from `file_format`, else detection (config, signature, text). A file that
    cannot be parsed yet raises `FileHeld` (a ValueError) with a `reason`. `file_hash` saves a
    second hashing pass when the caller already has it.

    `file_name` is the stored `_file_name` (default: the file's name). Archive members pass
    `<archive>!<member>` here and a member-free `log_name` (default: the file's name) for logs,
    because member names are untrusted and never logged.

    `run_at` (UTC) is injectable for tests; it defaults to now. Existing files are never
    overwritten: a name collision raises FileExistsError.
    """
    _validate_source(source)
    started = time.monotonic()
    log_name = log_name or path.name
    file_name = file_name or path.name
    run_at = (run_at or datetime.now(UTC)).replace(microsecond=0)
    source_dir = _source_dir(lake_root, source)
    config = config or SourceConfig()
    file_hash = file_hash or hash_file(path)
    loaded = _already_ingested(source_dir, file_hash)  # checked even with `force`
    if loaded and not force:
        _log(
            "bronze_skip",
            source=source,
            file_name=log_name,
            file_hash=file_hash,
            duration_s=_elapsed(started),
        )
        return IngestResult(log_name, file_hash, 0, skipped=True)
    file_format = _check_readable(
        path, file_format or detect_format(path, config), config, delimiter
    )
    frame = _load_with_metadata(path, file_hash, run_at, config, delimiter, file_format, file_name)
    target = _target_path(source_dir, file_hash, run_at)
    _publish_new_file(frame, target)
    _log(
        "bronze_write",
        source=source,
        file_name=log_name,
        file_hash=file_hash,
        rows_ingested=frame.height,
        duration_s=_elapsed(started),
    )
    return IngestResult(log_name, file_hash, frame.height, skipped=False)


def _read_root(lake_root: Path) -> Path:
    """The lake root in the form DuckDB takes as written."""
    # DuckDB does not take these two starts as written, so such a root is made absolute.
    if str(lake_root).lower().startswith(("~", "file:")):
        lake_root = lake_root.absolute()
    # Checked last, on the path DuckDB is given.
    if os.sep != "\\" and "\\" in str(lake_root):
        raise ValueError("lake root cannot contain a backslash")
    return lake_root


def _list_bronze_files(source_dir: Path) -> tuple[list[Path], int]:
    """Return (the `*.parquet` files under `source_dir`, the number of symlinks found there).

    A symlink counts if it is a folder or is named `*.parquet`; none is followed. A folder that
    cannot be listed raises. A source folder that does not exist has no files.
    """
    files: list[Path] = []
    links = 0

    def stop(error: OSError) -> None:
        if isinstance(error, FileNotFoundError) and error.filename == str(source_dir):
            return
        raise error

    for folder, subfolders, names in os.walk(source_dir, onerror=stop):
        links += sum(Path(folder, name).is_symlink() for name in subfolders)
        for path in (Path(folder, name) for name in names if name.endswith(".parquet")):
            mode = path.lstat().st_mode
            links += stat.S_ISLNK(mode)
            if stat.S_ISREG(mode):
                files.append(path)
    return sorted(files, key=str), links


def _checked_files(source: str, source_dir: Path) -> list[str]:
    """The bronze files of a source, each escaped so DuckDB reads that file and no other.

    Raises ValueError for a symlink, a backslash in a path or a misplaced file, and
    duckdb.IOException if there are no files. Messages give counts, not paths: a path holds
    names we did not choose.
    """
    files, links = _list_bronze_files(source_dir)
    if links:
        raise ValueError(f"{links} symlink(s) under bronze/{source}: links are not read")
    # DuckDB takes a backslash in a pattern as an escape, so it could read another file.
    if os.sep != "\\" and any("\\" in str(file) for file in files):
        raise ValueError(f"a bronze file path under bronze/{source} cannot contain a backslash")
    misplaced = sum(
        file.parent.parent != source_dir or load_date_folder_problem(file.parent) is not None
        for file in files
    )
    if misplaced:
        raise ValueError(
            f"{misplaced} misplaced bronze file(s): every file must be "
            f"bronze/{source}/ingest_date=YYYY-MM-DD/<name>.parquet under the lake root"
        )
    if not files:
        raise duckdb.IOException(f"no bronze files found for source {source}")
    return [glob.escape(str(file)) for file in files]


def read_bronze(source: str, lake_root: Path) -> duckdb.DuckDBPyRelation:
    """Return a DuckDB relation over every bronze file of a source (missing columns are null).

    The columns are the stored ones, then `_ingest_date` (DATE) last: the load date, taken from
    the folder each file is in. No other folder name in a path becomes a column.

    The files are listed and checked once, when this is called, and the relation reads those
    files: one added later is not read, and removing one makes a query fail.

    `lake_root` names a folder as written. A root that starts with `~` or `file:` is made absolute
    under the current directory first. Raises ValueError if the resulting path or a file path has
    a backslash where that is not the path separator, if there is a symlink inside the source
    folder, if a bronze file is not directly inside an `ingest_date=YYYY-MM-DD` folder of the
    source, or if a file has its own `_ingest_date` column. Raises duckdb.IOException if the
    source has no files, and OSError if a folder cannot be listed.
    """
    _validate_source(source)
    source_dir = _source_dir(_read_root(lake_root), source)
    if ".." in source_dir.parts:
        # DuckDB can collapse `..` as text, which is another folder when it follows a symlink.
        source_dir = source_dir.resolve()
    # `filename` adds each file's path as a column. Readers refuse source columns that start
    # with `_`, so its name cannot clash with one.
    rows = duckdb.sql(
        "select * from read_parquet(?, hive_partitioning = false, union_by_name = true, "
        "filename = '__bronze_path')",
        params=[_checked_files(source, source_dir)],
    )
    if any(column.lower() == "_ingest_date" for column in rows.columns):
        raise ValueError("a bronze file has its own _ingest_date column, which is reserved")
    return rows.project(
        "* exclude (__bronze_path), "
        "cast(regexp_extract(parse_path(__bronze_path, 'system')[-2], "
        "'^ingest_date=([0-9]{4}-[0-9]{2}-[0-9]{2})$', 1) as date) as _ingest_date"
    )


def _prepare(
    source: str, landing_root: Path, config_root: Path | None
) -> tuple[Path, SourceConfig]:
    _validate_source(source)
    folder = landing_root / source
    if not folder.is_dir():
        raise FileNotFoundError(f"landing folder not found: {folder}")
    config = load_source_config(source, config_root or CONFIG_ROOT)
    if config.format is not None:
        validate_format(config.format)  # a config error: fail before anything is copied
    return folder, config


def ingest_landing(
    source: str,
    landing_root: Path,
    lake_root: Path,
    force: bool,
    delimiter: str | None = None,
    config_root: Path | None = None,
) -> RunSummary:
    """Receive and ingest every file in `<landing_root>/<source>/` (hidden and lock files aside).

    Each file is copied to the raw zone, then parsed. Files that cannot be parsed yet are
    counted as pending (`bronze_unparsed` is logged with a reason). Returns the counts.

    One bad file does not stop the rest. Failures are logged with the error type and
    file name only (messages can carry values, so they are not logged); a BadLakeEntryError
    also logs which lake entries are unusable.
    Raises FileNotFoundError if the landing folder is missing.
    """
    from ingestion.archive_ingest import ARCHIVE_FORMATS, ingest_archive  # avoids a cycle

    folder, config = _prepare(source, landing_root, config_root)
    _warn_stale_temp_files(source, _source_dir(lake_root, source))
    files, symlinks = landing_files(folder)
    if symlinks:
        _log("bronze_ignored", source=source, symlinks=symlinks)
    if not files:
        logger.warning("event=bronze_no_files source=%s", json.dumps(source))
        return RunSummary(failed=0, pending=0)
    run_at = datetime.now(UTC).replace(microsecond=0)
    failed = pending = written = skipped = 0
    for path in files:
        try:
            file_hash = hash_file(path)
            is_new = receive_raw(path, source, lake_root, file_hash, run_at)
            _log(
                "bronze_receive",
                source=source,
                file_name=path.name,
                file_hash=file_hash,
                new=int(is_new),
            )
            file_format = detect_format(path, config)
            if file_format in ARCHIVE_FORMATS:
                outcome = ingest_archive(
                    path,
                    file_hash,
                    file_format,
                    source,
                    lake_root,
                    force,
                    run_at,
                    config,
                    delimiter,
                )
                failed += outcome.failed
                pending += outcome.pending
                written += outcome.written
                skipped += outcome.skipped
                continue
            result = ingest_file(
                path,
                source,
                lake_root,
                force=force,
                run_at=run_at,
                config=config,
                delimiter=delimiter,
                file_hash=file_hash,
                file_format=file_format,
            )
        except FileHeld as held:
            pending += 1
            _log(
                "bronze_unparsed",
                source=source,
                file_name=path.name,
                file_hash=file_hash,
                reason=held.reason,
            )
            continue
        except Exception as error:  # noqa: BLE001 - keep going; reported via exit code
            failed += 1
            _log("bronze_error", source=source, file_name=path.name, **error_fields(error))
            continue
        skipped += result.skipped
        written += not result.skipped
    _log(
        "bronze_run",
        source=source,
        files=len(files),
        written=written,
        skipped=skipped,
        pending=pending,
        failed=failed,
    )
    return RunSummary(failed=failed, pending=pending)


def list_pending(
    source: str,
    landing_root: Path,
    lake_root: Path,
    delimiter: str | None = None,
    config_root: Path | None = None,
) -> int:
    """Log one `bronze_pending` line per landing file with no bronze rows yet. Writes nothing.

    Lives in `bronze_cli`; imported here on first call to avoid a circular import.
    """
    from ingestion.bronze_cli import list_pending as _list_pending

    return _list_pending(source, landing_root, lake_root, delimiter, config_root)


def main(argv: list[str] | None = None) -> int:
    """Run the command line (see `bronze_cli.main`); kept so `python -m ingestion.bronze` works."""
    from ingestion.bronze_cli import main as _main

    return _main(argv)


if __name__ == "__main__":
    sys.exit(main())
