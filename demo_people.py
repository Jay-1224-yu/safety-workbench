"""Compatibility launcher for ``backend.operations.demo_people``."""

import runpy

if __name__ == "__main__":
    runpy.run_module("backend.operations.demo_people", run_name="__main__")
