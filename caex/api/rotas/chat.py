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
from caex.chat import busca, resiliencia
from caex.chat.oraculo import ErroApi, chave_cache, montar_wiki, reescrever, responder
from caex.comum import caminhos

router = APIRouter()

MAX_ANTERIORES = 5
CHAT_NAO_ENCONTRADO = "Este chat não existe mais. Alguém do CA pode ter apagado."


class Pergunta(BaseModel):
    pergunta: str = Field(min_length=3, max_length=500, examples=["Quando será a Semana de Integração?"])
    chat_id: UUID | None = Field(default=None, description="Vazio cria um chat novo.")
    # Perguntas anteriores da mesma conversa, mandadas pela tela. Só são usadas se o histórico
    # do banco não estiver disponível (assim o chat não "esquece" quando o banco falha).
    anteriores: list[str] = Field(default_factory=list, max_length=10)


class Resposta(BaseModel):
    resposta: str
    fontes: list[str]
    citacoes_invalidas: list[str]
    chat_id: str | None = None
    mensagem_id: int | None = None
    salvo: bool = False
    pergunta_interpretada: str | None = None
    do_cache: bool = False
    # "modelo" (normal), "reserva" (o principal esgotou e outro modelo respondeu)
    # ou "sem_modelo" (nenhum modelo: a resposta só indica páginas da wiki).
    modo: str = "modelo"
    modelo: str | None = None
    paginas_sugeridas: list[dict] = []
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

def perguntas_anteriores(chat_id: str | None, enviadas_pela_tela: list[str]) -> list[str]:
    """Últimas perguntas da conversa: do banco, ou da tela quando o banco não tem.

    Um chat_id que não existe mais dá 404 antes de gastar uma chamada ao modelo.
    """
    anteriores = []
    if chat_id and db.configurado():
        try:
            chat = db.abrir_chat(chat_id)
            anteriores = [m.get("pergunta_interpretada") or m["pergunta"] for m in chat.get("mensagens", [])]
        except db.ChatNaoEncontrado as erro:
            raise HTTPException(status_code=404, detail=CHAT_NAO_ENCONTRADO) from erro
        except db.ErroBanco as erro:
            print(f"Falha ao abrir chat: {erro}", flush=True)
    if not anteriores and enviadas_pela_tela:
        anteriores = [str(p).strip()[:500] for p in enviadas_pela_tela if str(p).strip()]
    return anteriores[-MAX_ANTERIORES:]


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


def buscar_resposta_guardada(interpretada: str, versao: str, modelos: list[str]):
    """Resposta do cache de qualquer modelo da lista, ou (None, None)."""
    if not db.configurado():
        return None, None
    try:
        return resiliencia.buscar_no_cache(db.buscar_cache, lambda m: chave_cache(interpretada, versao, m), modelos)
    except db.ErroBanco as erro:
        print(f"Falha ao ler o cache: {erro}", flush=True)
        return None, None


def responder_com_modelo(interpretada: str, chave: str, modelos: list[str]):
    """Busca as páginas e responde, passando para o modelo reserva se o principal falhar.

    Devolve (resultado, modelo usado, modo, páginas consultadas, modo da busca).
    Sem nenhum modelo disponível, a resposta só indica páginas da wiki (modo "sem_modelo").
    """
    try:
        if not chave:
            raise resiliencia.SemModelo(["sem GEMINI_API_KEY configurada"])
        contexto, paginas, modo_busca = contexto_da_pergunta(interpretada, chave)
        resultado, modelo_usado, falhas = resiliencia.responder_com_reserva(
            lambda m: responder(interpretada, chave, m, wiki=contexto, tentativas=2), modelos, ErroApi)
        for falha in falhas:
            print(f"Modelo falhou, usando o próximo: {falha}", flush=True)
        modo = "modelo" if modelo_usado == modelos[0] else "reserva"
        return resultado, modelo_usado, modo, paginas, modo_busca
    except resiliencia.SemModelo as erro:
        print(f"Sem modelo disponível: {erro}", flush=True)
        resultado = resiliencia.resposta_sem_modelo(interpretada, caminhos.CONHECIMENTO, cota_diaria=erro.cota_diaria)
        return resultado, None, "sem_modelo", [], None


def guardar_no_cache(interpretada: str, versao: str, modelo: str, resultado: dict):
    """Guarda a resposta para a mesma pergunta não chamar o modelo de novo (falha do banco só vai para o log)."""
    try:
        db.guardar_cache(chave_cache(interpretada, versao, modelo), interpretada, versao, modelo, resultado)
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
def perguntar(dados: Annotated[Pergunta, Body()]):
    """Recebe uma pergunta e devolve a resposta do oráculo com as fontes citadas."""
    pergunta = dados.pergunta.strip()
    if len(pergunta) < 3:
        raise HTTPException(status_code=422, detail="Escreva uma pergunta com pelo menos 3 caracteres.")
    chave = chave_gemini()
    chat_id = str(dados.chat_id) if dados.chat_id else None
    anteriores = perguntas_anteriores(chat_id, dados.anteriores)
    modelo = modelo_do_chat()
    modelos = resiliencia.modelos_do_chat(modelo)

    # 1. Completa perguntas que dependem das anteriores ("e quem organiza?"). Se falhar, segue com a original.
    interpretada = pergunta
    if anteriores and chave:
        try:
            interpretada = reescrever(pergunta, anteriores, chave, modelo, tentativas=2)
        except ErroApi as erro:
            print(f"Falha ao reescrever a pergunta: {erro}", flush=True)

    # 2. Cache: mesma pergunta completa + mesma wiki + mesmo modelo = mesma resposta.
    versao = versao_da_wiki()
    guardada, modelo_do_cache = buscar_resposta_guardada(interpretada, versao, modelos)
    paginas_consultadas, modo_busca = [], None
    if guardada:
        resultado = {"resposta": guardada["resposta"], "fontes": guardada["fontes"], "citacoes_invalidas": []}
        modelo_usado, modo = modelo_do_cache or modelo, "modelo"
    else:
        # 3. Busca e resposta. Só entra no cache resposta de modelo sem citação inválida.
        resultado, modelo_usado, modo, paginas_consultadas, modo_busca = responder_com_modelo(interpretada, chave, modelos)
        if modo != "sem_modelo" and db.configurado() and not resultado["citacoes_invalidas"]:
            guardar_no_cache(interpretada, versao, modelo_usado, resultado)

    resultado.update(do_cache=bool(guardada), paginas_consultadas=paginas_consultadas, busca=modo_busca,
                     modo=modo, modelo=modelo_usado, salvo=False)
    # 4. Histórico. Resposta sem modelo não entra: não é resposta da wiki, é um desvio.
    if db.configurado() and modo != "sem_modelo":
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
