"""Chamada ao Gemini que devolve JSON, com espera em limite por minuto e parada na cota diária.
"""
import json
import os
import re
import time
import urllib.request

from caex.ingestao.config import MAX_TENTATIVAS, MODELO_INGEST
from caex.ingestao.erros import ErroApi, ErroResposta


BASE_URL = os.environ.get("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta")


def ler_json_da_resposta(texto):
    """Interpreta JSON puro ou cercado por bloco Markdown."""
    if not isinstance(texto, str):
        raise ErroResposta("resposta do modelo não é texto")
    limpo = texto.strip()
    if limpo.startswith("```"):
        limpo = re.sub(r"^```(?:json)?\s*", "", limpo)
        limpo = re.sub(r"\s*```$", "", limpo)
    inicio, fim = limpo.find("{"), limpo.rfind("}")
    if inicio == -1 or fim == -1 or fim < inicio:
        raise ErroResposta("resposta do modelo não contém objeto JSON")
    try:
        dados = json.loads(limpo[inicio : fim + 1])
    except json.JSONDecodeError as erro:
        raise ErroResposta(f"JSON inválido na resposta do modelo: {erro}") from erro
    if not isinstance(dados, dict):
        raise ErroResposta("resposta do modelo precisa ser um objeto JSON")
    return dados


def _transporte_urllib(url, cabecalhos, corpo):
    pedido = urllib.request.Request(
        url, data=json.dumps(corpo).encode("utf-8"), headers=cabecalhos, method="POST"
    )
    with urllib.request.urlopen(pedido, timeout=120) as resposta:
        return json.load(resposta)


# Acima disto, esperar não compensa: o worker e os evals preferem falhar
# com uma mensagem clara a ficar parados minutos esperando a cota.
ESPERA_MAXIMA_SEGUNDOS = 90


def detalhes_do_limite(erro):
    """Lê de um erro HTTP do Gemini a cota estourada e a espera sugerida.

    O Google quase nunca manda o cabeçalho `Retry-After`. A espera vem no
    corpo, em `RetryInfo.retryDelay` (ex.: "27s"), e a cota em
    `QuotaFailure.violations[].quotaId`. O corpo do erro não traz o prompt,
    então a cota pode ir para logs públicos.
    """
    cota, espera = None, None
    try:
        corpo = json.loads((erro.read() or b"{}").decode("utf-8", "replace"))
    except (ValueError, OSError, AttributeError, TypeError):
        corpo = {}
    detalhes = (corpo.get("error") or {}).get("details") if isinstance(corpo, dict) else None
    for detalhe in detalhes if isinstance(detalhes, list) else []:
        if not isinstance(detalhe, dict):
            continue
        tipo = str(detalhe.get("@type", ""))
        if tipo.endswith("QuotaFailure"):
            for violacao in detalhe.get("violations") or []:
                identificador = str((violacao or {}).get("quotaId") or "")
                # Se houver mais de uma, a diária é a que manda.
                if identificador and (cota is None or "perday" in identificador.lower()):
                    cota = identificador
        elif tipo.endswith("RetryInfo"):
            achado = re.fullmatch(r"(\d+(?:\.\d+)?)s", str(detalhe.get("retryDelay", "")))
            if achado:
                espera = float(achado.group(1))
    cabecalho = erro.headers.get("Retry-After") if erro.headers is not None else None
    if espera is None and cabecalho and str(cabecalho).strip().isdigit():
        espera = float(cabecalho)
    return cota, espera


def _mensagem_http(codigo, modelo, cota, diaria, tentativa):
    mensagem = f"HTTP {codigo} ao chamar o Gemini ({modelo})"
    if codigo != 429:
        return mensagem
    if diaria:
        return (
            f"{mensagem}: cota diária esgotada [{cota}]. Ela renova à meia-noite "
            "do horário do Pacífico (por volta das 5h em Brasília)"
        )
    if cota:
        return f"{mensagem}: limite [{cota}] continuou estourado após {tentativa} tentativa(s)"
    return f"{mensagem}: limite de uso estourado após {tentativa} tentativa(s)"


def chamar_gemini_json(
    prompt,
    modelo=None,
    chave=None,
    response_schema=None,
    transporte=None,
    tentativas=MAX_TENTATIVAS,
    dormir=None,
):
    """Chama o Gemini exigindo `responseMimeType=application/json` e schema.

    Erros temporários (429, 5xx, conexão) são repetidos. Num 429 a espera vem
    do próprio Google (`RetryInfo.retryDelay` no corpo); cota diária esgotada
    ou espera longa demais encerram na hora, porque repetir só gastaria tempo.
    """
    if response_schema is None:
        from caex.ingestao.compilador import ESQUEMA_RESPOSTA
        response_schema = ESQUEMA_RESPOSTA
    dormir = dormir or time.sleep
    modelo = modelo or MODELO_INGEST
    if chave is None:
        chave = os.environ.get("GEMINI_API_KEY_INGEST") or os.environ.get("GEMINI_API_KEY") or ""
    if not chave:
        raise ErroApi("chave do Gemini ausente; defina GEMINI_API_KEY_INGEST ou GEMINI_API_KEY")

    url = f"{BASE_URL}/models/{modelo}:generateContent"
    cabecalhos = {"Content-Type": "application/json", "x-goog-api-key": chave}
    corpo = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": response_schema,
        },
    }
    transporte = transporte or _transporte_urllib

    for tentativa in range(1, tentativas + 1):
        try:
            dados = transporte(url, cabecalhos, corpo)
            if isinstance(dados, (bytes, str)):
                dados = json.loads(dados)
            partes = dados["candidates"][0]["content"]["parts"]
            texto = "".join(p.get("text", "") for p in partes if not p.get("thought"))
            if not texto.strip():
                raise ErroApi("resposta vazia")
            return texto.strip()
        except ErroApi:
            raise
        except urllib.error.HTTPError as erro:
            cota, sugerida = detalhes_do_limite(erro)
            diaria = bool(cota) and "perday" in cota.lower()
            espera = sugerida if sugerida is not None else 15 * tentativa
            if (
                erro.code not in (429, 500, 502, 503, 504)
                or tentativa == tentativas
                or diaria
                or espera > ESPERA_MAXIMA_SEGUNDOS
            ):
                raise ErroApi(
                    _mensagem_http(erro.code, modelo, cota, diaria, tentativa),
                    status=erro.code,
                    cota=cota,
                    espera=sugerida,
                    modelo=modelo,
                ) from erro
            dormir(espera + 1)
        except (urllib.error.URLError, TimeoutError) as erro:
            if tentativa == tentativas:
                raise ErroApi(f"falha de conexão com o Gemini: {erro}") from erro
            dormir(10 * tentativa)
        except (KeyError, IndexError, TypeError, json.JSONDecodeError) as erro:
            raise ErroApi(f"formato inesperado da resposta do Gemini: {erro}") from erro
    raise ErroApi("tentativas esgotadas")
