#!/usr/bin/env python3
"""Run all Python regressions, preserving temporary fixtures for inspection."""
import pathlib
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
class RetainedDirectory:
    def __init__(self, *args, **kwargs):
        self.name = tempfile.mkdtemp(prefix="cqb-regression-")
    def __enter__(self):
        return self.name
    def __exit__(self, *args):
        pass
tempfile.TemporaryDirectory = RetainedDirectory
root = pathlib.Path(__file__).resolve().parents[1] / "native"
sys.path.insert(0, str(root))
suite = unittest.defaultTestLoader.discover(str(root), pattern="test_*.py")
result = unittest.TextTestRunner(verbosity=1).run(suite)
sys.exit(not result.wasSuccessful())
