"""Build small synthetic .rda files (no R needed) for tests.

rdata's pandas-based writer fails on pandas 3 string dtypes, so the R object tree is
built directly. Each column is (r_kind, values, label, extra_attrs).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import rdata
from rdata.conversion.to_r import build_r_char, build_r_object
from rdata.parser import RObjectType as T

R_INT_NA = -2147483648


def _ch(v: str | None) -> Any:
    return build_r_char(v, encoding="utf-8")


def _sym(name: str) -> Any:
    return build_r_object(T.SYM, value=_ch(name))


def _nil() -> Any:
    return build_r_object(T.NILVALUE)


def _pairlist(items: list[tuple[str, Any]]) -> Any:
    node = _nil()
    for tag, val in reversed(items):
        node = build_r_object(T.LIST, value=[val, node], tag=_sym(tag))
    return node


def _chars(values: list[str | None]) -> Any:
    return build_r_object(T.STR, value=[_ch(v) for v in values])


def column(kind: str, values: list[Any], label: str | None = None,
           r_class: list[str] | None = None, **attrs: list[str]) -> Any:
    """kind: STR | REAL | INT | LGL. Extra string attributes (e.g. tzone, levels) via kwargs."""
    items: list[tuple[str, Any]] = []
    if label is not None:
        items.append(("label", _chars([label])))
    if r_class:
        items.append(("class", _chars(r_class)))
    for k, v in attrs.items():
        items.append((k, _chars(v)))
    if kind == "STR":
        value: Any = [_ch(v) for v in values]
    elif kind == "REAL":
        value = np.array([np.nan if v is None else v for v in values], dtype=float)
    elif kind in ("INT", "LGL"):
        value = np.array([R_INT_NA if v is None else int(v) for v in values], dtype=np.int32)
    else:
        raise ValueError(kind)
    return build_r_object(getattr(T, kind), value=value, is_object=bool(r_class),
                          attributes=_pairlist(items) if items else None)


def write_rda(path: Path, object_name: str, columns: dict[str, Any],
              dataset_label: str | None = None, r_class: tuple[str, ...] = ("tbl_df", "tbl", "data.frame")) -> Path:
    first = next(iter(columns.values()))
    nrow = len(first.value)
    items = [
        ("names", _chars(list(columns))),
        ("row.names", build_r_object(T.INT, value=np.array([R_INT_NA, -nrow], dtype=np.int32))),
        ("class", _chars(list(r_class))),
    ]
    if dataset_label is not None:
        items.append(("label", _chars([dataset_label])))
    df = build_r_object(T.VEC, value=list(columns.values()), is_object=True, attributes=_pairlist(items))
    r_data = rdata.conversion.convert_python_to_r_data({"x": 1}, file_type="rda")
    r_data.object = build_r_object(T.LIST, value=[df, _nil()], tag=_sym(object_name))
    rdata.unparser.unparse_file(path, r_data, file_type="rda", file_format="xdr", compression="bzip2")
    return path


def sample_adsl(path: Path) -> Path:
    """A 3-row synthetic ADSL covering every supported column kind."""
    return write_rda(path, "adsl", {
        "USUBJID": column("STR", ["S-1", "S-2", None], "Unique Subject Identifier"),
        "AGE": column("REAL", [63.0, None, 40.5], "Age"),
        "N": column("INT", [1, None, 3], "Count"),
        "FL": column("LGL", [1, 0, None], "Logical flag"),
        "TRTSDT": column("REAL", [16072.0, None, 16073.0], "Date of First Exposure", ["Date"]),
        "TRTSDTM": column("REAL", [1388620800.0, None, 1388707200.5], "Datetime of First Exposure",
                          ["POSIXct", "POSIXt"], tzone=["UTC"]),
        "ARM": column("INT", [2, 1, None], "Arm", ["factor"], levels=["Placebo", "Xanomeline"]),
        "ALLNA": column("STR", [None, None, None], "All missing"),
    }, dataset_label="Synthetic ADSL")
