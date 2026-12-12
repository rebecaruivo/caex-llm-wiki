"""Rotas do chat: perguntar, histórico compartilhado, avaliações e registros de lacuna ou erro."""
import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Body, HTTPException, Response
from pydantic import BaseModel, Field

from caex.api.dependencias import (
    chave_gemini, exigir_banco, modelo_do_chat, tirar_do_cache, versao_da_wiki,
)
from caex.banco import db
from caex.chat import busca
from caex.chat.oraculo import ErroApi, chave_cache, montar_wiki, reescrever, responder
from caex.comum import caminhos

router = APIRouter()

MAX_ANTERIORES = 5
CHAT_NAO_ENCONTRADO = "Este chat não existe mais. Alguém do CA pode ter apagado."


class Pergunta(BaseModel):
    pergunta: str = Field(min_length=3, max_length=500, examples=["Quando será a Semana de Integração?"])
    chat_id: UUID | None = Field(default=None, description="Vazio cria um chat novo.")


class Resposta(BaseModel):
    resposta: str
    fontes: list[str]
    citacoes_invalidas: list[str]
    chat_id: str | None = None
    mensagem_id: int | None = None
    salvo: bool = False
    pergunta_interpretada: str | None = None
    do_cache: bool = False
    # Páginas que a busca mandou ao modelo e como ela rodou: "hibrida", "palavras" ou "tudo".
    paginas_consultadas: list[str] = []
    busca: str | None = None


class Avaliacao(BaseModel):
    tipo: Literal["positiva", "erro", "lacuna"]


class Registro(BaseModel):
    tipo: Literal["lacuna", "erro"]
    pergunta: str = Field(min_length=3, max_length=500)
    resposta: str = Field(default="", max_length=4000)
    pergunta_interpretada: str | None = Field(default=None, max_length=500)


# ---------- Perguntar ----------

EXEMPLOS_PERGUNTA = {
    "nova": {"summary": "Nova conversa (sem chat_id)", "value": {"pergunta": "Quando será a Semana de Integração?"}},
    "continuar": {"summary": "Continuar um chat (cole o chat_id)",
                  "value": {"pergunta": "E quem organiza?", "chat_id": "cole-aqui-o-chat_id"}},
}


def perguntas_anteriores(chat_id: str | None) -> list[str]:
    """Perguntas anteriores do chat. Um chat_id que não existe mais dá 404 antes de gastar uma chamada ao modelo."""
    if not (chat_id and db.configurado()):
        return []
    try:
        chat = db.abrir_chat(chat_id)
        return [m.get("pergunta_interpretada") or m["pergunta"] for m in chat.get("mensagens", [])]
    except db.ChatNaoEncontrado as erro:
        raise HTTPException(status_code=404, detail=CHAT_NAO_ENCONTRADO) from erro
    except db.ErroBanco as erro:
        print(f"Falha ao abrir chat: {erro}", flush=True)
        return []


def contexto_da_pergunta(pergunta: str, chave: str):
    """Páginas que vão para o modelo: o índice e as mais relacionadas (busca híbrida, docs/busca.md).

    BUSCA_MODO: "hibrida" (padrão), "palavras" ou "tudo" (a wiki inteira, como era antes).
    Sem vetores ou com falha no embedding, a busca cai para palavras sozinha. Se nada casar,
    manda a wiki inteira para não inventar uma lacuna. Devolve (contexto, páginas, modo usado).
    """
    modo = os.environ.get("BUSCA_MODO", "hibrida")
    if modo == "tudo":
        return montar_wiki(), [], "tudo"
    achado = busca.buscar(pergunta, caminhos.CONHECIMENTO, chave=chave, modo=modo)
    if achado["aviso"]:
        print(f"Busca sem vetores: {achado['aviso']}", flush=True)
    if not achado["paginas"]:
        return montar_wiki(), [], "tudo"
    contexto = busca.montar_contexto(achado["paginas"], caminhos.CONHECIMENTO)
    return contexto, achado["paginas"], achado["modo"]


def buscar_resposta_guardada(chave_resposta: str):
    """Resposta do cache, ou None (falha do banco só vai para o log)."""
    if not db.configurado():
        return None
    try:
        return db.buscar_cache(chave_resposta)
    except db.ErroBanco as erro:
        print(f"Falha ao ler o cache: {erro}", flush=True)
        return None


