"""Zelador da wiki: vigia a wiki que já existe e propõe tarefas para a gestão. Nunca altera a wiki.

Partes:
- configuracao: orçamento, modelos, preços e intervalos;
- modelo: chamada ao Gemini com medição de custo;
- leitura: páginas, fontes e o formato de uma tarefa;
- agentes: o que cada agente procura;
- coordenador: decide quais agentes rodar e roda o ciclo;
- armazem: onde ficam tarefas e estado (arquivos ou Supabase).

Quem usa o zelador importa daqui: `from caex import zelador`.
"""
from caex.zelador.agentes import (
    MARCA_MEMBRO, acompanhamento, auditor_validade, cacador_lacunas, detector_contradicao, gestao_vencida,
    hashes_por_pagina, lotes_do_detector, moderador, normas_antigas, paginas_mudadas, tokens_do_detector,
)
from caex.zelador.armazem import (
    ArmazemLocal, ArmazemSupabase, ler_entrada, perguntas_sem_resposta_arquivo, perguntas_sem_resposta_db,
)
from caex.zelador.configuracao import MAX_TAREFAS_CICLO, PRECOS_PADRAO, config
from caex.zelador.coordenador import FERRAMENTAS, decidir_evento, planejar, rodar_ciclo
from caex.zelador.leitura import normalizar_texto, hash_wiki, ler_fontes, ler_paginas, limpar
from caex.zelador.modelo import (
    NIVEIS_RACIOCINIO, RACIOCINIO_PADRAO, ErroModelo, Medidor, criar_llm, ler_raciocinio,
)

__all__ = [
    "ArmazemLocal",
    "ArmazemSupabase",
    "ErroModelo",
    "FERRAMENTAS",
    "MARCA_MEMBRO",
    "MAX_TAREFAS_CICLO",
    "Medidor",
    "NIVEIS_RACIOCINIO",
    "PRECOS_PADRAO",
    "RACIOCINIO_PADRAO",
    "acompanhamento",
    "auditor_validade",
    "cacador_lacunas",
    "config",
    "criar_llm",
    "decidir_evento",
    "detector_contradicao",
    "gestao_vencida",
    "hash_wiki",
    "hashes_por_pagina",
    "ler_entrada",
    "ler_fontes",
    "ler_paginas",
    "ler_raciocinio",
    "limpar",
    "lotes_do_detector",
    "moderador",
    "normalizar_texto",
    "normas_antigas",
    "paginas_mudadas",
    "perguntas_sem_resposta_arquivo",
    "perguntas_sem_resposta_db",
    "planejar",
    "rodar_ciclo",
    "tokens_do_detector",
]
