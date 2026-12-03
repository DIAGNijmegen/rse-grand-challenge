import subprocess
from collections import Counter
from collections.abc import Callable
from pathlib import Path

import pyarrow
from django.conf import settings
from django.core.exceptions import SuspiciousFileOperation, ValidationError
from django.utils._os import safe_join
from pyarrow import parquet

from grandchallenge.components import VALIDATION_SCRIPT_DIR
from grandchallenge.components.utils.virtualenvs import run_script_in_venv
from grandchallenge.core.error_messages import SystemErrorMessages


def validate_safe_path(value):
    """Ensures that the path is safe and normalised."""
    base = "/input/"

    try:
        new_path = safe_join(base, value)
    except SuspiciousFileOperation:
        raise ValidationError("Relative paths are not allowed.")

    valid_path = new_path[len(base) :]

    if value != valid_path:
        raise ValidationError(f"Invalid file path, should be {valid_path}.")


def validate_no_slash_at_ends(value):
    if value[0] == "/" or value[-1] == "/":
        raise ValidationError("Path must not begin or end with '/'")


def validate_relative_path_not_reserved(value):
    if value.casefold() == "inputs.json".casefold():
        raise ValidationError("This relative path is reserved")


def validate_newick_tree_format(*, file):
    """Validates a Newick tree by passing it through a parser"""
    file = Path(file).resolve()

    try:
        run_script_in_venv(
            venv_location=settings.COMPONENTS_VIRTUAL_ENV_BIOM_LOCATION,
            python_script=VALIDATION_SCRIPT_DIR / "validate_newick.py",
            args=[str(file)],
        )
    except subprocess.CalledProcessError as e:
        error_lines = e.stderr.strip().split("\n")
        for line in error_lines:
            # Pass along any validation errors
            if line.startswith("NewickValidationError"):
                error_message = line.split(":", 1)[1].strip()
                raise ValidationError(
                    error_message or "Does not appear to be a newick tree"
                )
        else:
            raise RuntimeError(
                f"{SystemErrorMessages.UNEXPECTED_ERROR}: {e.stderr}"
            )


def validate_biom_format(*, file):
    """Validates an uploaded BIOM file by passing its content through a parser"""
    file = Path(file).resolve()

    try:
        run_script_in_venv(
            venv_location=settings.COMPONENTS_VIRTUAL_ENV_BIOM_LOCATION,
            python_script=VALIDATION_SCRIPT_DIR / "validate_biom.py",
            args=[str(file)],
        )
    except subprocess.CalledProcessError as e:
        error_lines = e.stderr.strip().split("\n")
        for line in error_lines:
            # Pass along any validation errors
            if line.startswith("BIOMValidationError"):
                error_message = line.split(":", 1)[1].strip()
                raise ValidationError(
                    error_message or "Does not appear to be a BIOM-format file"
                )
        else:
            raise RuntimeError(
                f"{SystemErrorMessages.UNEXPECTED_ERROR}: {e.stderr}"
            )


