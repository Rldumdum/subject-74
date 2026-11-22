"""ASGI entrypoint: `uvicorn yanna.api.main:app`."""

from yanna.api.app import create_app

app = create_app()
