"""Rotas de leitura da wiki: resumo, fontes e lint. Nenhuma usa modelo."""
import os
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException
from fastapi.responses import PlainTextResponse

from caex.chat.oraculo import resumo_wiki
from caex.comum import caminhos
from caex.conhecimento import leitura, navegacao
from caex.conhecimento.lint import revisar

router = APIRouter()

REPOSITORIO = os.environ.get("REPOSITORIO_URL", "https://github.com/rebecaruivo/caex-llm-wiki/blob/main")


@router.get("/api/saude")
def saude():
    """Confirma que a API está no ar, sem chamar o Gemini."""
    return {"status": "ok"}


@router.get("/api/wiki")
def resumo():
    """Descreve as páginas, o que falta e as fontes; cada fonte aponta para o arquivo no GitHub."""
    dados = resumo_wiki()
    for fonte in dados["fontes"]:
        fonte["url"] = f"{REPOSITORIO}/conhecimento/{fonte['arquivo']}"
    return dados


@router.get("/api/wiki/pagina")
def ler_pagina(caminho: str = navegacao.PAGINA_INICIAL):
    """Texto (Markdown) de uma página de wiki/. Outros caminhos dão 404."""
    try:
        return navegacao.ler_pagina(caminhos.CONHECIMENTO, caminho)
    except navegacao.NaoEncontrada as erro:
        raise HTTPException(status_code=404, detail="Página não encontrada.") from erro


@router.get("/api/wiki/fontes")
def listar_fontes():
    """Fontes que a wiki pode citar, para a página /wiki abrir cada citação."""
    return navegacao.fontes(caminhos.CONHECIMENTO)


@router.get("/fontes/{caminho:path}", include_in_schema=False)
def ver_fonte(caminho: str):
    """Texto de uma fonte registrada no manifesto com uso "wiki". Outros caminhos dão 404."""
    manifesto = leitura.ler_manifesto(caminhos.CONHECIMENTO)
    permitidos = {f["arquivo"] for f in manifesto["fontes"] if f.get("uso") == "wiki"}
    arquivo = f"fontes/{caminho}"
    if arquivo not in permitidos:
        raise HTTPException(status_code=404, detail="Fonte não encontrada.")
    return PlainTextResponse((caminhos.CONHECIMENTO / arquivo).read_text(encoding="utf-8"))


def sem_email(problema: dict) -> dict:
    """Prepara um problema do lint para o site, sem mostrar e-mails encontrados."""
    detalhe = problema["detalhe"]
    if problema["problema"].startswith("E-mail"):
        detalhe = "Endereço oculto nesta página. Veja no terminal com tools/lint_wiki.py."
    return {chave: problema[chave] for chave in ("tipo", "pagina", "problema", "acao")} | {"detalhe": detalhe}


@router.get("/api/lint")
def lint():
    """Roda a revisão automática da wiki. Não usa IA e não altera nada."""
    resultado = revisar(caminhos.CONHECIMENTO)
    return {
        "gerado_em": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "paginas": resultado["paginas"],
        "testes": resultado["testes"],
        "erros": [sem_email(p) for p in resultado["erros"]],
        "avisos": [sem_email(p) for p in resultado["avisos"]],
    }
