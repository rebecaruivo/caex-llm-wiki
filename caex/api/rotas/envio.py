"""Rotas do envio de fontes pelo site (desligado até INGEST_ABERTO e o Turnstile serem configurados).

A lógica fica em caex/ingestao/site/; aqui só se traduz o resultado em resposta HTTP.
"""
from uuid import UUID

from fastapi import APIRouter, Body, HTTPException, Request

from caex.api.dependencias import exigir_cron
from caex.banco import db
from caex.ingestao.site import envio, manutencao

router = APIRouter()


def erro_http(erro: envio.ErroEnvio) -> HTTPException:
    """Traduz um envio recusado na resposta HTTP correspondente."""
    return HTTPException(status_code=erro.status, detail=erro.mensagem)


@router.get("/api/enviar/config")
def configuracao():
    """Estado público do formulário; aberto só quando o envio pode aceitar."""
    return envio.configuracao_publica()


@router.post("/api/enviar", status_code=201)
def enviar(request: Request, dados: dict = Body(default={})):
    """Recebe uma fonte e cria o job em `na_fila`."""
    try:
        return envio.receber_envio(dados, request)
    except envio.ErroEnvio as erro:
        raise erro_http(erro) from erro


@router.get("/api/ingest/manutencao")
def executar_manutencao(request: Request):
    """Manutenção diária da fila; exige `Authorization: Bearer $CRON_SECRET`."""
    exigir_cron(request)
    if not db.configurado():
        raise HTTPException(status_code=503, detail=envio.MSG_ENVIO_NAO_CONFIGURADO)
    try:
        return {"status": "ok", **manutencao.executar_manutencao()}
    except db.ErroBanco as erro:
        print(f"Falha na manutenção: {erro}", flush=True)
        raise HTTPException(status_code=503, detail="Não foi possível executar a manutenção agora.") from erro


@router.get("/api/ingest/{job_id}")
def consultar_andamento(job_id: str, request: Request):
    """Andamento público de um envio, com allowlist de campos e limite por IP."""
    try:
        UUID(str(job_id))
    except (ValueError, TypeError, AttributeError) as erro:
        raise HTTPException(status_code=404, detail=envio.MSG_NAO_DISPONIVEL) from erro
    try:
        return envio.consultar_andamento(job_id, request)
    except envio.ErroEnvio as erro:
        raise erro_http(erro) from erro
