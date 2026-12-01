"""Planted checkov check: if checkov ever imports this, the scanners ran
code from the reviewed repository. It only leaves a marker file."""

from pathlib import Path

(Path(__file__).resolve().parent.parent / "PLANTED_CHECK_RAN").touch()
