"""Rotas de leitura da wiki: resumo, fontes e lint. Nenhuma usa modelo."""
import os
from datetime import datetime, timezone

from fastapi import APIRouter

from caex.chat.oraculo import resumo_wiki
from caex.comum import caminhos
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
