#!/usr/bin/env python3
"""Revisa a wiki sem IA: estrutura, citações, quarentena, conversa e dados pessoais.

    python3 tools/lint_wiki.py              # wiki do repositório
    python3 tools/lint_wiki.py <pasta>      # outra pasta com wiki/ e fontes/
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from caex.comum import caminhos  # noqa: E402
from caex.conhecimento.lint import revisar  # noqa: E402


def main():
    base = Path(sys.argv[1]) if len(sys.argv) > 1 else caminhos.CONHECIMENTO
    resultado = revisar(base)
    for aviso in resultado["avisos"]:
        print(f"AVISO {aviso['pagina']}: {aviso['mensagem']}")
    for erro in resultado["erros"]:
        print(f"ERRO  {erro['pagina']}: {erro['mensagem']}")
    print(f"\n{resultado['paginas']} páginas, {resultado['testes']} testes, "
          f"{len(resultado['erros'])} erros, {len(resultado['avisos'])} avisos")
    return 1 if resultado["erros"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
