"""Convert one R data file (.rda) holding a data.frame to Parquet, faithfully.

Keeps R's types and variable labels, which pyreadr drops:
  character            -> string
  double               -> float64           (NA and NaN -> null)
  integer              -> int64             (NA -> null)
  logical              -> bool              (NA -> null)
  factor               -> string            (levels decoded)
  Date                 -> date32            (days since 1970-01-01)
  POSIXct, tzone=UTC   -> timestamp[us]     (naive: UTC clock time, as admiral writes it)
Any other class (or a POSIXct in another zone) is refused: an unknown type is never guessed.

Labels go to Arrow field metadata ("label"); the data.frame label to schema metadata.

This file runs as an isolated script on untrusted downloads, so it imports nothing
from the project:
    python -I datagen/rda.py IN.rda OUT.parquet   # prints a JSON description
"""

from __future__ import annotations

import json
import math
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import rdata

R_INT_NA = -2147483648  # R's NA_integer_ / NA for logical
SUPPORTED_CLASSES = {None, ("Date",), ("POSIXct", "POSIXt"), ("factor",)}


class RdaError(ValueError):
    """The file is not a single data.frame of supported column types."""


@dataclass
class ColumnInfo:
    name: str
    r_type: str
    r_class: list[str] | None
    arrow_type: str
    label: str | None


@dataclass
class TableInfo:
    object_name: str
    dataset_label: str | None
    rows: int
    columns: list[ColumnInfo] = field(default_factory=list)


# --------------------------------------------------------------------------- R tree helpers
def _deref(o: Any) -> Any:
    while o is not None and o.info.type.name == "REF":
        o = o.referenced_object
    return o


def _symbol(o: Any) -> str | None:
    o = _deref(o)
    if o is None:
        return None
    v = o.value
    v = getattr(v, "value", v)  # SYM wraps a CHAR
    return v.decode("utf-8") if isinstance(v, bytes) else None


def _attributes(o: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    node = o.attributes
    while node is not None and node.info.type.name == "LIST":
        out[_symbol(node.tag) or "?"] = node.value[0]
        node = node.value[1] if len(node.value) > 1 else None
    return out


def _strings(o: Any) -> list[str | None] | None:
    if o is None:
        return None
    return [None if c.value is None else c.value.decode("utf-8") for c in o.value]


def _single(o: Any) -> str | None:
    s = _strings(o)
    return s[0] if s else None


# --------------------------------------------------------------------------- conversion
def _cells(values: Any) -> list[Any]:
    """Python scalars with R NA as None. rdata returns INT/LGL as numpy masked arrays
    (NA = masked); np.asarray would silently expose the hidden data, so read the mask."""
    if isinstance(values, np.ma.MaskedArray):
        mask = np.ma.getmaskarray(values)
        data = values.data
        return [None if m else data[i].item() for i, m in enumerate(mask)]
    return [v.item() if hasattr(v, "item") else v for v in np.asarray(values)]


def _floats(values: Any) -> list[float | None]:
    return [None if (v is None or math.isnan(v)) else float(v) for v in _cells(values)]


def _ints(values: Any) -> list[int | None]:
    return [None if (v is None or int(v) == R_INT_NA) else int(v) for v in _cells(values)]


def convert_column(name: str, col: Any) -> tuple[pa.Array, ColumnInfo]:
    attrs = _attributes(col)
    r_type = col.info.type.name
    r_class = _strings(attrs.get("class"))
    key = tuple(r_class) if r_class else None
    label = _single(attrs.get("label"))
    if key not in SUPPORTED_CLASSES:
        raise RdaError(f"column {name}: unsupported R class {r_class}")

    if key == ("Date",):
        days = _floats(col.value)
        if any(d is not None and d != int(d) for d in days):
            raise RdaError(f"column {name}: Date with a fractional day")
        arr = pa.array([None if d is None else int(d) for d in days], type=pa.date32())
    elif key == ("POSIXct", "POSIXt"):
        tz = _single(attrs.get("tzone"))
        if tz != "UTC":
            raise RdaError(f"column {name}: POSIXct in time zone {tz!r}; only UTC is accepted")
        secs = _floats(col.value)
        arr = pa.array([None if s is None else round(s * 1_000_000) for s in secs],
                       type=pa.timestamp("us"))
    elif key == ("factor",):
        levels = _strings(attrs.get("levels")) or []
        arr = pa.array([None if i is None else levels[i - 1] for i in _ints(col.value)], type=pa.string())
    elif r_type == "STR":
        arr = pa.array(_strings(col), type=pa.string())
    elif r_type == "REAL":
        arr = pa.array(_floats(col.value), type=pa.float64())
    elif r_type == "INT":
        arr = pa.array(_ints(col.value), type=pa.int64())
    elif r_type == "LGL":
        arr = pa.array([None if v is None else bool(v) for v in _ints(col.value)], type=pa.bool_())
    else:
        raise RdaError(f"column {name}: unsupported R vector type {r_type}")
    return arr, ColumnInfo(name, r_type, r_class, str(arr.type), label)


def read_rda_table(path: Path) -> tuple[pa.Table, TableInfo]:
    parsed = rdata.parser.parse_file(path)
    top = parsed.object
    if top.info.type.name != "LIST" or len(top.value) < 2 or _deref(top.value[1]).info.type.name != "NILVALUE":
        raise RdaError("the file must hold exactly one object")
    name = _symbol(top.tag) or "?"
    df = top.value[0]
    attrs = _attributes(df)
    if "data.frame" not in (_strings(attrs.get("class")) or []):
        raise RdaError(f"object {name} is not a data.frame")
    names = _strings(attrs.get("names")) or []
    arrays, infos = [], []
    for col_name, col in zip(names, df.value, strict=True):
        arr, info = convert_column(col_name, col)
        arrays.append(arr)
        infos.append(info)
    rows = len(arrays[0]) if arrays else 0
    fields = [pa.field(i.name, a.type, metadata={"label": i.label or "", "r_type": i.r_type,
                                                  "r_class": ",".join(i.r_class or [])})
              for i, a in zip(infos, arrays)]
    label = _single(attrs.get("label"))
    schema = pa.schema(fields, metadata={"dataset_label": label or "", "r_object": name})
    table = pa.Table.from_arrays(arrays, schema=schema)
    return table, TableInfo(name, label, rows, infos)


def convert_file(src: Path, dst: Path) -> TableInfo:
    table, info = read_rda_table(src)
    dst.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, dst)
    return info


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: rda.py IN.rda OUT.parquet", file=sys.stderr)
        return 2
    try:
        info = convert_file(Path(argv[0]), Path(argv[1]))
    except RdaError as e:
        print(json.dumps({"error": str(e)}))
        return 1
    print(json.dumps(asdict(info)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
