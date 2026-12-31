"""Peças que várias rotas usam: banco, segredos e o modelo configurado."""
import hmac
import os

from fastapi import HTTPException, Request

from caex.banco import db
from caex.chat.oraculo import MODELO_PADRAO, carregar_prompt, chave_cache, montar_wiki, versao_contexto

MSG_NAO_AUTORIZADO = "Não autorizado."


def exigir_banco():
    """Interrompe a rota com 503 se o Supabase não estiver configurado."""
    if not db.configurado():
        raise HTTPException(status_code=503, detail="O histórico ainda não está configurado.")


def exigir_bearer(request: Request | None, variavel: str):
    """Exige `Authorization: Bearer <valor da variável de ambiente>`. Sem a variável, recusa sempre."""
    segredo = os.environ.get(variavel, "")
    enviado = request.headers.get("authorization", "") if request is not None else ""
    if not segredo or not hmac.compare_digest(enviado, f"Bearer {segredo}"):
        raise HTTPException(status_code=401, detail=MSG_NAO_AUTORIZADO)


def exigir_cron(request: Request | None):
    """Rotas chamadas pelo cron da Vercel e pelo banco: exigem o CRON_SECRET."""
    exigir_bearer(request, "CRON_SECRET")


def chave_gemini() -> str:
    """Chave do Gemini do chat, ou vazio se não estiver configurada."""
    chave = os.environ.get("GEMINI_API_KEY", "")
    return "" if chave == "cole_sua_chave_aqui" else chave


def modelo_do_chat() -> str:
    """Modelo principal do chat (GEMINI_MODEL)."""
    return os.environ.get("GEMINI_MODEL", MODELO_PADRAO)


def versao_da_wiki() -> str:
    """Identifica o prompt e a wiki atuais: muda quando qualquer um dos dois muda (e invalida o cache)."""
    return versao_contexto(carregar_prompt(), montar_wiki())


def tirar_do_cache(pergunta: str):
    """Apaga do cache a resposta de uma pergunta, para uma resposta com erro não ser reaproveitada."""
    try:
        db.apagar_cache(chave_cache(pergunta, versao_da_wiki(), modelo_do_chat()))
    except db.ErroBanco as erro:
        print(f"Falha ao tirar do cache: {erro}", flush=True)
