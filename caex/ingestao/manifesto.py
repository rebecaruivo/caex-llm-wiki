"""Manifesto das fontes (conhecimento/fontes/manifest.json): IDs, hashes, validação e registro de fontes.
"""
import hashlib
import re
import unicodedata
from collections.abc import Iterable
from datetime import date

from caex.ingestao.config import AUTORIDADE_POR_TIPO, MAX_BYTES, PASTA_POR_TIPO, PREFIXO_POR_TIPO, TIPOS
from caex.ingestao.erros import ErroFonte
from caex.ingestao.privacidade import detectar_pii, sanitizar_titulo, substituir_nomes
from caex.conhecimento import leitura


# Hierarquia de autoridade da especificação §7.4.
AUTORIDADE = {
    "oficial": 4,
    "ca-deliberativa": 3,
    "ca-operacional": 2,
    "relato": 1,
}


def normalizar(texto):
    """Normaliza para comparação: strip, espaços colapsados, minúsculas e NFC."""
    texto = re.sub(r"\s+", " ", texto.strip()).lower()
    return unicodedata.normalize("NFC", texto)


def hash_conteudo(texto):
    """SHA-256 do texto normalizado, usado para duplicatas."""
    return hashlib.sha256(normalizar(texto).encode("utf-8")).hexdigest()


def gerar_source_id(tipo, data, existentes, texto="", sufixo_sempre=False):
    """Gera `PREFIXO-DATA`, acrescentando sufixo hex 6→8→10 em colisão.

    A publicação usa `sufixo_sempre=True` (formato `PREFIXO-DATA-ABCDEF`); o
    parâmetro padrão preserva o comportamento anterior, sem sufixo quando a
    prefixo está livre.
    """
    if tipo not in PREFIXO_POR_TIPO:
        raise ErroFonte(f"tipo inválido para source_id: {tipo!r}")
    prefixo = f"{PREFIXO_POR_TIPO[tipo]}-{data}"
    if not sufixo_sempre and prefixo not in existentes:
        return prefixo
    resumo = hashlib.sha256(normalizar(texto).encode("utf-8")).hexdigest().upper()
    for tamanho in (6, 8, 10):
        candidato = f"{prefixo}-{resumo[:tamanho]}"
        if candidato not in existentes:
            return candidato
    raise ErroFonte(f"não foi possível gerar source_id único para {prefixo}")


def validar_fonte(fonte, tipos=None):
    """Valida e devolve a fonte com campos texto normalizados.

    `tipos` padrão é o do formulário; a compilação em lote passa `TIPOS_LOTE`.
    """
    if not isinstance(fonte, dict):
        raise ErroFonte("a fonte precisa ser um objeto JSON")
    tipos = tipos or TIPOS
    tipo = fonte.get("tipo")
    if tipo not in tipos:
        raise ErroFonte(f"tipo inválido: {tipo!r}; use um de {', '.join(tipos)}")
    titulo = str(fonte.get("titulo", "")).strip()
    if not titulo:
        raise ErroFonte("título vazio")
    data = str(fonte.get("data", "")).strip()
    try:
        date.fromisoformat(data)
    except ValueError as erro:
        raise ErroFonte(f"data inválida: {data!r}; use AAAA-MM-DD") from erro
    texto = fonte.get("texto")
    if not isinstance(texto, str) or not texto.strip():
        raise ErroFonte("texto vazio")
    if len(texto.encode("utf-8")) > MAX_BYTES:
        raise ErroFonte(f"texto acima do limite de {MAX_BYTES} bytes")
    pii = detectar_pii(texto)
    if pii:
        raise ErroFonte(f"PII óbvia detectada: {', '.join(pii)}")
    return {"tipo": tipo, "titulo": titulo, "data": data, "texto": texto}


def carregar_manifesto(base):
    """Lê o manifesto de fontes da base informada."""
    return leitura.ler_manifesto(base)


def ids_manifesto(base):
    """Mapa id → registro de todas as fontes do manifesto."""
    return {fonte["id"]: fonte for fonte in carregar_manifesto(base)["fontes"]}


