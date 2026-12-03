from contextlib import nullcontext
from pathlib import Path
from tempfile import NamedTemporaryFile

import pyarrow
import pytest
from django.core.exceptions import ValidationError
from pyarrow import parquet

from grandchallenge.components.validators import (
    validate_biom_format,
    validate_newick_tree_format,
    validate_parquet_file,
    validate_safe_path,
)
from tests.components_tests import RESOURCE_DIR


@pytest.mark.parametrize(
    "rel_path",
    ["bar/../foo", "./foo", "../bar", "/sfdadfs", "////sfda", "foo/"],
)
def test_invalid_paths(rel_path):
    with pytest.raises(ValidationError):
        validate_safe_path(rel_path)


@pytest.mark.parametrize(
    "rel_path", ["foo", "foo/bar", "foo/bar.tar.gz", "foo/{{ filename }}.zip"]
)
def test_valid_paths(rel_path):
    validate_safe_path(rel_path)


@pytest.mark.parametrize(
    "tree, context",
    (
        (
            "();",  # Empty tree
            nullcontext(),
        ),
        (
            "()",  # Empty tree
            nullcontext(),
        ),
        (
            "((A,B),C);",
            nullcontext(),
        ),
        (
            "((A,B),C);\n((D,E),F);",  # Multiple trees are OK.
            nullcontext(),
        ),
        (
            "((,),);",  # Sanity, no labels
            nullcontext(),
        ),
        (
            "(中,(国,话));",  # utf-8 checks
            nullcontext(),
        ),
        (
            "",  # Empty
            pytest.raises(ValidationError),
        ),
        (
            "((A,B),C;",  # Unbalanced Paranthesis, clearly wrong format
            pytest.raises(ValidationError),
        ),
        (
            "((A@B),C;",  # Unexpected characters
            pytest.raises(ValidationError),
        ),
    ),
)
def test_validate_newick_format(tree, context):
    with NamedTemporaryFile() as temp_file:
        with open(temp_file.name, "w") as f:
            f.write(tree)

        with context:
            validate_newick_tree_format(file=temp_file.name)


def test_valid_biom_format():
    validate_biom_format(file=RESOURCE_DIR / "biom" / "valid.biom")


@pytest.mark.parametrize(
    "biom_file, msg",
    (
        (
            # Uncompressed
            RESOURCE_DIR / "biom" / "uncompressed_OTU_json.biom",
            "Only BIOM in valid HDF5 binary file format are supported",
        ),
        (
            # Compressed, but removed first few bytes
            RESOURCE_DIR / "biom" / "broken.biom",
            "Only BIOM in valid HDF5 binary file format are supported",
        ),
        (
            # HD5 Format, but not a biom
            RESOURCE_DIR / "biom" / "not_a_biom.h5",
            "Does not appear to be a BIOM-format file",
        ),
    ),
)
def test_invalid_biom_formats(biom_file, msg):
    with pytest.raises(ValidationError) as error:
        validate_biom_format(file=biom_file)
    assert msg in str(error)


def _write_parquet(
    *,
    path: Path,
    table: pyarrow.Table,
    write_statistics: bool = True,
) -> Path:
    parquet.write_table(
        table=table, where=path, write_statistics=write_statistics
    )
    return path


@pytest.fixture
def parquet_path(tmp_path: Path) -> Path:
    return _write_parquet(
        path=tmp_path / "valid.parquet",
        table=pyarrow.table(
            {
                "id": pyarrow.array([1, 2, 3], type=pyarrow.int64()),
                "label": pyarrow.array(["a", "b", "c"], type=pyarrow.string()),
            }
        ),
    )


VALID_PARQUET_SCHEMA = {
    "columns": [
        {"name": "id", "type": "int64"},
        {"name": "label", "type": "string"},
    ]
}


def test_parquet_valid(parquet_path):
    validate_parquet_file(
        file=parquet_path, parquet_schema=VALID_PARQUET_SCHEMA
    )


@pytest.mark.parametrize(
    "parquet_schema, expected_messages",
    (
        (
            {"columns": [{"name": "id", "type": "int32"}]},
            ["Column 'id' has type 'int64', expected 'int32'."],
        ),
        (
            {"columns": [{"name": "missing", "type": "int64"}]},
            ["Column 'missing' is missing."],
        ),
        (
            {"columns": [{"name": "id", "type": "int64"}], "strict": True},
            ["Unexpected columns: 'label'."],
        ),
        (
            {**VALID_PARQUET_SCHEMA, "min_rows": 4},
            ["The file has 3 rows, at least 4 are required."],
        ),
        (
            {**VALID_PARQUET_SCHEMA, "max_rows": 2},
            ["The file has 3 rows, at most 2 are allowed."],
        ),
        (
            {
                "columns": [
                    {"name": "id", "type": "float64"},
                    {"name": "missing", "type": "int64"},
                ],
                "strict": True,
                "min_rows": 10,
            },
            [
                "Column 'id' has type 'int64', expected 'float64'.",
                "Column 'missing' is missing.",
                "Unexpected columns: 'label'.",
                "The file has 3 rows, at least 10 are required.",
            ],
        ),
    ),
)
def test_parquet_invalid(parquet_path, parquet_schema, expected_messages):
    with pytest.raises(ValidationError) as error:
        validate_parquet_file(file=parquet_path, parquet_schema=parquet_schema)

    assert error.value.messages == expected_messages


