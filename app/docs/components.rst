.. _components:

Components
==============

.. automodule:: grandchallenge.components.models
    :members:

File content validation
-----------------------

Files for interfaces of kind NEWICK, BIOM and Parquet have their content
validated (see ``ComponentInterface.validate_file_content``).
This happens both for user uploads and for the outputs of algorithm and
evaluation jobs (including batch jobs).
An invalid output fails the job with a message describing the problem.

Parquet interfaces
------------------

A Parquet interface must define a ``parquet_schema``.
Validation only reads the metadata in the footer of the file, the data
are never loaded.
For example:

.. code-block:: json

    {
      "columns": [
        {"name": "id", "type": "int64", "nullable": false},
        {"name": "label", "type": "string"}
      ],
      "strict": true,
      "min_rows": 1,
      "max_rows": 1000000
    }

- ``columns`` (required, at least one): the columns that must be present,
  with unique names. Column order is not enforced.
- ``columns[].type`` (required): one of the supported types listed below.
  Types must match exactly, e.g. ``string`` does not match ``large_string``.
- ``columns[].nullable`` (optional, default ``true``): if ``false`` the column
  must not contain nulls. This passes if the column is declared non-nullable
  in the file, or if the row group statistics show a null count of zero.
  If the column is nullable and the file has no null count statistics,
  validation fails.
- ``strict`` (optional, default ``false``): disallow columns that are not
  listed.
- ``min_rows`` / ``max_rows`` (optional): bounds on the total number of rows.

All problems found in a file are reported together.

Supported column types:

.. exec_code::
    :hide:

    import os

    import django

    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
    django.setup()

    from grandchallenge.components.validators import PARQUET_COLUMN_TYPES

    for type_name in PARQUET_COLUMN_TYPES:
        print("  -", type_name)

Adding a check
~~~~~~~~~~~~~~

Checks only use the footer metadata of the file. To add one:

1. Add a function with the signature
   ``check(*, parquet_file, parquet_schema) -> list[str]`` to
   ``grandchallenge.components.validators`` and append it to
   ``PARQUET_CHECKS``. Return a list of user facing error messages.
2. Add the corresponding property to ``PARQUET_SCHEMA_SCHEMA`` in
   ``grandchallenge.components.schemas``.
3. Add any cross-field checks to
   ``ComponentInterface._clean_parquet_schema_for_parquet_kind``.

To support another column type add it to ``PARQUET_COLUMN_TYPES``,
the schema enum is generated from it.
