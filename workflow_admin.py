"""Compatibility launcher for ``backend.operations.workflow_admin``."""

import runpy

if __name__ == "__main__":
    runpy.run_module("backend.operations.workflow_admin", run_name="__main__")
