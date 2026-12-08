"""Root Flask entrypoint used by Vercel Python runtime."""

import logging

try:
    from backend.app import create_app

    app = create_app()
except Exception as error:
    logging.getLogger("sales_dash.startup").error(
        "Application startup failed (%s).", type(error).__name__
    )
    raise
