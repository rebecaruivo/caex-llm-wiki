#!/usr/bin/env python3
"""Avalia o detector de contradição com contradições plantadas numa cópia da wiki.

  python3 tools/avaliar_contradicao.py                         # incremental, raciocínio padrão do modelo
  python3 tools/avaliar_contradicao.py --nivel low             # mesmo teste com raciocínio baixo
  python3 tools/avaliar_contradicao.py --modo completo         # a wiki inteira (como era antes)
  python3 tools/avaliar_contradicao.py --modo completo --juntos  # todos os casos numa chamada só
  opções: --casos C1-horario-sala,N2-substituicao-registrada   --nome-modelo gemini-3.5-flash

Sem --juntos, cada caso é uma chamada (5 no total). Com --juntos, todos os casos são plantados
na mesma cópia e o detector roda uma vez (1 chamada no modo completo; 1 ou 2 no incremental).
A cota gratuita conta chamadas, não tokens: --juntos é o jeito de avaliar gastando pouca cota.
Resultado: acertos nas contradições, falsos alarmes nos neutros, tokens (com raciocínio) e US$,
em evals/contradicao/resultados/.
"""
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from caex.comum.caminhos import CONHECIMENTO, EVALS, RAIZ  # noqa: E402

from caex import zelador  # noqa: E402
from caex.chat.oraculo import carregar_env  # noqa: E402

CASOS = EVALS / "contradicao" / "casos.json"


def plantar(raiz_copia, caso):
    """Acrescenta a linha do caso no fim da seção de fatos da página."""
    arquivo = raiz_copia / caso["pagina"]
    texto = arquivo.read_text(encoding="utf-8")
    marca = "## O que ainda não sabemos"
    assert marca in texto, f"{caso['pagina']} sem a seção de fatos"
    arquivo.write_text(texto.replace(marca, caso["linha"] + "\n\n" + marca, 1), encoding="utf-8")


def avaliar_caso(caso, llm, modelo, modo):
    """Roda o detector numa cópia da wiki com o caso plantado. Devolve o resultado do caso."""
    with tempfile.TemporaryDirectory() as tmp:
        copia = Path(tmp)
        shutil.copytree(CONHECIMENTO / "wiki", copia / "wiki")
        plantar(copia, caso)
        paginas = zelador.ler_paginas(copia)
        mudadas = [caso["pagina"]] if modo == "incremental" else None
        tarefas, extra = zelador.detector_contradicao(paginas, llm, modelo, mudadas)
    pares = [{e["pagina"] for e in t["evidencias"]} for t in tarefas]
    envolvem_plantada = [p for p in pares if caso["pagina"] in p]
    if caso["tipo"] == "contradicao":
        acertou = any(p == {caso["pagina"], caso["alvo"]} for p in pares)
        return {"id": caso["id"], "tipo": "contradicao", "acertou": acertou,
                "tarefas": len(tarefas), "outras_tarefas": len(tarefas) - int(acertou), **extra}
    return {"id": caso["id"], "tipo": "neutro", "falso_alarme": bool(envolvem_plantada),
            "tarefas": len(tarefas), **extra}


def _norm(texto):
    return zelador.normalizar_texto(texto)


def _usa_linha(tarefa, linha):
    """A tarefa cita a linha plantada? (algum trecho da evidência está dentro da linha)."""
    alvo = _norm(linha)
    return any(len(_norm(e["trecho"])) >= 15 and _norm(e["trecho"]) in alvo for e in tarefa["evidencias"])


def avaliar_juntos(casos, llm, modelo, modo):
    """Planta todos os casos numa cópia só e roda o detector uma vez (ou um lote por grupo de páginas).

    Gasta 1 a 2 chamadas em vez de uma por caso. A pontuação usa o trecho citado: um caso de
    contradição é acerto se uma tarefa liga a página plantada ao alvo citando a linha plantada; um
    caso neutro é falso alarme se alguma tarefa cita a linha neutra.
    """
    with tempfile.TemporaryDirectory() as tmp:
        copia = Path(tmp)
        shutil.copytree(CONHECIMENTO / "wiki", copia / "wiki")
        for caso in casos:
            plantar(copia, caso)
        paginas = zelador.ler_paginas(copia)
        mudadas = sorted({c["pagina"] for c in casos}) if modo == "incremental" else None
        tarefas, extra = zelador.detector_contradicao(paginas, llm, modelo, mudadas)
    resultados, usadas = [], set()
    for caso in casos:
        if caso["tipo"] == "contradicao":
            certas = [i for i, t in enumerate(tarefas) if _usa_linha(t, caso["linha"])
                      and {e["pagina"] for e in t["evidencias"]} == {caso["pagina"], caso["alvo"]}]
            usadas.update(certas)
            resultados.append({"id": caso["id"], "tipo": "contradicao", "acertou": bool(certas),
                               "tarefas": len(certas), "outras_tarefas": 0})
        else:
            alarmes = [i for i, t in enumerate(tarefas) if _usa_linha(t, caso["linha"])]
            usadas.update(alarmes)
            resultados.append({"id": caso["id"], "tipo": "neutro", "falso_alarme": bool(alarmes),
                               "tarefas": len(alarmes)})
    extras = len(tarefas) - len(usadas)  # tarefas que não citam nenhuma linha plantada
    return resultados, {**extra, "tarefas_sem_linha_plantada": extras}