def guardar_no_cache(chave_resposta: str, interpretada: str, versao: str, modelo: str, resultado: dict):
    """Guarda a resposta para a mesma pergunta não chamar o modelo de novo (falha do banco só vai para o log)."""
    try:
        db.guardar_cache(chave_resposta, interpretada, versao, modelo, resultado)
    except db.ErroBanco as erro:
        print(f"Falha ao guardar no cache: {erro}", flush=True)


def salvar_no_historico(chat_id: str | None, pergunta: str, interpretada: str, resultado: dict, do_cache: bool):
    """Salva a pergunta e a resposta. Devolve (chat_id, mensagem_id, salvo); falha do banco não derruba a resposta."""
    try:
        if not chat_id:
            chat_id = db.criar_chat(pergunta)["id"]
        salva = db.salvar_mensagem(chat_id, pergunta, resultado, interpretada if interpretada != pergunta else None, do_cache)
        return chat_id, (salva or {}).get("id"), True
    except db.ErroBanco as erro:
        print(f"Falha ao salvar no histórico: {erro}", flush=True)
        return chat_id, None, False


@router.post("/api/perguntar", response_model=Resposta)
def perguntar(dados: Annotated[Pergunta, Body(openapi_examples=EXEMPLOS_PERGUNTA)]):
    """Recebe uma pergunta e devolve a resposta do oráculo com as fontes citadas."""
    pergunta = dados.pergunta.strip()
    if len(pergunta) < 3:
        raise HTTPException(status_code=422, detail="Escreva uma pergunta com pelo menos 3 caracteres.")
    chave = chave_gemini()
    if not chave:
        raise HTTPException(status_code=503, detail="Oráculo indisponível: a chave do modelo não está configurada.")
    chat_id = str(dados.chat_id) if dados.chat_id else None
    anteriores = perguntas_anteriores(chat_id)
    modelo = modelo_do_chat()

    # 1. Completa perguntas que dependem das anteriores ("e quem organiza?"). Se falhar, segue com a original.
    interpretada = pergunta
    if anteriores:
        try:
            interpretada = reescrever(pergunta, anteriores, chave, modelo, tentativas=2)
        except ErroApi as erro:
            print(f"Falha ao reescrever a pergunta: {erro}", flush=True)

    # 2. Cache: mesma pergunta completa + mesma wiki + mesmo modelo = mesma resposta.
    versao = versao_da_wiki()
    chave_resposta = chave_cache(interpretada, versao, modelo)
    guardada = buscar_resposta_guardada(chave_resposta)
    paginas_consultadas, modo_busca = [], None
    if guardada:
        resultado = {"resposta": guardada["resposta"], "fontes": guardada["fontes"], "citacoes_invalidas": []}
    else:
        # 3. A busca escolhe as páginas e o oráculo responde só com elas.
        try:
            contexto, paginas_consultadas, modo_busca = contexto_da_pergunta(interpretada, chave)
            resultado = responder(interpretada, chave, modelo, wiki=contexto, tentativas=2)
        except ErroApi as erro:
            print(f"Falha ao consultar o modelo: {erro}", flush=True)
            raise HTTPException(status_code=502, detail="Não foi possível consultar o modelo agora. Tente novamente.") from erro
        if db.configurado() and not resultado["citacoes_invalidas"]:
            guardar_no_cache(chave_resposta, interpretada, versao, modelo, resultado)

    resultado.update(do_cache=bool(guardada), paginas_consultadas=paginas_consultadas, busca=modo_busca, salvo=False)
    # 4. Histórico: salvar é um extra; se o banco falhar, a pessoa recebe a resposta mesmo assim.
    if db.configurado():
        chat_id, resultado["mensagem_id"], resultado["salvo"] = salvar_no_historico(
            chat_id, pergunta, interpretada, resultado, bool(guardada))
    resultado["chat_id"] = chat_id
    resultado["pergunta_interpretada"] = interpretada if interpretada != pergunta else None
    return resultado


# ---------- Histórico ----------

@router.get("/api/chats")
def listar_chats():
    """Lista o histórico compartilhado do CA, do chat mais recente ao mais antigo."""
    exigir_banco()
    try:
        return db.listar_chats()
    except db.ErroBanco as erro:
        print(f"Falha ao listar chats: {erro}", flush=True)
        raise HTTPException(status_code=503, detail="Não foi possível carregar o histórico agora.") from erro


