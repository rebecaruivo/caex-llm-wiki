"""Leitura da wiki para a página /wiki: páginas e fontes, sem modelo.

Só serve arquivos .md dentro de wiki/ e fontes registradas no manifesto com uso "wiki".
Qualquer outro caminho (../, .env, fontes/ fora do manifesto) é recusado.
"""
from pathlib import Path

from caex.conhecimento import leitura

PAGINA_INICIAL = "wiki/index.md"


class NaoEncontrada(Exception):
    pass


def ler_pagina(base, caminho):
    """Texto de uma página da wiki. `caminho` relativo à base, como "wiki/processos/x.md"."""
    base = Path(base).resolve()
    caminho = str(caminho or PAGINA_INICIAL).strip().lstrip("/")
    alvo = (base / caminho).resolve()
    pasta = (base / "wiki").resolve()
    if alvo.suffix != ".md" or pasta not in alvo.parents or not alvo.is_file():
        raise NaoEncontrada(caminho)
    return {"caminho": alvo.relative_to(base).as_posix(), "texto": alvo.read_text(encoding="utf-8")}


def fontes(base):
    """Fontes que a wiki pode citar: id → título, tipo, autoridade, data e arquivo (para /fontes/...)."""
    manifesto = leitura.ler_manifesto(base)
    return {f["id"]: {"titulo": f.get("titulo"), "tipo": f.get("tipo"), "autoridade": f.get("autoridade"),
                      "data": f.get("data"), "arquivo": f["arquivo"]}
            for f in manifesto.get("fontes", []) if f.get("uso") == "wiki"}
