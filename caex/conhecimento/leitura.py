"""Leitura do conhecimento (pasta conhecimento/): frontmatter das páginas e manifesto das fontes.

Todo código que lê a wiki ou o manifesto passa por aqui, para o formato ser interpretado de um jeito só.
"""
import json
from pathlib import Path

from caex.comum import caminhos

ARQUIVO_MANIFESTO = "fontes/manifest.json"


def ler_frontmatter(texto: str) -> dict:
    """Bloco entre --- no topo de uma página como dicionário. Listas [a, b] viram listas; null vira None."""
    if not texto.startswith("---"):
        return {}
    dados = {}
    for linha in texto.split("---", 2)[1].strip().splitlines():
        if ":" not in linha:
            continue
        chave, valor = (parte.strip() for parte in linha.split(":", 1))
        if valor.startswith("[") and valor.endswith("]"):
            valor = [item.strip() for item in valor[1:-1].split(",") if item.strip()]
        elif valor == "null":
            valor = None
        dados[chave] = valor
    return dados


def ler_manifesto(base=caminhos.CONHECIMENTO) -> dict:
    """O manifesto inteiro: {"atualizado_em", "aviso", "fontes": [...]}."""
    return json.loads((Path(base) / ARQUIVO_MANIFESTO).read_text(encoding="utf-8"))


def fontes_citaveis(base=caminhos.CONHECIMENTO) -> list[dict]:
    """Fontes que a wiki pode citar: as de uso "wiki" (as em quarentena ficam de fora)."""
    return [f for f in ler_manifesto(base).get("fontes", []) if f.get("uso") == "wiki"]
