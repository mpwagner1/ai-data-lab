"""Every reader and `read_bronze` use the path they are given. All data is synthetic."""

import io
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import polars as pl
import pytest
from polars.testing import assert_frame_equal
from test_azure_stage import FakeContainer

from ingestion import azure_stage, bronze
from ingestion.detect import FileFormat
from ingestion.metadata import hash_file
from ingestion.source_config import SourceConfig

Build = Callable[[str], bytes]

_NAMES = ["d[1]", "d?", "*"]
_SIBLING = "d1"
_RUN_AT = datetime(2026, 11, 11, 16, 33, 0, tzinfo=UTC)


def _parquet_bytes(value: str) -> bytes:
    buffer = io.BytesIO()
    pl.DataFrame({"id": [value]}).write_parquet(buffer)
    return buffer.getvalue()


_FORMATS: dict[str, tuple[str, FileFormat, str, Build]] = {
    "csv": (".csv", FileFormat.DELIMITED, "utf-8", lambda v: f"id\n{v}\n".encode()),
    "csv-cp1252": (".csv", FileFormat.DELIMITED, "cp1252", lambda v: f"id\n{v}\n".encode()),
    "tsv": (".tsv", FileFormat.DELIMITED, "utf-8", lambda v: f"id\n{v}\n".encode()),
    "psv": (".psv", FileFormat.DELIMITED, "utf-8", lambda v: f"id\n{v}\n".encode()),
    "json": (".json", FileFormat.JSON, "utf-8", lambda v: f'[{{"id": "{v}"}}]'.encode()),
    "ndjson": (".ndjson", FileFormat.NDJSON, "utf-8", lambda v: f'{{"id": "{v}"}}\n'.encode()),
    "parquet": (".parquet", FileFormat.PARQUET, "utf-8", _parquet_bytes),
}


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "data" / "landing" / "demo").mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture
def home(project: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A temporary HOME, plus a local folder that is really named `~`."""
    folder = project / "home"
    folder.mkdir()
    (project / "~").mkdir()
    monkeypatch.setenv("HOME", str(folder))
    return folder


def _bronze_rows(lake: Path, file_name: str) -> list[tuple[str, str]]:
    return [
        (row["id"], row["_file_hash"])
        for path in (lake / "bronze").rglob("*.parquet")
        for row in pl.read_parquet(path, glob=False).to_dicts()
        if row["_file_name"] == file_name
    ]


def _read_ids(path: Path, file_format: FileFormat, config: SourceConfig) -> list[str]:
    [part] = bronze.READERS[file_format](path, config, None)
    return part.frame.collect()["id"].to_list()


def _assert_loads_own_rows(project: Path, name: str, sibling: str, build: Build) -> None:
    folder = project / "data" / "landing" / "demo"
    (folder / name).write_bytes(build("own"))
    (folder / sibling).write_bytes(build("sibling"))

    assert bronze.main(["demo"]) == 0

    assert _bronze_rows(project / "lake", name) == [("own", hash_file(folder / name))]
    assert _bronze_rows(project / "lake", sibling) == [("sibling", hash_file(folder / sibling))]


@pytest.mark.parametrize("stem", _NAMES)
@pytest.mark.parametrize("kind", _FORMATS)
def test_a_landing_file_loads_its_own_rows(project: Path, kind: str, stem: str) -> None:
    extension, _, encoding, build = _FORMATS[kind]
    config = project / "config" / "sources"
    config.mkdir(parents=True)
    (config / "demo.yaml").write_text(f"encoding: {encoding}\n")

    _assert_loads_own_rows(project, stem + extension, _SIBLING + extension, build)


@pytest.mark.parametrize("stem", _NAMES)
def test_a_landing_workbook_loads_its_own_rows(
    project: Path, ods_bytes: Callable[..., bytes], stem: str
) -> None:
    def build(value: str) -> bytes:
        return ods_bytes([["id"], [value]])

    _assert_loads_own_rows(project, f"{stem}.ods", f"{_SIBLING}.ods", build)


@pytest.mark.parametrize("kind", _FORMATS)
def test_a_reader_takes_a_leading_tilde_as_written(project: Path, home: Path, kind: str) -> None:
    extension, file_format, encoding, build = _FORMATS[kind]
    (project / "~" / f"a{extension}").write_bytes(build("own"))
    (home / f"a{extension}").write_bytes(build("sibling"))

    ids = _read_ids(Path("~") / f"a{extension}", file_format, SourceConfig(encoding=encoding))

    assert ids == ["own"]


def test_the_workbook_reader_takes_a_leading_tilde_as_written(
    project: Path, home: Path, ods_bytes: Callable[..., bytes]
) -> None:
    (project / "~" / "a.ods").write_bytes(ods_bytes([["id"], ["own"]]))
    (home / "a.ods").write_bytes(ods_bytes([["id"], ["sibling"]]))

    assert _read_ids(Path("~/a.ods"), FileFormat.ODS, SourceConfig()) == ["own"]


def _load_into(lake: Path, source_file: Path, value: str) -> bronze.IngestResult:
    source_file.write_bytes(f"id\n{value}\n".encode())
    return bronze.ingest_file(source_file, "demo", lake)


def _ids(lake: Path) -> list[str]:
    return [row[0] for row in bronze.read_bronze("demo", lake).project("id").fetchall()]


@pytest.mark.parametrize("root", ["work [1]", "work?", "work*", "work{1,2}", "**"])
def test_a_lake_root_is_used_as_written(project: Path, root: str) -> None:
    for sibling in ("work 1", "work1", "work2"):
        _load_into(project / sibling / "lake", project / "other.csv", f"sibling {sibling}")
    lake = project / root / "lake"
    _load_into(lake, project / "own.csv", "own")

    assert bronze.ingest_file(project / "own.csv", "demo", lake).skipped
    assert _ids(lake) == ["own"]


def test_a_relative_tilde_lake_root_is_used_as_written(project: Path, home: Path) -> None:
    _load_into(home / "lake", project / "other.csv", "sibling")
    lake = Path("~/lake")
    _load_into(lake, project / "own.csv", "own")

    assert _ids(lake) == ["own"]
    assert len(list((project / "~" / "lake").rglob("*.parquet"))) == 1
    assert len(list((home / "lake").rglob("*.parquet"))) == 1


def test_read_bronze_rejects_a_lake_root_with_a_backslash(project: Path) -> None:
    _load_into(project / "a" / "b" / "lake", project / "other.csv", "sibling")
    lake = project / "a\\b" / "lake"
    _load_into(lake, project / "own.csv", "own")

    with pytest.raises(ValueError, match="backslash"):
        bronze.read_bronze("demo", lake)


def test_a_tilde_root_is_checked_after_it_is_made_absolute(
    project: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _load_into(project / "a" / "b" / "~" / "lake", project / "other.csv", "sibling")
    work = project / "a\\b"
    work.mkdir()
    monkeypatch.chdir(work)
    lake = Path("~/lake")
    _load_into(lake, project / "own.csv", "own")

    with pytest.raises(ValueError, match="backslash"):
        bronze.read_bronze("demo", lake)


def test_a_lake_root_starting_with_file_colon_is_a_folder(project: Path) -> None:
    other = project / "other" / "lake"
    _load_into(other, project / "other.csv", "sibling")
    lake = Path(f"file:{other}")
    _load_into(lake, project / "own.csv", "own")

    assert _ids(lake) == ["own"]


def _load_and_read(lake: Path, source_file: Path) -> pl.DataFrame:
    """Load the same two rows at the same time, so results from two roots can be compared."""
    source_file.write_bytes(b"id,label\n001,alpha\n002,\n")
    bronze.ingest_file(source_file, "demo", lake, run_at=_RUN_AT)
    return bronze.read_bronze("demo", lake).pl().sort("_row_number")


@pytest.mark.parametrize(
    "root",
    [
        "env=prod",
        "ingest_date=1999-01-01",
        "_ingest_date=1999-01-01",
        "_file_name=zz",
        "id=7",
        "work/env=prod/deeper/lake",
        "work/../lake",
    ],
)
@pytest.mark.parametrize("relative", [False, True], ids=["absolute", "relative"])
def test_key_value_folders_in_the_lake_root_do_not_change_the_result(
    project: Path, root: str, relative: bool
) -> None:
    plain = _load_and_read(project / "plain", project / "own.csv")
    lake = Path(root) if relative else project / root

    assert_frame_equal(_load_and_read(lake, project / "own.csv"), plain)


def test_a_lake_root_with_a_doubled_leading_slash_does_not_change_the_result(
    project: Path,
) -> None:
    plain = _load_and_read(project / "plain", project / "own.csv")

    assert_frame_equal(_load_and_read(Path(f"/{project}/lake"), project / "own.csv"), plain)


@pytest.mark.parametrize(
    ("target", "link"),
    [("env=prod/lake", "linked"), ("real", "ingest_date=1999-01-01")],
    ids=["to-a-key-value-folder", "named-like-a-load-date"],
)
def test_a_symlinked_lake_root_does_not_change_the_result(
    project: Path, target: str, link: str
) -> None:
    plain = _load_and_read(project / "plain", project / "own.csv")
    (project / target).mkdir(parents=True)
    (project / link).symlink_to(project / target, target_is_directory=True)

    assert_frame_equal(_load_and_read(project / link, project / "own.csv"), plain)


@pytest.mark.parametrize("root", ["~/lake", "file:lake/x", "file:/lake"])
@pytest.mark.parametrize("folder", ["env=prod", "_file_name=x", "ingest_date=1999-01-01", "id=7"])
def test_a_root_made_absolute_reads_the_same_under_a_key_value_folder(
    project: Path, home: Path, monkeypatch: pytest.MonkeyPatch, folder: str, root: str
) -> None:
    plain = _load_and_read(project / "plain", project / "own.csv")
    work = project / folder
    work.mkdir()
    monkeypatch.chdir(work)

    assert_frame_equal(_load_and_read(Path(root), project / "own.csv"), plain)


def test_a_plain_relative_root_works_under_a_key_value_folder(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = project / "env=prod"
    work.mkdir()
    monkeypatch.chdir(work)
    _load_into(Path("lake"), project / "own.csv", "own")

    assert _ids(Path("lake")) == ["own"]
    assert "env" not in bronze.read_bronze("demo", Path("lake")).columns


_LATE_FOLDERS = ["extra/ingest_date=2026-11-12", "ingest_date=2026-11-12"]
_LATE_IDS = ["misplaced", "well-placed"]


def _add_by_hand(path: Path, value: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({"id": [value]}).write_parquet(path)
    return path


@pytest.mark.parametrize("folder", _LATE_FOLDERS, ids=_LATE_IDS)
def test_a_file_added_between_the_layout_check_and_the_read_is_not_read(
    project: Path, monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    lake = project / "lake"
    _load_into(lake, project / "own.csv", "own")
    late = lake / "bronze" / "demo" / folder / "late.parquet"
    real_sql = duckdb.sql

    def add_then_run(query: str, *args: object, **kwargs: object) -> duckdb.DuckDBPyRelation:
        if "read_parquet" in query and not late.exists():
            _add_by_hand(late, "late")
        return real_sql(query, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(duckdb, "sql", add_then_run)
        relation = bronze.read_bronze("demo", lake)

    assert late.exists()  # the file really was added inside the call
    assert relation.project("id").fetchall() == [("own",)]


@pytest.mark.parametrize("folder", _LATE_FOLDERS, ids=_LATE_IDS)
def test_a_file_added_after_read_bronze_returned_is_not_read(project: Path, folder: str) -> None:
    lake = project / "lake"
    _load_into(lake, project / "own.csv", "own")
    relation = bronze.read_bronze("demo", lake)

    _add_by_hand(lake / "bronze" / "demo" / folder / "late.parquet", "late")

    assert relation.project("id").fetchall() == [("own",)]
    assert relation.count("*").fetchall() == [(1,)]


def test_file_and_folder_names_with_pattern_characters_are_each_read_once(
    project: Path,
) -> None:
    # `a1` and `a2` are what `a[1]`, `a?`, `a*` and `a{1,2}` would match if read as patterns.
    stems = ["a1", "a2", "a[1]", "a?", "a*", "a{1,2}", "a'", 'a"']
    lake = project / "w [1]*?{1,2}'\"" / "lake"
    source_dir = lake / "bronze" / "demo"
    for stem in stems:
        _add_by_hand(source_dir / "ingest_date=2026-11-11" / f"{stem}.parquet", stem)

    assert sorted(_ids(lake)) == sorted(stems)


def test_read_bronze_raises_for_a_parquet_symlink_to_a_file_in_another_lake(
    project: Path,
) -> None:
    _load_into(project / "other" / "lake", project / "other.csv", "sibling")
    lake = project / "lake"
    _load_into(lake, project / "own.csv", "own")
    [target] = (project / "other" / "lake" / "bronze").rglob("*.parquet")
    [own] = (lake / "bronze").rglob("*.parquet")
    (own.parent / "linked.parquet").symlink_to(target)

    with pytest.raises(ValueError):
        bronze.read_bronze("demo", lake)


def test_read_bronze_raises_for_a_load_date_folder_that_links_to_another_source(
    project: Path,
) -> None:
    lake = project / "lake"
    _load_into(lake, project / "own.csv", "own")
    (project / "other.csv").write_bytes(b"id\nsibling\n")
    bronze.ingest_file(project / "other.csv", "other", lake, run_at=_RUN_AT)
    [target] = (lake / "bronze" / "other").iterdir()
    link = lake / "bronze" / "demo" / "ingest_date=1999-01-01"
    link.symlink_to(target, target_is_directory=True)

    with pytest.raises(ValueError):
        bronze.read_bronze("demo", lake)


def test_read_bronze_raises_for_a_file_with_a_backslash_in_its_name(project: Path) -> None:
    lake = project / "lake"
    _load_into(lake, project / "own.csv", "own")
    [own] = (lake / "bronze").rglob("*.parquet")
    _add_by_hand(own.parent / "a\\b.parquet", "by hand")

    with pytest.raises(ValueError, match="backslash"):
        bronze.read_bronze("demo", lake)


def test_read_bronze_raises_for_a_folder_it_cannot_list(
    project: Path, unlistable: Callable[[Path], AbstractContextManager[None]]
) -> None:
    lake = project / "lake"
    _load_into(lake, project / "own.csv", "own")
    closed = _add_by_hand(lake / "bronze" / "demo" / "ingest_date=1999-01-01" / "a.parquet", "a")

    with unlistable(closed.parent), pytest.raises(PermissionError):
        bronze.read_bronze("demo", lake)


@pytest.mark.parametrize("make_folder", [False, True], ids=["no-folder", "empty-folder"])
def test_read_bronze_raises_a_duckdb_io_error_for_a_source_with_no_files(
    project: Path, make_folder: bool
) -> None:
    if make_folder:
        (project / "lake" / "bronze" / "demo").mkdir(parents=True)

    with pytest.raises(duckdb.IOException):
        bronze.read_bronze("demo", project / "lake")


def test_only_lower_case_parquet_names_are_read_and_dot_names_count(project: Path) -> None:
    source_dir = project / "lake" / "bronze" / "demo"
    day = source_dir / "ingest_date=2026-11-11"
    for name in ["a.parquet", ".hidden.parquet", "b.PARQUET", "c.parquet.tmp"]:
        _add_by_hand(day / name, name)

    assert sorted(_ids(project / "lake")) == [".hidden.parquet", "a.parquet"]


def test_a_query_fails_once_a_listed_file_is_removed(project: Path) -> None:
    lake = project / "lake"
    _load_into(lake, project / "own.csv", "own")
    relation = bronze.read_bronze("demo", lake)

    [own] = (lake / "bronze").rglob("*.parquet")
    own.unlink()

    with pytest.raises(duckdb.IOException):
        relation.fetchall()


def test_a_root_with_dot_dot_after_a_symlink_reads_what_was_loaded_there(project: Path) -> None:
    # The `[1]` makes DuckDB treat the path as a pattern, where it collapses `..` as text.
    _load_into(project / "w[1]" / "lake", project / "other.csv", "sibling")
    (project / "far" / "inner").mkdir(parents=True)
    (project / "link").symlink_to(project / "far" / "inner", target_is_directory=True)
    lake = project / "link" / ".." / "w[1]" / "lake"
    _load_into(lake, project / "own.csv", "own")

    assert _ids(lake) == ["own"]


def test_a_file_name_is_not_read_as_a_pattern_under_a_plain_root(project: Path) -> None:
    stems = ["a1", "a[1]", "a?", "a*"]
    day = project / "lake" / "bronze" / "demo" / "ingest_date=2026-11-11"
    for stem in stems:
        _add_by_hand(day / f"{stem}.parquet", stem)

    assert sorted(_ids(project / "lake")) == sorted(stems)


def test_a_symlinked_source_folder_is_read(project: Path) -> None:
    lake = project / "lake"
    _load_into(lake, project / "own.csv", "own")
    source_dir = lake / "bronze" / "demo"
    source_dir.rename(project / "moved")
    source_dir.symlink_to(project / "moved", target_is_directory=True)

    assert _ids(lake) == ["own"]


@pytest.mark.parametrize("stem", _NAMES)
def test_staging_writes_each_blob_under_its_own_name(tmp_path: Path, stem: str) -> None:
    folder = tmp_path / "orders"
    folder.mkdir()
    (folder / f"{_SIBLING}.csv").write_bytes(b"id\nsibling\n")
    container = FakeContainer({f"orders/{stem}.csv": b"id\nown\n"})

    summary = azure_stage.stage(container, "orders", "orders/", tmp_path)

    assert summary.staged == 1
    assert (folder / f"{stem}.csv").read_bytes() == b"id\nown\n"
    assert (folder / f"{_SIBLING}.csv").read_bytes() == b"id\nsibling\n"
