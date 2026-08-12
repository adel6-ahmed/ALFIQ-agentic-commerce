"""HTTP service layer (Phase 3). Transport only; all logic lives in the pipeline."""

from .app import app

__all__ = ["app"]