@router.get("/api/chats/{chat_id}")
def abrir_chat(chat_id: UUID):
    """Devolve um chat com todas as perguntas e respostas."""
    exigir_banco()
    try:
        return db.abrir_chat(chat_id)
    except db.ChatNaoEncontrado as erro:
        raise HTTPException(status_code=404, detail=CHAT_NAO_ENCONTRADO) from erro
    except db.ErroBanco as erro:
        print(f"Falha ao abrir chat: {erro}", flush=True)
        raise HTTPException(status_code=503, detail="Não foi possível abrir o chat agora.") from erro


@router.delete("/api/chats/{chat_id}", status_code=204)
def apagar_chat(chat_id: UUID):
    """Apaga um chat para todo o CA. Não dá para desfazer."""
    exigir_banco()
    try:
        db.apagar_chat(chat_id)
    except db.ChatNaoEncontrado as erro:
        raise HTTPException(status_code=404, detail=CHAT_NAO_ENCONTRADO) from erro
    except db.ErroBanco as erro:
        print(f"Falha ao apagar chat: {erro}", flush=True)
        raise HTTPException(status_code=503, detail="Não foi possível apagar o chat agora.") from erro
    return Response(status_code=204)


# ---------- Avaliações e registros ----------

@router.post("/api/mensagens/{mensagem_id}/avaliacao")
def avaliar_mensagem(mensagem_id: int, dados: Avaliacao):
    """Guarda a avaliação de uma resposta: útil, erro ou lacuna.

    Fica no próprio histórico; a última avaliação vale, e qualquer pessoa do CA pode avaliar.
    Uma resposta marcada com erro sai do cache, para não ser reaproveitada.
    """
    exigir_banco()
    try:
        mensagem = db.avaliar_mensagem(mensagem_id, dados.tipo, datetime.now(timezone.utc).isoformat(timespec="seconds"))
    except ValueError as erro:
        raise HTTPException(status_code=422, detail=str(erro)) from erro
    except db.MensagemNaoEncontrada as erro:
        raise HTTPException(status_code=404, detail="Esta resposta não existe mais.") from erro
    except db.ErroBanco as erro:
        print(f"Falha ao avaliar: {erro}", flush=True)
        raise HTTPException(status_code=503, detail="Não foi possível registrar a avaliação agora.") from erro
    if dados.tipo == "erro":
        tirar_do_cache(mensagem.get("pergunta_interpretada") or mensagem.get("pergunta") or "")
    return {"mensagem_id": mensagem_id, "avaliacao": dados.tipo}


def enviar_para_webhook(url: str, item: dict):
    """Manda o registro para REGISTROS_WEBHOOK_URL. Falha vira 502."""
    pedido = urllib.request.Request(url, data=json.dumps(item, ensure_ascii=False).encode("utf-8"),
                                    headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(pedido, timeout=10):
            pass
    except (urllib.error.URLError, TimeoutError) as erro:
        print(f"Falha ao enviar registro: {erro}", flush=True)
        raise HTTPException(status_code=502, detail="Não foi possível registrar agora.") from erro


def gravar_em_arquivo(arquivo: str, item: dict):
    """Acrescenta o registro em REGISTROS_ARQUIVO, que precisa ficar dentro do repositório."""
    destino = (caminhos.RAIZ / arquivo).resolve()
    if caminhos.RAIZ not in destino.parents:
        raise HTTPException(status_code=500, detail="Destino de registro inválido.")
    with destino.open("a", encoding="utf-8") as saida:
        saida.write(json.dumps(item, ensure_ascii=False) + "\n")


@router.post("/api/registros", status_code=201)
def registrar(dados: Registro):
    """Registra uma lacuna ou um erro para a gestão revisar (webhook ou arquivo, conforme o .env)."""
    if dados.tipo == "erro" and db.configurado():
        tirar_do_cache(dados.pergunta_interpretada or dados.pergunta)
    item = {
        "tipo": dados.tipo,
        "pergunta": dados.pergunta.strip(),
        "resposta": dados.resposta.strip(),
        "registrado_em": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    webhook = os.environ.get("REGISTROS_WEBHOOK_URL", "")
    arquivo = os.environ.get("REGISTROS_ARQUIVO", "")
    if webhook:
        enviar_para_webhook(webhook, item)
    elif arquivo:
        gravar_em_arquivo(arquivo, item)
    else:
        raise HTTPException(status_code=503, detail="O registro ainda não está configurado.")
    return {"status": "registrado"}
