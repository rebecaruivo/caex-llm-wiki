#!/usr/bin/env python3
"""Roda o zelador da wiki pelo terminal.

  python3 tools/zelador.py ciclo                # um ciclo completo (usa GEMINI_API_KEY_INGEST, se existir; senão GEMINI_API_KEY)
  python3 tools/zelador.py ciclo --sem-modelo   # só regras: auditor de validade, custo zero
  python3 tools/zelador.py ciclo --hoje 2030-05-15   # compara com esta data (a wiki fictícia fica em 2030)
  python3 tools/zelador.py tarefas              # tarefas abertas
  python3 tools/zelador.py feita <id>           # marca como feita (decisão humana)
  python3 tools/zelador.py descartar <id>       # descarta (decisão humana)
  python3 tools/zelador.py ciclos               # últimos relatórios de ciclo

Onde guarda: no Supabase, se SUPABASE_URL estiver configurado e não houver --local;
senão, na pasta zelador/. Perguntas sem resposta vêm do banco ou de zelador/perguntas.jsonl.
Fontes novas para o moderador ficam em entrada/.
"""
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from caex.comum.caminhos import ENTRADA, ESTADO_ZELADOR  # noqa: E402

from caex.banco import db  # noqa: E402
from caex import zelador  # noqa: E402
from caex.chat.oraculo import carregar_env  # noqa: E402

JANELA_DIAS = 30


def escolher_armazem(local):
    if not local and db.configurado():
        return zelador.ArmazemSupabase(db), True
    return zelador.ArmazemLocal(ESTADO_ZELADOR), False


def preparar_ciclo(armazem, usa_banco, agora):
    """Junta as entradas do ciclo: perguntas (janela e novas) e fontes da caixa de entrada."""
    estado = armazem.ler_estado()
    if usa_banco:
        janela = zelador.perguntas_sem_resposta_db(db, (agora - timedelta(days=JANELA_DIAS)).isoformat())
        novas = zelador.perguntas_sem_resposta_db(db, estado.get("perguntas_desde"))
    else:
        janela = zelador.perguntas_sem_resposta_arquivo(ESTADO_ZELADOR / "perguntas.jsonl")
        vistas = estado.get("perguntas_vistas_arquivo", 0)
        novas = janela[vistas:]
        estado["perguntas_vistas_arquivo"] = len(janela)
        armazem.salvar_estado(estado)
    entrada = zelador.ler_entrada(ENTRADA, set(estado.get("entrada_processada", [])))
    return janela, novas, entrada


def llm_sem_modelo(prompt, modelo, agente):
    raise zelador.ErroModelo("modo sem modelo")


def ciclo(args):
    import os

    cfg = zelador.config()
    if "--hoje" in args:
        cfg["hoje"] = date.fromisoformat(args[args.index("--hoje") + 1])
    medidor = zelador.Medidor(cfg["precos"])
    sem_modelo = "--sem-modelo" in args
    chave = os.environ.get("GEMINI_API_KEY_INGEST") or os.environ.get("GEMINI_API_KEY", "")
    if not sem_modelo and not chave:
        print("Falta GEMINI_API_KEY. Use --sem-modelo para rodar só as regras.")
        return 1
    llm = llm_sem_modelo if sem_modelo else zelador.criar_llm(chave, medidor)
    armazem, usa_banco = escolher_armazem("--local" in args)
    agora = datetime.now(timezone.utc)
    janela, novas, entrada = preparar_ciclo(armazem, usa_banco, agora)
    if sem_modelo:
        novas, entrada = [], []  # sem modelo, só o auditor faz sentido
        cfg["orcamento_usd"] = 0.0  # orçamento zero: o código corta tudo que usa modelo

    def classificar(titulo, texto):
        from caex.ingestao import privacidade
        return privacidade.classificar(titulo, texto, chamar_modelo=lambda p: json.dumps(llm(p, cfg["modelo_barato"], "moderador")))

    rel = zelador.rodar_ciclo(armazem, llm, cfg, medidor, janela, novas, entrada, classificar, agora)
    print(f"Coordenador ({rel['plano']['origem']}): {rel['plano']['resumo']}")
    for a in rel["plano"]["executar"]:
        print(f"  rodou  {a['ferramenta']}: {a['motivo']}")
    for c in rel["plano"]["cortadas"]:
        print(f"  cortou {c['ferramenta']}: {c['corte']}")
    for e in rel["execucoes"]:
        print(f"  resultado {e}")
    print(f"Tarefas novas: {rel['tarefas_novas']} (repetidas ignoradas: {rel['tarefas_repetidas_ignoradas']}, "
          f"adiadas pelo limite: {rel['tarefas_adiadas_pelo_limite']})")
    custo = rel["custo"]
    print(f"Custo do ciclo: US$ {custo['total_usd']:.4f} {json.dumps(custo['por_agente'], ensure_ascii=False)}")
    return 0


def main():
    carregar_env()
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        return 1
    comando, resto = args[0], args[1:]
    if comando == "ciclo":
        return ciclo(resto)
    armazem, _ = escolher_armazem("--local" in resto)
    if comando == "tarefas":
        for t in armazem.listar_tarefas(status="aberta"):
            print(f"[{t['id']}] ({t['prioridade']}) {t['agente']}: {t['titulo']}")
            print(f"    {t['detalhe']}")
            print(f"    Ação: {t['acao_sugerida']}")
            if t.get("quem_procurar"):
                print(f"    Quem procurar: {t['quem_procurar']}")
        return 0
    if comando in ("feita", "descartar") and resto:
        t = armazem.mudar_status(resto[0], "feita" if comando == "feita" else "descartada")
        print("ok" if t else "tarefa não encontrada")
        return 0 if t else 1
    if comando == "ciclos":
        for r in armazem.listar_ciclos(5):
            print(json.dumps({k: r[k] for k in ("iniciado_em", "tarefas_novas", "custo")}, ensure_ascii=False))
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
