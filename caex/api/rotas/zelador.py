"""Rotas do zelador: ronda diária (cron), eventos do banco e tarefas para a gestão.

O zelador nunca altera a wiki: ele cria tarefas, e só uma pessoa marca como feita ou descartada.
O site é público: qualquer um lê as tarefas, mas só a gestão (GESTAO_TOKEN) muda o status.
"""
import json
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from caex.api.dependencias import chave_gemini, exigir_bearer, exigir_cron
from caex.banco import db
from caex.comum import caminhos
from caex.ingestao import privacidade
from caex import zelador

router = APIRouter()

StatusDaTarefa = Literal["aberta", "feita", "descartada"]


class MudancaDeStatus(BaseModel):
    status: StatusDaTarefa


class Evento(BaseModel):
    tipo: Literal["pergunta_sem_resposta", "lacuna_marcada"]
    mensagem_id: int | None = None


def armazem():
    """Onde o zelador guarda tarefas e estado no site: o Supabase."""
    if not db.configurado():
        raise HTTPException(status_code=503, detail="O zelador precisa do Supabase configurado (caex/banco/sql/zelador.sql).")
    return zelador.ArmazemSupabase(db)


def criar_modelo(cfg, medidor):
    """Função que chama o Gemini para os agentes. Sem chave, o orçamento vira zero e só as regras grátis rodam."""
    chave = chave_gemini()
    if chave:
        return zelador.criar_llm(chave, medidor)
    cfg["orcamento_usd"] = 0.0

    def sem_modelo(prompt, modelo, agente):
        raise zelador.ErroModelo("sem GEMINI_API_KEY")
    return sem_modelo


def perguntas_do_banco(estado, agora):
    """Perguntas sem resposta dos últimos 30 dias e as novas desde o último ciclo."""
    try:
        janela = zelador.perguntas_sem_resposta_db(db, (agora - timedelta(days=30)).isoformat())
        novas = zelador.perguntas_sem_resposta_db(db, estado.get("perguntas_desde"))
        return janela, novas
    except db.ErroBanco as erro:
        print(f"Zelador sem perguntas do banco: {erro}", flush=True)
        return [], []


def executar_ciclo(armazem_, gatilho, estado=None):
    """Roda um ciclo completo com o que existe no site (banco, sem caixa de entrada em disco)."""
    cfg = zelador.config()
    medidor = zelador.Medidor(cfg["precos"])
    llm = criar_modelo(cfg, medidor)
    agora = datetime.now(timezone.utc)
    estado = estado if estado is not None else armazem_.ler_estado()
    janela, novas = perguntas_do_banco(estado, agora)

    def classificar(titulo, texto):
        return privacidade.classificar(titulo, texto,
                                   chamar_modelo=lambda p: json.dumps(llm(p, cfg["modelo_barato"], "moderador")))

    # No site não há caixa de entrada em disco: o moderador roda pelo terminal (tools/zelador.py).
    relatorio = zelador.rodar_ciclo(armazem_, llm, cfg, medidor, janela, novas, [], classificar, agora,
                                    caminhos.CONHECIMENTO, gatilho=gatilho, estado=estado)
    return {"tarefas_novas": relatorio["tarefas_novas"], "custo": relatorio["custo"],
            "executou": [a["ferramenta"] for a in relatorio["plano"]["executar"]]}


@router.get("/api/zelador/ciclo")
def ronda_diaria(request: Request):
    """Ronda diária, chamada pelo cron da Vercel com `Authorization: Bearer $CRON_SECRET`."""
    exigir_cron(request)
    armazem_ = armazem()
    estado = armazem_.ler_estado()
    pendentes = estado.get("eventos_pendentes", 0)
    estado["eventos_pendentes"] = 0  # a ronda também trata os eventos que ficaram esperando
    return executar_ciclo(armazem_, {"tipo": "cron", "eventos_acumulados": pendentes}, estado)


@router.post("/api/zelador/evento")
def receber_evento(request: Request, evento: Evento):
    """Chamado pelo banco (caex/banco/sql/zelador-eventos.sql) quando algo acontece no chat.

    Acorda o zelador na hora, mas respeita um intervalo mínimo entre ciclos por evento: numa
    rajada de perguntas, só a primeira acorda; as outras ficam anotadas para o próximo ciclo.
    """
    exigir_cron(request)
    armazem_ = armazem()
    estado = armazem_.ler_estado()
    rodar, acumulados = zelador.decidir_evento(estado, datetime.now(timezone.utc), zelador.config()["intervalo_evento_min"])
    if not rodar:
        armazem_.salvar_estado(estado)
        return {"acao": "anotado", "eventos_pendentes": acumulados}
    gatilho = {"tipo": "evento", "motivo": evento.tipo, "eventos_acumulados": acumulados}
    return {"acao": "ciclo", **executar_ciclo(armazem_, gatilho, estado)}


@router.get("/api/zelador/tarefas")
def listar_tarefas(status: StatusDaTarefa | None = "aberta"):
    """Tarefas do zelador com o status pedido (padrão: abertas)."""
    return armazem().listar_tarefas(status=status)


@router.post("/api/zelador/tarefas/{tarefa_id}")
def mudar_status_da_tarefa(tarefa_id: str, dados: MudancaDeStatus, request: Request):
    """Marca uma tarefa como feita, descartada ou aberta de novo. Exige `Authorization: Bearer $GESTAO_TOKEN`."""
    exigir_bearer(request, "GESTAO_TOKEN")
    if not tarefa_id.isalnum() or len(tarefa_id) > 32:
        raise HTTPException(status_code=422, detail="Identificador inválido.")
    if not armazem().mudar_status(tarefa_id, dados.status):
        raise HTTPException(status_code=404, detail="Tarefa não encontrada.")
    return {"id": tarefa_id, "status": dados.status}


@router.get("/api/zelador/ciclos")
def listar_ciclos(limite: int = 10):
    """Últimos ciclos do zelador (de 1 a 50)."""
    return armazem().listar_ciclos(max(1, min(limite, 50)))
