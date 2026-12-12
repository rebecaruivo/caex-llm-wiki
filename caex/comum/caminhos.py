"""Onde fica cada coisa no repositório. Todo caminho do código sai daqui.

Os caminhos de página e de fonte que vão para o banco, os links e o manifesto
(`wiki/...` e `fontes/...`) são relativos a CONHECIMENTO, nunca à base do repositório.
"""
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]

CONHECIMENTO = RAIZ / "conhecimento"   # wiki/, fontes/ e indice/: os dados que a IA lê e escreve
PROMPTS = RAIZ / "prompts"
WEB = RAIZ / "web"                     # páginas HTML do site
EVALS = RAIZ / "evals"
ENTRADA = RAIZ / "entrada"             # área de trabalho da ingestão (fora do git: tem nomes)
ESTADO_ZELADOR = RAIZ / "zelador"      # tarefas do zelador quando roda sem banco (fora do git)
ARQUIVO_ENV = RAIZ / ".env"


def prompt(nome):
    """Texto de prompts/<nome>.md."""
    return (PROMPTS / f"{nome}.md").read_text(encoding="utf-8")
