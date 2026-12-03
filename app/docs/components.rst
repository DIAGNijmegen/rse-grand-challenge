.. _components:

Components
==============

.. automodule:: grandchallenge.components.models
    :members:

File validation
---------------

Files for file interfaces must have an allowed extension and file type
(detected from their content with libmagic).
This is checked for the outputs of algorithm and evaluation jobs and for user
uploads, before the upload is copied to the value.
The allowed types are defined in ``CIV_FILE_EXTENSION_VALIDATOR`` and
``CIV_FILE_MIMETYPE_VALIDATOR`` in ``grandchallenge.components.models``.

Files for interfaces of kind NEWICK, BIOM and Parquet also have their content
validated (see ``ComponentInterface.validate_file_content``).
This happens both for user uploads and for the outputs of algorithm and
evaluation jobs (including batch jobs).
An invalid output fails the job with a message describing the problem.

Once values exist for an interface its ``kind``, ``schema``,
``store_in_database`` and ``parquet_schema`` cannot be changed, as this could
invalidate the existing values. Create a new interface instead.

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
Column names in the file must be unique, whatever the schema, as duplicated
columns cannot be selected by name. Duplicated columns are reported but their
type and nullability are not checked.

Supported column types:

.. exec_code::
    :hide:

    import os

    import django

    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
    django.setup()

    from grandchallenge.components.parquet import PARQUET_COLUMN_TYPES

    for type_name in PARQUET_COLUMN_TYPES:
        print("  -", type_name)

Adding a check
~~~~~~~~~~~~~~

Checks only use the footer metadata of the file. To add one:

1. Add a private function with the signature
   ``_check_...(*, parquet_file, expected_schema) -> list[str]`` to
   ``grandchallenge.components.parquet`` and add it to the ``checks`` in
   ``validate_parquet_file``. ``expected_schema`` is the interface's
   ``parquet_schema``, compare it to the footer metadata of ``parquet_file``.
   Return a list of user facing error messages.
2. If the check is configurable, add the corresponding property to
   ``PARQUET_SCHEMA_SCHEMA`` in ``grandchallenge.components.schemas``.
3. Add any cross-field checks to
   ``ComponentInterface._clean_parquet_schema_for_parquet_kind``.

To support another column type add it to ``PARQUET_COLUMN_TYPES``,
the schema enum is generated from it.