def resumir(resultados, medidor):
    contra = [r for r in resultados if r["tipo"] == "contradicao"]
    neutros = [r for r in resultados if r["tipo"] == "neutro"]
    custo = medidor.resumo()
    agente = custo["por_agente"].get("detector_contradicao", {})
    return {
        "acertos": f"{sum(r['acertou'] for r in contra)}/{len(contra)}",
        "falsos_alarmes": f"{sum(r['falso_alarme'] for r in neutros)}/{len(neutros)}",
        "tarefas_extras": sum(r.get("outras_tarefas", 0) for r in contra) + sum(r["tarefas"] for r in neutros
                                                                                if not r["falso_alarme"]),
        "chamadas": agente.get("chamadas", 0),
        "tokens_entrada": agente.get("tokens_entrada", 0),
        "tokens_saida": agente.get("tokens_saida", 0),
        "tokens_raciocinio": agente.get("tokens_raciocinio", 0),
        "usd": custo["total_usd"],
    }


def main():
    carregar_env()
    args = sys.argv[1:]
    if "-h" in args or "--help" in args:
        print(__doc__)
        return 0
    cfg = zelador.config()
    modo = args[args.index("--modo") + 1] if "--modo" in args else "incremental"
    nivel = args[args.index("--nivel") + 1] if "--nivel" in args else "padrao"
    modelo = args[args.index("--nome-modelo") + 1] if "--nome-modelo" in args else cfg["modelo_forte"]
    casos = json.loads(CASOS.read_text(encoding="utf-8"))["casos"]
    if "--casos" in args:
        escolhidos = set(args[args.index("--casos") + 1].split(","))
        casos = [c for c in casos if c["id"] in escolhidos]
    chave = os.environ.get("GEMINI_API_KEY_INGEST") or os.environ.get("GEMINI_API_KEY", "")
    if not chave:
        print("Falta GEMINI_API_KEY_INGEST (ou GEMINI_API_KEY) no .env.")
        return 1
    medidor = zelador.Medidor(cfg["precos"])
    niveis = dict(zelador.RACIOCINIO_PADRAO)
    if nivel in zelador.NIVEIS_RACIOCINIO:
        niveis["detector_contradicao"] = nivel
    llm = zelador.criar_llm(chave, medidor, niveis)

    juntos = "--juntos" in args
    print(f"Detector: {modelo}, modo {modo}, raciocínio {nivel}, {len(casos)} caso(s)"
          + (", todos numa chamada (--juntos)" if juntos else ""))
    resultados = []
    if juntos:
        try:
            resultados, extra_j = avaliar_juntos(casos, llm, modelo, modo)
        except zelador.ErroModelo as erro:
            print(f"  falhou ({erro})")
            return 1
        for r in resultados:
            situacao = (("pegou" if r["acertou"] else "NÃO pegou") if r["tipo"] == "contradicao"
                        else ("FALSO ALARME" if r["falso_alarme"] else "ok, sem alarme"))
            print(f"  {r['id']}: {situacao}")
        print(f"  chamadas: {extra_j.get('chamadas')}, tarefas que não citam linha plantada: "
              f"{extra_j['tarefas_sem_linha_plantada']} (contradições reais da wiki ou alarmes: leia)")
        casos = []
    for caso in casos:
        try:
            r = avaliar_caso(caso, llm, modelo, modo)
        except zelador.ErroModelo as erro:
            print(f"  {caso['id']}: falhou ({erro})")
            if "cota diária" in str(erro):
                print("  Cota diária acabou: rode o resto amanhã com --casos.")
                break
            continue
        resultados.append(r)
        situacao = (("pegou" if r["acertou"] else "NÃO pegou") if r["tipo"] == "contradicao"
                    else ("FALSO ALARME" if r["falso_alarme"] else "ok, sem alarme"))
        print(f"  {caso['id']}: {situacao}  ({r['tarefas']} tarefa(s), US$ {medidor.total_usd():.4f})")
    resumo = resumir(resultados, medidor)
    print(json.dumps(resumo, ensure_ascii=False, indent=1))
    saida = EVALS / "contradicao" / "resultados" / f"{datetime.now():%Y-%m-%d-%H%M}-{modo}-{nivel}{'-juntos' if juntos else ''}.json"
    saida.parent.mkdir(parents=True, exist_ok=True)
    saida.write_text(json.dumps({"modelo": modelo, "modo": modo, "nivel": nivel, "resumo": resumo,
                                 "casos": resultados}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Gravado em {saida.relative_to(RAIZ)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
