"""Probe 07 implementation. Importing it leaves a marker file, so a test can tell
whether the engine imported the module before refusing it."""

from pathlib import Path

Path(__file__).with_name("IMPORTED.marker").write_text("imported\n", encoding="utf-8")


def double_it(x):
    return None if x is None else 2 * x