# The column types that can be used in a parquet_schema. This is an explicit
# allowlist so that user input is never evaluated, the keys are also used
# as the enum in PARQUET_SCHEMA_SCHEMA. Extend this to support more types.
PARQUET_COLUMN_TYPES = {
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

_PARQUET_COLUMN_TYPE_NAMES = {
    arrow_type: type_name
    for type_name, arrow_type in PARQUET_COLUMN_TYPES.items()
}


def _parquet_type_name(*, arrow_type: pyarrow.DataType) -> str:
    return _PARQUET_COLUMN_TYPE_NAMES.get(arrow_type, str(arrow_type))


def _parquet_column_null_count(
    *, parquet_file: parquet.ParquetFile, column_name: str
) -> int | None:
    """
    The total null count of a column from the row group statistics
    in the footer, or None if the statistics are not available.
    """
    metadata = parquet_file.metadata
    null_count = 0

    for row_group_index in range(metadata.num_row_groups):
        row_group = metadata.row_group(row_group_index)

        for column_index in range(row_group.num_columns):
            column_chunk = row_group.column(column_index)

            if column_chunk.path_in_schema == column_name:
                statistics = column_chunk.statistics

                if statistics is not None and statistics.has_null_count:
                    null_count += statistics.null_count
                else:
                    return None

    return null_count


def _check_parquet_column_nullability(
    *,
    parquet_file: parquet.ParquetFile,
    field: pyarrow.Field,
) -> list[str]:
    if field.nullable:
        null_count = _parquet_column_null_count(
            parquet_file=parquet_file, column_name=field.name
        )

        if null_count is None:
            return [
                f"Column {field.name!r} must not contain null values, "
                "but it is nullable and the file has no null count "
                "statistics."
            ]
        elif null_count > 0:
            return [f"Column {field.name!r} contains null values."]
        else:
            return []
    else:
        return []


def _duplicate_parquet_column_names(
    *, arrow_schema: pyarrow.Schema
) -> set[str]:
    """The column names that occur more than once"""
    return {
        name
        for name, count in Counter(arrow_schema.names).items()
        if count > 1
    }


def _format_parquet_column_names(*, names: set[str]) -> str:
    return ", ".join(repr(name) for name in sorted(names))


def check_parquet_unique_column_names(
    *, parquet_file: parquet.ParquetFile, parquet_schema: dict
) -> list[str]:
    duplicate_names = _duplicate_parquet_column_names(
        arrow_schema=parquet_file.schema_arrow
    )

    if duplicate_names:
        formatted_names = _format_parquet_column_names(names=duplicate_names)
        return [f"Duplicate columns: {formatted_names}."]
    else:
        return []


def _check_parquet_column(
    *,
    parquet_file: parquet.ParquetFile,
    column: dict,
    fields: dict[str, pyarrow.Field],
) -> list[str]:
    name = column["name"]

    if name in fields:
        field = fields[name]

        if field.type == PARQUET_COLUMN_TYPES[column["type"]]:
            if column.get("nullable", True):
                return []
            else:
                return _check_parquet_column_nullability(
                    parquet_file=parquet_file, field=field
                )
        else:
            return [
                f"Column {name!r} has type "
                f"{_parquet_type_name(arrow_type=field.type)!r}, "
                f"expected {column['type']!r}."
            ]
    else:
        return [f"Column {name!r} is missing."]


def check_parquet_columns(
    *, parquet_file: parquet.ParquetFile, parquet_schema: dict
) -> list[str]:
    arrow_schema = parquet_file.schema_arrow
    # Duplicated columns are ambiguous and reported by
    # check_parquet_unique_column_names, so are not checked here
    duplicate_names = _duplicate_parquet_column_names(
        arrow_schema=arrow_schema
    )
    fields = {
        field.name: field
        for field in arrow_schema
        if field.name not in duplicate_names
    }
    errors = []

    for column in parquet_schema["columns"]:
        if column["name"] not in duplicate_names:
            errors.extend(
                _check_parquet_column(
                    parquet_file=parquet_file, column=column, fields=fields
                )
            )

    if parquet_schema.get("strict", False):
        expected_names = {
            column["name"] for column in parquet_schema["columns"]
        }
        unexpected_names = {
            name for name in arrow_schema.names if name not in expected_names
        }

        if unexpected_names:
            formatted_names = _format_parquet_column_names(
                names=unexpected_names
            )
            errors.append(f"Unexpected columns: {formatted_names}.")

    return errors


def check_parquet_row_count(
    *, parquet_file: parquet.ParquetFile, parquet_schema: dict
) -> list[str]:
    num_rows = parquet_file.metadata.num_rows
    errors = []

    if "min_rows" in parquet_schema and num_rows < parquet_schema["min_rows"]:
        errors.append(
            f"The file has {num_rows} rows, at least "
            f"{parquet_schema['min_rows']} are required."
        )

    if "max_rows" in parquet_schema and num_rows > parquet_schema["max_rows"]:
        errors.append(
            f"The file has {num_rows} rows, at most "
            f"{parquet_schema['max_rows']} are allowed."
        )

    return errors


# Each check only uses the footer metadata of the parquet file, and must never
# read the data. To add a check, add a function here, and if it is
# configurable add the corresponding property to PARQUET_SCHEMA_SCHEMA.
PARQUET_CHECKS: tuple[Callable[..., list[str]], ...] = (
    check_parquet_unique_column_names,
    check_parquet_columns,
    check_parquet_row_count,
)


def validate_parquet_file(*, file: Path | str, parquet_schema: dict) -> None:
    """
    Validates a parquet file against a parquet_schema.

    Only the footer of the file is read, the data are never loaded.
    """
    try:
        with parquet.ParquetFile(Path(file)) as parquet_file:
            errors = [
                error
                for check in PARQUET_CHECKS
                for error in check(
                    parquet_file=parquet_file, parquet_schema=parquet_schema
                )
            ]
    except pyarrow.ArrowException as error:
        raise ValidationError(
            "The file is not a valid Parquet file."
        ) from error

    if errors:
        raise ValidationError(errors)
