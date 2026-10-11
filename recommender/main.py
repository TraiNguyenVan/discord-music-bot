"""Entrypoint for the service.

    fastapi dev recommender/main.py      # local development
    fastapi run recommender/main.py      # production (no reload)

or:  uvicorn recommender.main:app --host 0.0.0.0 --port 8770
"""

from __future__ import annotations

import os

from .app import create_app

app = create_app(os.getenv("RECOMMENDER_DB", "data/recommender.db"))
