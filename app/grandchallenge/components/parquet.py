"""
Validation of Parquet files against ComponentInterface.parquet_schema.

Validation compares two things:

- The expected schema, ComponentInterface.parquet_schema, which describes
  the expected columns of the file (expected_schema, expected_column)
- The schema found in the footer of the file being validated, an Arrow
  schema made up of fields (file_schema, file_field)

Only the footer metadata of the file is used, the data are never read.
"""

from collections import Counter
from pathlib import Path
from types import MappingProxyType

import pyarrow
from django.core.exceptions import ValidationError
from pyarrow import parquet

# The column types that can be used in an expected schema. This is an explicit
# allowlist so that user input is never evaluated, the keys are also used
# as the enum in PARQUET_SCHEMA_SCHEMA. Extend this to support more types.
PARQUET_COLUMN_TYPES = MappingProxyType(
    {
        "bool": pyarrow.bool_(),
        "int8": pyarrow.int8(),
        "int16": pyarrow.int16(),
        "int32": pyarrow.int32(),
        "int64": pyarrow.int64(),
        "uint8": pyarrow.uint8(),
        "uint16": pyarrow.uint16(),
        "uint32": pyarrow.uint32(),
        "uint64": pyarrow.uint64(),
        "float32": pyarrow.float32(),
        "float64": pyarrow.float64(),
        "string": pyarrow.string(),
        "large_string": pyarrow.large_string(),
        "binary": pyarrow.binary(),
        "large_binary": pyarrow.large_binary(),
        "date32": pyarrow.date32(),
        "date64": pyarrow.date64(),
        **{
            f"timestamp[{unit}]": pyarrow.timestamp(unit)
            for unit in ("s", "ms", "us", "ns")
        },
    }
)

_TYPE_NAMES = MappingProxyType(
    {
        arrow_type: type_name
        for type_name, arrow_type in PARQUET_COLUMN_TYPES.items()
    }
)


def validate_parquet_file(*, file: Path | str, parquet_schema: dict) -> None:
    """
    Validates a parquet file against the expected parquet_schema.

    Runs every check and reports all of the errors together.
    Only the footer of the file is read, the data are never loaded.
    """
    # Each check enforces one rule by comparing the file against the expected
    # schema, and returns user facing error messages. If a new check is
    # configurable add the corresponding property to PARQUET_SCHEMA_SCHEMA.
    checks = (
        _check_unique_field_names,
        _check_expected_columns,
        _check_no_unexpected_fields,
        _check_row_count,
    )

    try:
        with parquet.ParquetFile(Path(file)) as parquet_file:
            errors = [
                error
                for check in checks
                for error in check(
                    parquet_file=parquet_file, expected_schema=parquet_schema
                )
            ]
    except pyarrow.ArrowException as error:
        raise ValidationError(
            "The file is not a valid Parquet file."
        ) from error

    if errors:
        raise ValidationError(errors)


def _check_unique_field_names(
    *, parquet_file: parquet.ParquetFile, expected_schema: dict
) -> list[str]:
    """The field names in the file must be unique"""
    duplicate_names = _get_duplicate_field_names(
        file_schema=parquet_file.schema_arrow
    )

    if duplicate_names:
        return [f"Duplicate columns: {_format_names(names=duplicate_names)}."]
    else:
        return []


def _check_expected_columns(
    *, parquet_file: parquet.ParquetFile, expected_schema: dict
) -> list[str]:
    """Each expected column must be in the file with the expected type"""
    file_schema = parquet_file.schema_arrow
    # Duplicated fields are ambiguous and reported by
    # _check_unique_field_names, so are not checked here
    duplicate_names = _get_duplicate_field_names(file_schema=file_schema)
    file_fields_by_name = {
        file_field.name: file_field
        for file_field in file_schema
        if file_field.name not in duplicate_names
    }

    return [
        error
        for expected_column in expected_schema["columns"]
        if expected_column["name"] not in duplicate_names
        for error in _errors_for_expected_column(
            parquet_file=parquet_file,
            expected_column=expected_column,
            file_fields_by_name=file_fields_by_name,
        )
    ]


