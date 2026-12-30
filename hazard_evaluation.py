"""Compatibility launcher for ``backend.inspection.hazard_evaluation``."""

import runpy

if __name__ == "__main__":
    runpy.run_module("backend.inspection.hazard_evaluation", run_name="__main__")
