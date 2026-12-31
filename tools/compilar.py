#!/usr/bin/env python3
"""Compila as fontes triadas nas páginas da wiki, em lote.

  python3 tools/compilar.py plano                    # sem modelo: agrupa, sugere autoridade, estima custo
  python3 tools/compilar.py rodar                    # compila o que o plano inclui (modelo forte)
  python3 tools/compilar.py rodar --grupo 2030       # só um grupo (bom para o plano gratuito: um por dia)
  python3 tools/compilar.py rodar --limite 3         # só as 3 primeiras pendentes (para testar)
  opções: --nome-modelo gemini-3.5-flash

Antes de rodar, revise entrada/compilacao/plano.md. Para mudar algo, edite plano.json
(autoridade, tipo, data, incluir) e rode "plano" de novo: suas edições ficam.
Depois de rodar: confira com "git diff", rode "python3 tools/lint_wiki.py" e faça o commit.
Retomável: se a cota acabar, rode "rodar" de novo depois.
"""
import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from caex.comum.caminhos import CONHECIMENTO, ENTRADA  # noqa: E402

from caex.ingestao import compilacao  # noqa: E402
from caex.ingestao import erros
from caex import zelador  # noqa: E402
from caex.chat.oraculo import carregar_env  # noqa: E402

PASTA = ENTRADA / "compilacao"
CONTEXTO_CHARS = 30_000   # índice + páginas relacionadas, medido na wiki atual (cresce com ela)
PROMPT_CHARS = 9_000
SAIDA_TOKENS = 5_200      # resposta + raciocínio, por tentativa (aproximado)
TENTATIVAS_MEDIAS = 1.3


def plano_md(plano):
    linhas = [f"# Plano de compilação · {datetime.now():%Y-%m-%d %H:%M}", "",
              f"Estimativa: **US$ {plano.get('estimativa_usd', 0):.2f}** para as fontes incluídas e pendentes "
              "(aproximada: o raciocínio do modelo varia).", "", compilacao.resumo_plano(plano), "",
              "Revise a coluna Autoridade: `oficial` é só norma da universidade; ofício e carta do CA são `ca-operacional`.",
              "Para mudar, edite `plano.json` e rode `python3 tools/compilar.py plano` de novo.", "",
              "| Grupo | Data | Arquivo | Tipo | Autoridade | Partes | Situação |", "|---|---|---|---|---|---|---|"]
    for i in plano["fontes"]:
        situacao = i["status"] if i["incluir"] else f"fora ({i['motivo_fora']})"
        if i["erros"]:
            situacao += f": {i['erros'][0][:120]}"
        linhas.append(f"| {i['grupo']} | {i['data'] or '—'} | {i['arquivo']} | {i['tipo']} | {i['autoridade']} | "
                      f"{i['partes']} | {situacao} |")
    return "\n".join(linhas) + "\n"


def main():
    carregar_env()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("etapa", choices=("plano", "rodar"))
    parser.add_argument("--nome-modelo", help="modelo do Gemini (padrão: o modelo forte do zelador)")
    parser.add_argument("--grupo", help="só as fontes deste grupo do plano")
    parser.add_argument("--limite", type=int, help="no máximo esta quantidade de fontes")
    args = parser.parse_args()
    cfg = zelador.config()
    modelo = args.nome_modelo or cfg["modelo_forte"]
    medidor = zelador.Medidor(cfg["precos"])
    PASTA.mkdir(parents=True, exist_ok=True)
    arquivo_plano = PASTA / "plano.json"
    antigo = json.loads(arquivo_plano.read_text(encoding="utf-8")) if arquivo_plano.exists() else None

    def estimar(chars, n_partes):
        entrada = (chars + n_partes * (CONTEXTO_CHARS + PROMPT_CHARS)) / 4
        return medidor.estimar(modelo, entrada * TENTATIVAS_MEDIAS, n_partes * SAIDA_TOKENS * TENTATIVAS_MEDIAS)

    if args.etapa == "plano":
        plano = compilacao.montar_plano(ENTRADA / "triado", estimar, antigo)
        arquivo_plano.write_text(json.dumps(plano, ensure_ascii=False, indent=1), encoding="utf-8")
        (PASTA / "plano.md").write_text(plano_md(plano), encoding="utf-8")
        incl = [i for i in plano["fontes"] if i["incluir"]]
        print(f"{len(plano['fontes'])} fonte(s), {len(incl)} incluída(s), estimativa US$ {plano['estimativa_usd']:.2f}")
        print(compilacao.resumo_plano(plano))
        print(f"Revise {PASTA / 'plano.md'} e depois: python3 tools/compilar.py rodar")
        return 0

    if antigo is None:
        print("Rode antes: python3 tools/compilar.py plano")
        return 1
    chave = os.environ.get("GEMINI_API_KEY_INGEST") or os.environ.get("GEMINI_API_KEY", "")
    if not chave:
        print("Falta GEMINI_API_KEY no .env.")
        return 1
    llm = zelador.criar_llm(chave, medidor)

    def chamar_modelo(prompt):
        try:
            return json.dumps(llm(prompt, modelo, "compilador"))
        except zelador.ErroModelo as erro:
            raise erros.ErroApi(str(erro), modelo=modelo) from erro
        except ValueError as erro:
            raise erros.ErroApi(f"resposta do modelo não é JSON: {erro}", modelo=modelo) from erro

    def salvar():
        arquivo_plano.write_text(json.dumps(antigo, ensure_ascii=False, indent=1), encoding="utf-8")
        (PASTA / "plano.md").write_text(plano_md(antigo), encoding="utf-8")

    def ao_avancar(n, total, item):
        r = item.get("resultado", {})
        extra = (f"{r.get('operacoes', 0)} operação(ões), {r.get('paginas_novas', 0)} página(s) nova(s)"
                 if item["status"] == "compilado" else item["erros"][0][:160])
        print(f"  [{n}/{total}] {item['status']} {item['id'] or ''} · {extra}  US$ {medidor.total_usd():.4f}", flush=True)
        salvar()  # grava o progresso a cada fonte: se cair, nada se perde

    grupo, limite = args.grupo, args.limite
    print(f"Compilando com {modelo}" + (f", grupo {grupo}" if grupo else "") + (f", até {limite}" if limite else "") + " ...")
    feitos = compilacao.rodar(CONHECIMENTO, antigo, chamar_modelo, grupo, limite, ao_avancar)
    salvar()
    print(f"  compiladas {feitos['compilado']} · falharam {feitos['falhou']} · operações {feitos['operacoes']} · "
          f"páginas novas {feitos['paginas_novas']} · pendências {feitos['pendencias']}")
    print(f"  custo: US$ {medidor.total_usd():.4f}")
    if feitos.get("parou_na_cota"):
        print("  A cota diária acabou: rode o mesmo comando amanhã para continuar.")
    print("Confira: git diff --stat   e   python3 tools/lint_wiki.py   antes do commit.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
