"""Configuração do zelador: orçamento, modelos, preços e intervalos (variáveis ZELADOR_*).
"""
import json
import os
from datetime import date



# US$ por 1 milhão de tokens (entrada, saída). Consultado em 26/11/2026 na tabela
# pública da API Gemini. Confira antes de usar e sobrescreva com ZELADOR_PRECOS.
PRECOS_PADRAO = {
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3.5-flash": (1.50, 9.00),
}


MAX_TAREFAS_CICLO = 10


def config():
    """Lê a configuração do ambiente. Tudo tem padrão seguro."""
    precos = dict(PRECOS_PADRAO)
    if os.environ.get("ZELADOR_PRECOS"):
        for modelo, par in json.loads(os.environ["ZELADOR_PRECOS"]).items():
            precos[modelo] = tuple(par)
    barato = os.environ.get("ZELADOR_MODELO_BARATO") or os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash-lite"
    return {
        "modelo_barato": barato,
        "modelo_forte": os.environ.get("ZELADOR_MODELO_FORTE", "gemini-3.5-flash"),
        "orcamento_usd": float(os.environ.get("ZELADOR_ORCAMENTO_USD", "0.10")),
        "min_perguntas_tema": int(os.environ.get("ZELADOR_MIN_PERGUNTAS_TEMA", "2")),
        "dias_rascunho": int(os.environ.get("ZELADOR_DIAS_RASCUNHO", "30")),
        "dias_revisao": int(os.environ.get("ZELADOR_DIAS_REVISAO", "180")),
        "intervalo_evento_min": int(os.environ.get("ZELADOR_INTERVALO_EVENTO_MIN", "30")),
        "dias_parada": int(os.environ.get("ZELADOR_DIAS_PARADA", "14")),
        "anos_norma": int(os.environ.get("ZELADOR_ANOS_NORMA", "5")),
        "precos": precos,
        # A wiki fictícia fica em 2030: esta data vale só para comparar com as datas da wiki.
        # Intervalos entre ciclos e datas de tarefas usam sempre o relógio real.
        "hoje": date.fromisoformat(os.environ["ZELADOR_HOJE"]) if os.environ.get("ZELADOR_HOJE") else None,
    }
