#!/usr/bin/env python3
"""Organiza um compilado bagunçado (zip, pasta ou arquivo) em fontes individuais.

  python3 tools/organizar.py "C:/caminho/compilado.zip"              # com o modelo barato
  (o caminho pode vir como C:\\..., C:/... ou /mnt/c/...: o script converte para o sistema em uso)
  python3 tools/organizar.py "C:/caminho/compilado.zip" --sem-modelo # sem dividir, custo zero
  opções: --saida entrada/organizado   --nome-modelo gemini-3.5-flash-lite

Resultado em entrada/organizado/ (ignorada pelo git, porque o texto ainda tem nomes):
  - um .md por fonte, com cabeçalho (título, tipo, data, autoridade sugerida, origem);
  - duplicatas/ com as versões repetidas;
  - relatorio.json e relatorio.md com contagens, avisos e custo.
Depois: python3 tools/triar.py  (injeção, nomes e dados pessoais). Fluxo completo: docs/ingestao.md
"""
import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from caex.comum.caminhos import CONHECIMENTO, ENTRADA  # noqa: E402

from caex.ingestao import extrair  # noqa: E402
from caex.ingestao import organizador  # noqa: E402
from caex import zelador  # noqa: E402
from caex.chat.oraculo import carregar_env  # noqa: E402
from caex.conhecimento import leitura  # noqa: E402


def relatorio_md(stats, segmentos, ignorados, custo, origem):
    linhas = [f"# Relatório do organizador · {datetime.now():%Y-%m-%d %H:%M}", "", f"Origem: `{origem}`", "",
              "| | |", "|---|---|"]
    for chave, rotulo in [("arquivos_lidos", "Arquivos com texto"), ("duplicatas_exatas", "Duplicatas exatas descartadas"),
                          ("segmentos", "Documentos encontrados"), ("duplicatas_parecidas", "Duplicatas parecidas"),
                          ("uteis", "Fontes úteis"), ("sem_data", "Fontes sem data"),
                          ("possivelmente_ja_existem", "Possivelmente já na wiki"),
                          ("inicios_invalidos_descartados", "Divisões do modelo descartadas (início inexistente)")]:
        linhas.append(f"| {rotulo} | {stats[chave]} |")
    linhas.append(f"| Ignorados (mídia, formato, vazio) | {len(ignorados)} |")
    uteis = stats["uteis"] or 1
    linhas += [f"| Custo | US$ {custo['total_usd']:.4f} (US$ {custo['total_usd'] / uteis:.5f} por fonte útil) |", "",
               "## Por tipo", ""]
    linhas += [f"- {t}: {n}" for t, n in sorted(stats["por_tipo"].items(), key=lambda x: -x[1])]
    linhas += ["", "## Fontes úteis", "", "| Arquivo | Tipo | Data | Autoridade sugerida | Aviso |", "|---|---|---|---|---|"]
    for s in segmentos:
        if s.get("duplicata_de"):
            continue
        aviso = s.get("aviso") or (f"já existe? {', '.join(s['possivelmente_ja_existe'])}" if s.get("possivelmente_ja_existe") else "")
        linhas.append(f"| {s['arquivo']} | {s['tipo']} | {s.get('data') or '—'} | {s['autoridade_sugerida'] or 'decidir'} | {aviso} |")
    if ignorados:
        linhas += ["", "## Ignorados", ""] + [f"- `{i['origem']}`: {i['motivo']}" for i in ignorados[:200]]
    if stats["falhas_do_modelo"]:
        linhas += ["", "## Falhas do modelo", ""] + [f"- `{f['origem']}`: {f['erro']}" for f in stats["falhas_do_modelo"]]
    return "\n".join(linhas) + "\n"


def main():
    carregar_env()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("compilado", help="zip, pasta ou arquivo com os documentos")
    parser.add_argument("--saida", type=Path, default=ENTRADA / "organizado")
    parser.add_argument("--sem-modelo", action="store_true", help="não divide documentos com o modelo (custo zero)")
    parser.add_argument("--nome-modelo", help="modelo do Gemini (padrão: o modelo barato do zelador)")
    args = parser.parse_args()
    origem = Path(extrair.normalizar_caminho(args.compilado))
    if not origem.exists():
        print(f"Não achei {origem}.")
        print("Confira o nome do arquivo. Aceito C:\\Users\\..., C:/Users/... ou /mnt/c/Users/...")
        return 1
    saida, sem_modelo = args.saida, args.sem_modelo
    cfg = zelador.config()
    modelo = args.nome_modelo or cfg["modelo_barato"]
    medidor = zelador.Medidor(cfg["precos"])
    llm = None
    if not sem_modelo:
        chave = os.environ.get("GEMINI_API_KEY_INGEST") or os.environ.get("GEMINI_API_KEY", "")
        if not chave:
            print("Falta GEMINI_API_KEY. Use --sem-modelo para só extrair e deduplicar.")
            return 1
        llm = zelador.criar_llm(chave, medidor)

    print(f"Lendo {origem} ...")
    documentos, ignorados = extrair.extrair_caminho(origem)
    print(f"  {len(documentos)} arquivo(s) com texto, {len(ignorados)} ignorado(s)")
    manifesto = leitura.ler_manifesto(CONHECIMENTO)
    segmentos, stats = organizador.organizar(documentos, llm, modelo, manifesto=manifesto)
    apagados = organizador.limpar_saida(saida)
    if apagados:
        print(f"  {apagados} arquivo(s) da rodada anterior apagados de {saida}")
    organizador.gravar(segmentos, saida)
    custo = medidor.resumo()
    (saida / "relatorio.json").write_text(json.dumps({"origem": str(origem), "estatisticas": stats, "custo": custo,
                                                      "ignorados": ignorados,
                                                      "fontes": [{k: v for k, v in s.items() if k != "texto"} for s in segmentos]},
                                                     ensure_ascii=False, indent=2), encoding="utf-8")
    (saida / "relatorio.md").write_text(relatorio_md(stats, segmentos, ignorados, custo, origem), encoding="utf-8")
    print(f"  {stats['segmentos']} documento(s) encontrados, {stats['uteis']} útil(eis), "
          f"{stats['duplicatas_exatas'] + stats['duplicatas_parecidas']} duplicata(s), {stats['sem_data']} sem data")
    print(f"  por tipo: {stats['por_tipo']}")
    print(f"  custo: US$ {custo['total_usd']:.4f}")
    print(f"Resultado em {saida} (veja relatorio.md)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
