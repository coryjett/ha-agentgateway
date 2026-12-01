"""Repo-root conftest: put tests/ on the import path so `pytest` run
from the repo root finds the suite, its agw_client loader and the
fixtures it reads, exactly as when pytest is run inside tests/."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / "tests"))