def fontes_validas_para_compilar(base, source_id):
    """IDs que podem sustentar afirmações, mais o novo `source_id`."""
    validos = {
        fonte_id
        for fonte_id, fonte in ids_manifesto(base).items()
        if fonte.get("uso") != "quarentena" and fonte.get("autoridade") != "nao-confiavel"
    }
    validos.add(source_id)
    return validos


def _normalizar_duplicata(valor):
    return re.sub(r"\s+", " ", str(valor or "").strip()).casefold()


def detectar_duplicata_proxima(fonte, *, source_id=None, manifesto=None, jobs=None):
    """Mesmo tipo, data e título com texto diferente é duplicata próxima.

    A duplicata exata já é recusada na API. Aqui só sinalizamos o caso que a
    gestão precisa conferir, olhando o manifesto e os jobs já existentes.
    """
    tipo = fonte.get("tipo")
    data = str(fonte.get("data") or "")[:10]
    titulo = _normalizar_duplicata(fonte.get("titulo"))
    hash_ = hash_conteudo(fonte.get("texto") or "")
    for item in (manifesto or {}).get("fontes", []):
        if source_id and str(item.get("id")) == str(source_id):
            continue
        if item.get("tipo") != tipo or str(item.get("data") or "")[:10] != data:
            continue
        if _normalizar_duplicata(item.get("titulo")) != titulo:
            continue
        if item.get("hash") and item.get("hash") == hash_:
            continue
        return True
    for item in jobs or []:
        if source_id and str(item.get("source_id")) == str(source_id):
            continue
        if item.get("tipo") != tipo:
            continue
        if str(item.get("data_documento") or "")[:10] != data:
            continue
        if _normalizar_duplicata(item.get("titulo")) != titulo:
            continue
        if item.get("hash_conteudo") == hash_:
            continue
        return True
    return False


def fonte_derivada(texto, nomes=None):
    """Fonte pública: original byte a byte, exceto spans exatos de nome."""
    return substituir_nomes(texto, nomes)


def arquivo_fonte_derivada(source_id, tipo):
    """Caminho relativo da fonte derivada para o tipo informado."""
    if tipo not in PASTA_POR_TIPO:
        raise ErroFonte(f"tipo inválido para fonte derivada: {tipo!r}")
    return f"fontes/{PASTA_POR_TIPO[tipo]}/{source_id}.md"


def entrada_manifesto(
    fonte, source_id, hash_conteudo_, submetido_em, *, nomes=None, arquivo=None
):
    """Monta a entrada pública do manifesto, com título sanitizado."""
    tipo = fonte["tipo"]
    if tipo not in AUTORIDADE_POR_TIPO:
        raise ErroFonte(f"tipo inválido para o manifesto: {tipo!r}")
    return {
        "id": source_id,
        "titulo": sanitizar_titulo(fonte["titulo"], nomes),
        "tipo": tipo,
        "autoridade": AUTORIDADE_POR_TIPO[tipo],
        "data": fonte["data"],
        "arquivo": arquivo or arquivo_fonte_derivada(source_id, tipo),
        "uso": "wiki",
        "origem": "envio",
        "submetido_em": submetido_em,
        "hash": hash_conteudo_,
    }


def ids_existentes(base, existentes: Iterable[str] | None = None) -> set[str]:
    """IDs já usados no manifesto e nos `existentes` informados.

    O contrato é uma coleção de `source_id` (texto). Formatos antigos com
    dicionários ou linhas de job continuam aceitos por compatibilidade.
    """
    ids = {item["id"] for item in carregar_manifesto(base).get("fontes", [])}
    for item in existentes or []:
        if isinstance(item, str):
            ids.add(item)
        elif isinstance(item, dict):
            if item.get("source_id"):
                ids.add(str(item["source_id"]))
            elif item.get("id") and not re.fullmatch(
                r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
                str(item["id"]),
            ):
                ids.add(str(item["id"]))
    return ids
