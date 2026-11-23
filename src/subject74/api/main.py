"""ASGI entrypoint: `uvicorn subject74.api.main:app`."""

from subject74.api.app import create_app

app = create_app()
