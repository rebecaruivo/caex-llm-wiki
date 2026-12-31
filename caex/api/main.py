"""API do oráculo do CAEX. Todos os dados são fictícios.

Cada assunto tem seu arquivo de rotas em caex/api/rotas/.
"""
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from caex.api.rotas import chat, envio, metricas, paginas, wiki, zelador
from caex.chat.oraculo import carregar_env
from caex.comum import caminhos

carregar_env()

app = FastAPI(
    title="Oráculo do CAEX",
    description="Responde perguntas usando só a wiki. Demo com dados fictícios.",
    version="0.2.0",
)

app.mount("/static", StaticFiles(directory=caminhos.WEB), name="static")
for rotas in (paginas, wiki, chat, metricas, zelador, envio):
    app.include_router(rotas.router)
