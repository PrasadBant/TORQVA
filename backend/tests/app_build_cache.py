"""Build each distinct request-field validator once per test process.

Several hundred tests build the complete TORQVA application (about 250 routes, 1,400 request fields). FastAPI makes one pydantic TypeAdapter per field, and
that took most of the 0.5 s of every build. An adapter is a stateless function of the annotation, its metadata, the field attributes and the model config,
so equal inputs can share one. Everything else (routes, endpoints, dependencies, services, authentication) is still built anew for every application.
An input that is not plain and hashable is built as before. test_torqva_p5_app_build_cache.py compares an application built with and without this.
"""
from __future__ import annotations

from typing import Any, Annotated, Dict

import fastapi._compat.v2 as v2

REAL = v2.TypeAdapter
_ADAPTERS: Dict[Any, Any] = {}
_PLAIN = (str, int, float, bool, type(None), type)


def _exact(value: Any) -> Any:
    """`value` as a key that keeps 1, 1.0 and True apart. Raises TypeError for anything that is not a plain, immutable value."""
    if isinstance(value, _PLAIN) or repr(value) == "PydanticUndefined":
        return type(value), repr(value), value
    if type(value) is dict and not value:                           # FastAPI's default json_schema_extra
        return dict
    if type(value).__module__ == "annotated_types":                 # Ge, Le, MinLen, ...: frozen dataclasses of plain values
        return type(value), repr(value)
    raise TypeError(type(value))


def adapter(annotated: Any, *, config: Any = None) -> Any:
    if config is not None:                                          # a mutable dict
        return REAL(annotated, config=config)
    try:
        field = annotated.__metadata__[-1]
        parts = field.asdict()
        key = (parts["annotation"], annotated.__origin__, repr(annotated.__origin__), tuple(_exact(m) for m in annotated.__metadata__[:-1]),
               tuple(_exact(m) for m in parts["metadata"]), tuple((k, _exact(v)) for k, v in sorted(parts["attributes"].items())))
        hash(key)
    except (TypeError, AttributeError, KeyError, IndexError):
        return REAL(annotated, config=config)
    if key not in _ADAPTERS:
        _ADAPTERS[key] = REAL(annotated, config=config)
    return _ADAPTERS[key]


class _Adapter:
    """Stands where FastAPI looks up TypeAdapter: callable like the class, and subscriptable for its annotations."""
    def __call__(self, annotated: Any, *, config: Any = None) -> Any:
        return adapter(annotated, config=config)

    def __getitem__(self, item: Any) -> Any:
        return REAL[item]


def install() -> None:
    v2.TypeAdapter = _Adapter()


def uninstall() -> None:
    v2.TypeAdapter = REAL