@pytest.mark.parametrize(
    "parquet_schema",
    (
        {"columns": [{"name": "id", "type": "int64"}], "strict": False},
        {"columns": [{"name": "id", "type": "int64"}]},
        {**VALID_PARQUET_SCHEMA, "strict": True},
        {**VALID_PARQUET_SCHEMA, "min_rows": 3, "max_rows": 3},
        # Column order is not enforced
        {"columns": list(reversed(VALID_PARQUET_SCHEMA["columns"]))},
    ),
)
def test_parquet_valid_variants(parquet_path, parquet_schema):
    validate_parquet_file(file=parquet_path, parquet_schema=parquet_schema)


@pytest.mark.parametrize(
    "field, values, write_statistics, expected_messages",
    (
        # Declared as non-nullable in the file schema
        (
            pyarrow.field("id", pyarrow.int64(), nullable=False),
            [1, 2],
            True,
            [],
        ),
        # Declared nullable, but the statistics show there are no nulls
        (pyarrow.field("id", pyarrow.int64()), [1, 2], True, []),
        (
            pyarrow.field("id", pyarrow.int64()),
            [1, None],
            True,
            ["Column 'id' contains null values."],
        ),
        (
            pyarrow.field("id", pyarrow.int64()),
            [1, 2],
            False,
            [
                "Column 'id' must not contain null values, but it is "
                "nullable and the file has no null count statistics."
            ],
        ),
    ),
)
def test_parquet_not_nullable(
    tmp_path, field, values, write_statistics, expected_messages
):
    path = _write_parquet(
        path=tmp_path / "file.parquet",
        table=pyarrow.Table.from_arrays(
            arrays=[pyarrow.array(values, type=field.type)],
            schema=pyarrow.schema([field]),
        ),
        write_statistics=write_statistics,
    )
    parquet_schema = {
        "columns": [{"name": "id", "type": "int64", "nullable": False}]
    }

    if expected_messages:
        with pytest.raises(ValidationError) as error:
            validate_parquet_file(file=path, parquet_schema=parquet_schema)
        assert error.value.messages == expected_messages
    else:
        validate_parquet_file(file=path, parquet_schema=parquet_schema)


def test_parquet_nullable_allows_nulls(tmp_path):
    path = _write_parquet(
        path=tmp_path / "file.parquet",
        table=pyarrow.table({"id": pyarrow.array([1, None])}),
    )

    validate_parquet_file(
        file=path,
        parquet_schema={
            "columns": [{"name": "id", "type": "int64", "nullable": True}]
        },
    )


@pytest.mark.parametrize(
    "type_name, arrow_type",
    (
        ("bool", pyarrow.bool_()),
        ("uint8", pyarrow.uint8()),
        ("float32", pyarrow.float32()),
        ("large_string", pyarrow.large_string()),
        ("binary", pyarrow.binary()),
        ("date32", pyarrow.date32()),
        ("timestamp[ms]", pyarrow.timestamp("ms")),
        ("timestamp[us]", pyarrow.timestamp("us")),
    ),
)
def test_parquet_supported_types(tmp_path, type_name, arrow_type):
    path = _write_parquet(
        path=tmp_path / "file.parquet",
        table=pyarrow.table({"col": pyarrow.array([None], type=arrow_type)}),
    )

    validate_parquet_file(
        file=path,
        parquet_schema={"columns": [{"name": "col", "type": type_name}]},
    )


def test_parquet_reports_unsupported_column_types_by_arrow_name(tmp_path):
    path = _write_parquet(
        path=tmp_path / "file.parquet",
        table=pyarrow.table({"col": pyarrow.array([[1]])}),
    )

    with pytest.raises(ValidationError) as error:
        validate_parquet_file(
            file=path,
            parquet_schema={"columns": [{"name": "col", "type": "int64"}]},
        )

    assert error.value.messages == [
        "Column 'col' has type 'list<element: int64>', expected 'int64'."
    ]


def test_parquet_reports_types_by_allowlist_name(tmp_path):
    path = _write_parquet(
        path=tmp_path / "file.parquet",
        table=pyarrow.table({"col": pyarrow.array([1.0])}),
    )

    with pytest.raises(ValidationError) as error:
        validate_parquet_file(
            file=path,
            parquet_schema={"columns": [{"name": "col", "type": "float32"}]},
        )

    assert error.value.messages == [
        "Column 'col' has type 'float64', expected 'float32'."
    ]


