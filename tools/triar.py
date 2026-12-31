#!/usr/bin/env python3
"""Triagem em lote das fontes organizadas: injeção, nomes de pessoas e dados pessoais.

  python3 tools/triar.py                 # lê entrada/organizado, grava entrada/triado
  python3 tools/triar.py --so-aplicar    # não chama o modelo: só refaz as trocas (depois de editar as listas)
  python3 tools/triar.py --refazer       # esquece o que o modelo já achou e pergunta tudo de novo
  opções: --entrada entrada/organizado   --saida entrada/triado   --nome-modelo gemini-3.5-flash-lite

Listas privadas (um nome por linha, ficam fora do git):
  entrada/nomes.txt          nomes e apelidos que sempre saem, em todas as fontes
  entrada/nao-sao-nomes.txt  palavras que o modelo achou mas não são pessoa (ex.: nome de coletivo)

Retomável: se a cota da API acabar, rode de novo depois; ele continua de onde parou.
Nada vai para fontes/ sem você revisar entrada/triado/relatorio-triagem.md.
"""
import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from caex import zelador  # noqa: E402
from caex.chat.oraculo import carregar_env  # noqa: E402
from caex.comum.caminhos import ENTRADA  # noqa: E402
from caex.ingestao import erros, triagem  # noqa: E402

MODELO_LISTA = {
    "nomes.txt": "# Nomes e apelidos que saem de todas as fontes, um por linha.\n"
                 "# Fica só no seu computador: entrada/ não vai para o git nem para a Vercel.\n",
    "nao-sao-nomes.txt": "# Palavras que o modelo marcou como nome mas não são pessoa, uma por linha.\n"
                         "# Exemplo: nome de coletivo, de escola ou de prédio.\n",
}


def main():
    carregar_env()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--entrada", type=Path, default=ENTRADA / "organizado")
    parser.add_argument("--saida", type=Path, default=ENTRADA / "triado")
    parser.add_argument("--so-aplicar", action="store_true", help="não chama o modelo: só refaz as trocas")
    parser.add_argument("--refazer", action="store_true", help="esquece o que o modelo já achou")
    parser.add_argument("--nome-modelo", help="modelo do Gemini (padrão: o modelo barato do zelador)")
    args = parser.parse_args()
    entrada, saida, so_aplicar = args.entrada, args.saida, args.so_aplicar
    cfg = zelador.config()
    modelo = args.nome_modelo or cfg["modelo_barato"]
    if not entrada.exists():
        print(f"Não achei {entrada}. Rode antes: python3 tools/organizar.py <compilado>")
        return 1
    chave = os.environ.get("GEMINI_API_KEY_INGEST") or os.environ.get("GEMINI_API_KEY", "")
    if not chave and not so_aplicar:
        print("Falta GEMINI_API_KEY no .env. (Para só refazer as trocas, use --so-aplicar.)")
        return 1
    for nome, modelo_texto in MODELO_LISTA.items():
        caminho = ENTRADA / nome
        if not caminho.exists():
            caminho.write_text(modelo_texto, encoding="utf-8")
    manual = triagem.ler_lista(ENTRADA / "nomes.txt")
    excecoes = triagem.ler_lista(ENTRADA / "nao-sao-nomes.txt")

    medidor = zelador.Medidor(cfg["precos"])
    llm = zelador.criar_llm(chave, medidor) if chave else None

    def chamar_modelo(prompt):
        try:
            return json.dumps(llm(prompt, modelo, "triagem"))
        except zelador.ErroModelo as erro:
            raise erros.ErroApi(str(erro), modelo=modelo) from erro
        except ValueError as erro:
            raise erros.ErroResposta(str(erro)) from erro

    saida.mkdir(parents=True, exist_ok=True)
    arquivo_cache = saida / ".cache-deteccao.json"
    cache = {}
    if arquivo_cache.exists() and not args.refazer:
        cache = json.loads(arquivo_cache.read_text(encoding="utf-8"))
        prontas = sum(1 for c in cache.values() if c["status"] in ("ok", "quarentena"))
        print(f"Retomando: o modelo já leu {prontas} fonte(s); só as outras vão para ele.")

    def ao_avancar(i, total, status, motivo, n_nomes):
        extra = f", {n_nomes} nome(s)" if status == "ok" else f" ({motivo})"
        print(f"  [{i}/{total}] {status}{extra}  US$ {medidor.total_usd():.4f}", flush=True)

    print("Só refazendo as trocas (sem modelo) ..." if so_aplicar else f"Triando {entrada} com {modelo} ...")
    linhas, contagem, cache, tamanho_lista = triagem.triar_pasta(
        entrada, saida, chamar_modelo, cache, manual, excecoes, ao_avancar, so_aplicar)
    arquivo_cache.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")
    custo = medidor.resumo()
    quando = f"{datetime.now():%Y-%m-%d %H:%M}"
    (saida / "relatorio-triagem.json").write_text(json.dumps(
        {"quando": quando, "contagem": dict(contagem), "custo": custo, "nomes_na_lista": tamanho_lista,
         "fontes": linhas}, ensure_ascii=False, indent=1), encoding="utf-8")
    (saida / "relatorio-triagem.md").write_text(
        triagem.relatorio_md(linhas, contagem, custo, quando, tamanho_lista), encoding="utf-8")
    print(f"  prontas {contagem['ok']} · quarentena {contagem['quarentena']} · falharam {contagem['falhou']}"
          f" · pendentes {contagem['pendente']}")
    print(f"  {tamanho_lista} nome(s) na lista do lote · custo desta rodada: US$ {custo['total_usd']:.4f}")
    if contagem["pendente"]:
        print("  A cota diária da API acabou: rode o mesmo comando amanhã para terminar.")
    elif contagem["falhou"]:
        print("  Há falhas: rode o mesmo comando de novo para tentar só essas.")
    print(f"Resultado em {saida} (veja relatorio-triagem.md)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
