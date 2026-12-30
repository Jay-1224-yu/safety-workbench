"""Compatibility launcher for ``backend.knowledge.knowledge_install``."""

import runpy

if __name__ == "__main__":
    runpy.run_module("backend.knowledge.knowledge_install", run_name="__main__")