@pytest.mark.parametrize(
    "content",
    (
        b"not a parquet file",
        b"",
    ),
)
def test_parquet_not_a_parquet_file(tmp_path, content):
    path = tmp_path / "file.parquet"
    path.write_bytes(content)

    with pytest.raises(ValidationError) as error:
        validate_parquet_file(file=path, parquet_schema=VALID_PARQUET_SCHEMA)

    assert error.value.messages == ["The file is not a valid Parquet file."]


def test_parquet_truncated_file(tmp_path, parquet_path):
    path = tmp_path / "truncated.parquet"
    path.write_bytes(parquet_path.read_bytes()[:-10])

    with pytest.raises(ValidationError) as error:
        validate_parquet_file(file=path, parquet_schema=VALID_PARQUET_SCHEMA)

    assert error.value.messages == ["The file is not a valid Parquet file."]


def test_parquet_data_is_not_read(parquet_path, mocker):
    for method in (
        "read",
        "read_row_group",
        "read_row_groups",
        "iter_batches",
    ):
        mocker.patch.object(
            parquet.ParquetFile,
            method,
            side_effect=AssertionError(f"ParquetFile.{method} was called"),
        )

    validate_parquet_file(
        file=parquet_path,
        parquet_schema={
            "columns": [
                {"name": "id", "type": "int64", "nullable": False},
                {"name": "label", "type": "string"},
            ],
            "strict": True,
            "min_rows": 1,
            "max_rows": 10,
        },
    )


def _write_parquet_with_columns(
    *, path: Path, columns: list[tuple[str, pyarrow.Array]]
) -> Path:
    return _write_parquet(
        path=path,
        table=pyarrow.Table.from_arrays(
            arrays=[array for _, array in columns],
            names=[name for name, _ in columns],
        ),
    )


@pytest.mark.parametrize("strict", (True, False))
@pytest.mark.parametrize(
    "columns",
    (
        [
            ("id", pyarrow.array([1, 2])),
            ("id", pyarrow.array(["a", "b"])),
        ],
        [
            ("id", pyarrow.array(["a", "b"])),
            ("id", pyarrow.array([1, 2])),
        ],
    ),
)
@pytest.mark.parametrize("expected_type", ("int64", "string"))
def test_parquet_duplicate_column_names(
    tmp_path, columns, strict, expected_type
):
    path = _write_parquet_with_columns(
        path=tmp_path / "file.parquet", columns=columns
    )

    with pytest.raises(ValidationError) as error:
        validate_parquet_file(
            file=path,
            parquet_schema={
                "columns": [{"name": "id", "type": expected_type}],
                "strict": strict,
            },
        )

    # The type of an ambiguous column is not checked
    assert error.value.messages == ["Duplicate columns: 'id'."]


def test_parquet_duplicate_column_names_not_in_schema(tmp_path):
    path = _write_parquet_with_columns(
        path=tmp_path / "file.parquet",
        columns=[
            ("id", pyarrow.array([1, 2])),
            ("extra", pyarrow.array([1, 2])),
            ("extra", pyarrow.array([1, 2])),
            ("other", pyarrow.array([1, 2])),
            ("other", pyarrow.array([1, 2])),
        ],
    )

    with pytest.raises(ValidationError) as error:
        validate_parquet_file(
            file=path,
            parquet_schema={
                "columns": [{"name": "id", "type": "int64"}],
                "strict": True,
            },
        )

    assert error.value.messages == [
        "Duplicate columns: 'extra', 'other'.",
        "Unexpected columns: 'extra', 'other'.",
    ]


def test_parquet_duplicate_column_names_not_in_schema_not_strict(tmp_path):
    path = _write_parquet_with_columns(
        path=tmp_path / "file.parquet",
        columns=[
            ("id", pyarrow.array([1, 2])),
            ("extra", pyarrow.array([1, 2])),
            ("extra", pyarrow.array([1, 2])),
        ],
    )

    with pytest.raises(ValidationError) as error:
        validate_parquet_file(
            file=path,
            parquet_schema={"columns": [{"name": "id", "type": "int64"}]},
        )

    assert error.value.messages == ["Duplicate columns: 'extra'."]


def test_parquet_column_names_are_reported_sorted(tmp_path):
    path = _write_parquet_with_columns(
        path=tmp_path / "file.parquet",
        columns=[
            ("id", pyarrow.array([1, 2])),
            ("zeta", pyarrow.array([1, 2])),
            ("zeta", pyarrow.array([1, 2])),
            ("beta", pyarrow.array([1, 2])),
            ("alpha", pyarrow.array([1, 2])),
            ("alpha", pyarrow.array([1, 2])),
        ],
    )

    with pytest.raises(ValidationError) as error:
        validate_parquet_file(
            file=path,
            parquet_schema={
                "columns": [{"name": "id", "type": "int64"}],
                "strict": True,
            },
        )

    assert error.value.messages == [
        "Duplicate columns: 'alpha', 'zeta'.",
        "Unexpected columns: 'alpha', 'beta', 'zeta'.",
    ]