def _check_no_unexpected_fields(
    *, parquet_file: parquet.ParquetFile, expected_schema: dict
) -> list[str]:
    """If the expected schema is strict, the file must not have other fields"""
    if not expected_schema.get("strict", False):
        return []

    expected_names = {
        expected_column["name"]
        for expected_column in expected_schema["columns"]
    }
    unexpected_names = set(parquet_file.schema_arrow.names) - expected_names

    if unexpected_names:
        return [
            f"Unexpected columns: {_format_names(names=unexpected_names)}."
        ]
    else:
        return []


def _check_row_count(
    *, parquet_file: parquet.ParquetFile, expected_schema: dict
) -> list[str]:
    """The number of rows in the file must be within the expected bounds"""
    file_num_rows = parquet_file.metadata.num_rows
    errors = []

    if (
        "min_rows" in expected_schema
        and file_num_rows < expected_schema["min_rows"]
    ):
        errors.append(
            f"The file has {file_num_rows} rows, at least "
            f"{expected_schema['min_rows']} are required."
        )

    if (
        "max_rows" in expected_schema
        and file_num_rows > expected_schema["max_rows"]
    ):
        errors.append(
            f"The file has {file_num_rows} rows, at most "
            f"{expected_schema['max_rows']} are allowed."
        )

    return errors


def _get_duplicate_field_names(*, file_schema: pyarrow.Schema) -> set[str]:
    """The field names that occur more than once in the file"""
    return {
        name for name, count in Counter(file_schema.names).items() if count > 1
    }


def _format_names(*, names: set[str]) -> str:
    return ", ".join(repr(name) for name in sorted(names))


def _errors_for_expected_column(
    *,
    parquet_file: parquet.ParquetFile,
    expected_column: dict,
    file_fields_by_name: dict[str, pyarrow.Field],
) -> list[str]:
    """The errors from comparing a single expected column to the file"""
    name = expected_column["name"]

    if name in file_fields_by_name:
        file_field = file_fields_by_name[name]
        expected_type = PARQUET_COLUMN_TYPES[expected_column["type"]]

        if file_field.type == expected_type:
            if expected_column.get("nullable", True):
                return []
            else:
                return _errors_for_non_nullable_field(
                    parquet_file=parquet_file, file_field=file_field
                )
        else:
            return [
                f"Column {name!r} has type "
                f"{_get_type_name(arrow_type=file_field.type)!r}, "
                f"expected {expected_column['type']!r}."
            ]
    else:
        return [f"Column {name!r} is missing."]


def _get_type_name(*, arrow_type: pyarrow.DataType) -> str:
    """The name of the type in PARQUET_COLUMN_TYPES, or the Arrow name"""
    return _TYPE_NAMES.get(arrow_type, str(arrow_type))


def _errors_for_non_nullable_field(
    *, parquet_file: parquet.ParquetFile, file_field: pyarrow.Field
) -> list[str]:
    """The errors if a field that must not contain nulls might contain them"""
    if file_field.nullable:
        null_count = _get_null_count(
            parquet_file=parquet_file, file_field=file_field
        )

        if null_count is None:
            return [
                f"Column {file_field.name!r} must not contain null values, "
                "but it is nullable and the file has no null count "
                "statistics."
            ]
        elif null_count > 0:
            return [f"Column {file_field.name!r} contains null values."]
        else:
            return []
    else:
        return []


def _get_null_count(
    *, parquet_file: parquet.ParquetFile, file_field: pyarrow.Field
) -> int | None:
    """
    The total null count of a field from the row group statistics
    in the footer, or None if the statistics are not available.
    """
    metadata = parquet_file.metadata
    null_count = 0

    for row_group_index in range(metadata.num_row_groups):
        row_group = metadata.row_group(row_group_index)

        for column_index in range(row_group.num_columns):
            column_chunk = row_group.column(column_index)

            if column_chunk.path_in_schema == file_field.name:
                statistics = column_chunk.statistics

                if statistics is not None and statistics.has_null_count:
                    null_count += statistics.null_count
                else:
                    return None

    return null_count
