"""Root Flask entrypoint used by Vercel Python runtime."""

from backend.app import create_app

app = create_app()
