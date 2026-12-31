"""Ponto de entrada do site (a Vercel procura `app` neste arquivo).

O código da API fica em caex/api/. Localmente: uvicorn app:app --reload
"""
from caex.api.main import app  # noqa: F401
