"""Compatibility entry point for the backend AI service."""

from backend.api import ai as _implementation
from backend.api.ai import *  # noqa: F401,F403

if __name__ == "__main__":
    _implementation.main()
