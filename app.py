"""Punto de entrada para el Start Command por defecto de Render (`gunicorn app:app`).

Equivale a `gunicorn config.wsgi:application`.
"""

from config.wsgi import application as app  # noqa: F401
