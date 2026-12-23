"""Analytical data platform: raw, validated and analytical tables built from recordings and synthetic datasets. Reads the sources, never changes them.

    schema.py     the one definition of every measured signal (name, unit, sensor, limits) and how a source header maps to it
    catalog.py    SQLite: sources, files, pipeline runs, quality, dataset versions (what exists, and where it came from)
    store.py      Parquet files: atomic replace, compaction, clean-up
    sources.py    what can be ingested, read as raw text
    transforms.py SQL from raw to validated to analytical tables
    pipeline.py   ingest, transform, compact; the same code for batch and for the live recording
    datasets.py   versioned exports with checksums, splits and lineage
    analytics.py  read-only SQL for users: what it may name, and which files it sees
    query_worker.py  the separate, memory-limited process that runs it
    platform.py   what the API and the command line use

Architecture and guarantees: docs/architecture/DATA_PLATFORM.md. DuckDB and PyArrow are imported on first use, so the application starts without them.
"""
