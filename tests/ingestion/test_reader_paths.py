"""Every reader and `read_bronze` use the path they are given. All data is synthetic."""

import io
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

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
