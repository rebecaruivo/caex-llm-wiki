"""Mede a busca da wiki com evals/busca/perguntas.json.

    python3 tools/avaliar_busca.py                       # palavras + e5-small (local, sem cota)
    python3 tools/avaliar_busca.py --modelos e5-small,st:intfloat/multilingual-e5-base,st:google/embeddinggemma-300m
    python3 tools/avaliar_busca.py --modelos nenhum      # só palavras

Cada modelo gera os próprios vetores das seções e das perguntas, em memória (não mexe em
indice/vetores.json). Os vetores ficam em evals/busca/.cache-vetores.json: rodar de novo é instantâneo.
Modelos "st:" precisam de sentence-transformers (use o ambiente do mini-lcm).

Métricas por modo:
- acerto@k: a pergunta tem alguma página esperada entre as k primeiras (o chat recebe 5);
- cobertura@5: fração das páginas esperadas nas 5 primeiras (importa nas de agregação);
- tokens: tamanho estimado do contexto mandado ao modelo (índice + páginas).
"""
import argparse
import json
import os
import sys
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from caex.comum.caminhos import CONHECIMENTO, EVALS, RAIZ  # noqa: E402

from caex.chat import busca_hibrida as bh  # noqa: E402
from caex.chat import vetores  # noqa: E402
from caex.chat.oraculo import carregar_env, montar_wiki  # noqa: E402

PERGUNTAS = EVALS / "busca/perguntas.json"
CACHE = EVALS / "busca/.cache-vetores.json"
RESULTADOS = EVALS / "busca/resultados"
KS = (1, 3, 5)


def tokens(texto):
    return len(texto) // 4


def vetores_com_cache(modelo, itens, tarefa, cache, chave):
    """itens: {id: texto}. Gera só o que não está no cache. Devolve {id: vetor}."""
    prefixo = f"{modelo}|{tarefa}|"
    faltando = {i: t for i, t in itens.items() if prefixo + i not in cache}
    if faltando:
        inicio = time.time()
        gerados = vetores.gerar(list(faltando.values()), tarefa, modelo=modelo, chave=chave)
        for i, v in zip(faltando, gerados):
            cache[prefixo + i] = [round(x, 5) for x in v]
        print(f"  {modelo}: {len(faltando)} vetores de {tarefa} em {time.time() - inicio:.1f}s")
    return {i: cache[prefixo + i] for i in itens}


def avaliar(perguntas, buscar):
    linhas = []
    for p in perguntas:
        achadas = buscar(p)
        esperadas = set(p["paginas"])
        linha = {"id": p["id"], "tipo": p["tipo"], "achadas": achadas}
        for k in KS:
            linha[f"acerto@{k}"] = bool(esperadas & set(achadas[:k]))
        linha["cobertura@5"] = len(esperadas & set(achadas[:5])) / len(esperadas)
        linha["tokens"] = tokens(bh.montar_contexto(achadas, CONHECIMENTO))
        linhas.append(linha)
    return linhas


def resumo(linhas):
    n = len(linhas)
    r = {f"acerto@{k}": sum(l[f"acerto@{k}"] for l in linhas) / n for k in KS}
    r["cobertura@5"] = sum(l["cobertura@5"] for l in linhas) / n
    r["tokens"] = sum(l["tokens"] for l in linhas) // n
    return r


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--modelos", default=vetores.MODELO_PADRAO,
                        help="lista separada por vírgula, ou 'nenhum' (padrão: e5-small)")
    args = parser.parse_args()
    carregar_env()
    chave = os.environ.get("GEMINI_API_KEY_INGEST") or os.environ.get("GEMINI_API_KEY")
    perguntas = json.loads(PERGUNTAS.read_text(encoding="utf-8"))["perguntas"]
    secoes = bh.carregar_secoes(CONHECIMENTO)
    modos = {
        "palavras (BM25)": lambda p: bh.buscar(p["pergunta"], CONHECIMENTO, modo="palavras", secoes=secoes)["paginas"],
    }
    cache = json.loads(CACHE.read_text(encoding="utf-8")) if CACHE.exists() else {}
    modelos = [] if args.modelos == "nenhum" else [m.strip() for m in args.modelos.split(",") if m.strip()]
    for modelo in modelos:
        try:
            vs = vetores_com_cache(modelo, {s.id: s.para_indexar for s in secoes}, "documento", cache, chave)
            vp = vetores_com_cache(modelo, {p["id"]: p["pergunta"] for p in perguntas}, "pergunta", cache, chave)
        except vetores.ErroEmbedding as erro:
            print(f"  {modelo}: pulei ({erro})")
            continue
        finally:
            CACHE.write_text(json.dumps(cache), encoding="utf-8")

        def com(modo, vs=vs, vp=vp):
            return lambda p: bh.buscar(p["pergunta"], CONHECIMENTO, modo=modo, secoes=secoes, vetores=vs,
                                       vetor_pergunta=vp[p["id"]])["paginas"]
        modos[f"vetores {modelo}"] = com("vetores")
        modos[f"híbrida {modelo}"] = com("hibrida")

    wiki_inteira = tokens(montar_wiki())
    print(f"\n{len(perguntas)} perguntas, {len(secoes)} seções. Wiki inteira: ~{wiki_inteira} tokens por pergunta.\n")
    print("| modo | acerto@1 | acerto@3 | acerto@5 | cobertura@5 | tokens |")
    print("|---|---|---|---|---|---|")
    saida = {"data": date.today().isoformat(), "wiki_inteira_tokens": wiki_inteira, "modos": {}}
    tipos = sorted({p["tipo"] for p in perguntas})
    for nome, fn in modos.items():
        linhas = avaliar(perguntas, fn)
        r = resumo(linhas)
        r["por_tipo"] = {t: resumo([l for l in linhas if l["tipo"] == t]) for t in tipos}
        saida["modos"][nome] = {"resumo": r, "perguntas": linhas}
        print(f"| {nome} | {r['acerto@1']:.0%} | {r['acerto@3']:.0%} | {r['acerto@5']:.0%} "
              f"| {r['cobertura@5']:.0%} | ~{r['tokens']} |")
    print("\nacerto@5 por tipo de pergunta:")
    print("| tipo | n | " + " | ".join(saida["modos"]) + " |")
    print("|---|---|" + "---|" * len(saida["modos"]))
    for t in tipos:
        n = sum(p["tipo"] == t for p in perguntas)
        valores = [saida["modos"][m]["resumo"]["por_tipo"][t]["acerto@5"] for m in saida["modos"]]
        print(f"| {t} | {n} | " + " | ".join(f"{v:.0%}" for v in valores) + " |")
    ultimo = list(saida["modos"])[-1]
    falhas = [l for l in saida["modos"][ultimo]["perguntas"] if not l["acerto@5"]]
    if falhas:
        print(f"\nErros de {ultimo}:")
        for l in falhas:
            p = next(x for x in perguntas if x["id"] == l["id"])
            print(f"- {l['id']} [{l['tipo']}] {p['pergunta']} → {', '.join(l['achadas'][:3]) or 'nada'}")
    RESULTADOS.mkdir(parents=True, exist_ok=True)
    destino = RESULTADOS / f"{date.today().isoformat()}.json"
    destino.write_text(json.dumps(saida, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\nDetalhes em {destino.relative_to(RAIZ)}")


if __name__ == "__main__":
    main()
