"""Roda um ciclo do zelador (prévia, sem modelo e sem banco) e mostra as tarefas.

    python3 tools/zelador.py
    python3 tools/zelador.py --hoje 2030-05-01   # simula uma data (a wiki fictícia fica em 2030)

As tarefas vão para zelador/tarefas.json (fora do git). O zelador nunca altera a wiki.
"""
import argparse
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from caex.comum import caminhos  # noqa: E402
from caex.zelador import previa as zelador  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--hoje", type=date.fromisoformat, default=date.today(), help="data do ciclo (AAAA-MM-DD)")
    parser.add_argument("--dias", type=int, default=zelador.DIAS_RASCUNHO, help="dias até um rascunho contar como parado")
    args = parser.parse_args()
    tarefas = zelador.ciclo(zelador.ROOT, args.hoje, args.dias)
    arquivo = zelador.salvar(tarefas, caminhos.RAIZ, args.hoje)
    print(f"Ciclo de {args.hoje:%d/%m/%Y}: {len(tarefas)} tarefa(s), agentes: {', '.join(zelador.AGENTES)}\n")
    for t in tarefas:
        print(f"[{t['prioridade']}] {t['agente']} · {t['pagina']}\n    {t['titulo']}: {t['detalhe']}\n")
    print(f"Salvo em {arquivo.relative_to(caminhos.RAIZ)}")


if __name__ == "__main__":
    main()
