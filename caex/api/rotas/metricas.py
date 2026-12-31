"""Rotas de uso do chat: painel semanal, métricas e relatório para a automação semanal."""
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException, Request

from caex.api.dependencias import exigir_banco, exigir_bearer
from caex.banco import db
from caex.chat.oraculo import resumo_wiki
from caex.comum import caminhos
from caex.metricas import painel, relatorio

router = APIRouter()


@router.get("/api/painel")
def ver_painel(semanas: int = 8):
    """Uso do oráculo por semana, para a página /painel (de 4 a 12 semanas)."""
    exigir_banco()
    semanas = min(max(semanas, 4), 12)
    hoje = datetime.now(painel.FUSO).date()
    inicio = painel.semanas_do_periodo(hoje, semanas)[0]
    inicio_utc = datetime.combine(inicio, datetime.min.time(), painel.FUSO).astimezone(timezone.utc)
    try:
        mensagens, envios = db.dados_painel(inicio_utc.isoformat())
    except db.ErroBanco as erro:
        print(f"Falha ao montar o painel: {erro}", flush=True)
        raise HTTPException(status_code=503, detail="Não foi possível montar o painel agora.") from erro
    pendencias, faltando = relatorio.ler_pendencias(caminhos.CONHECIMENTO)
    resumo = resumo_wiki()
    wiki = {
        "paginas": len(resumo.get("paginas", [])),
        "fontes": len(resumo.get("fontes", [])),
        "pendencias": len(pendencias),
        "documentos_faltando": faltando,
    }
    return painel.montar_painel(mensagens, envios, hoje, semanas, wiki)


@router.get("/api/metricas")
def ver_metricas():
    """Quantas perguntas o CA fez e quantas foram respondidas sem chamar o modelo."""
    exigir_banco()
    try:
        return db.metricas()
    except db.ErroBanco as erro:
        print(f"Falha ao ler métricas: {erro}", flush=True)
        raise HTTPException(status_code=503, detail="Não foi possível ler as métricas agora.") from erro


@router.get("/api/relatorio/semanal")
def relatorio_semanal(request: Request, dias: int = 7, hoje: str | None = None):
    """Uso do oráculo no período, para uma automação semanal (ex.: Make).

    Exige `Authorization: Bearer $RELATORIO_TOKEN`, um segredo separado do CRON_SECRET:
    quem lê o relatório não pode disparar a manutenção. `hoje` só muda a janela dos
    prazos da wiki (útil para os dados fictícios, datados em 2030); o período de uso continua o real.
    """
    exigir_bearer(request, "RELATORIO_TOKEN")
    exigir_banco()
    dias = min(max(dias, 1), 31)
    fim = datetime.now(timezone.utc).replace(microsecond=0)
    inicio = fim - timedelta(days=dias)
    try:
        mensagens, envios = db.dados_do_periodo(inicio.isoformat())
    except db.ErroBanco as erro:
        print(f"Falha ao montar o relatório: {erro}", flush=True)
        raise HTTPException(status_code=503, detail="Não foi possível montar o relatório agora.") from erro
    try:
        referencia = date.fromisoformat(hoje) if hoje else fim.date()
    except ValueError as erro:
        raise HTTPException(status_code=422, detail="Use 'hoje' no formato AAAA-MM-DD.") from erro
    return relatorio.montar_relatorio(mensagens, envios, inicio.isoformat(), fim.isoformat(),
                                      base=caminhos.CONHECIMENTO, hoje=referencia)
