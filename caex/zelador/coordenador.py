"""Coordenador do zelador: observa o que mudou, decide quais agentes rodar (dentro do orçamento) e roda o ciclo.
"""
import json
from datetime import datetime
from datetime import timezone

from caex.comum import caminhos
from caex.zelador.agentes import acompanhamento, auditor_validade, cacador_lacunas, detector_contradicao, hashes_por_pagina, moderador, paginas_mudadas, tokens_do_detector
from caex.zelador.configuracao import MAX_TAREFAS_CICLO
from caex.zelador.leitura import hash_wiki, ler_fontes, ler_paginas


def decidir_evento(estado, agora, intervalo_min):
    """Um evento chegou. Roda um ciclo agora ou só anota (para não acordar em rajada)?

    Devolve (rodar, eventos_acumulados). Altera o estado.
    """
    estado["eventos_pendentes"] = estado.get("eventos_pendentes", 0) + 1
    ultimo = estado.get("ultimo_ciclo_evento")
    if ultimo and (agora - datetime.fromisoformat(ultimo)).total_seconds() < intervalo_min * 60:
        return False, estado["eventos_pendentes"]
    acumulados = estado["eventos_pendentes"]
    estado["eventos_pendentes"] = 0
    estado["ultimo_ciclo_evento"] = agora.isoformat()
    return True, acumulados


FERRAMENTAS = {
    "auditor_validade": {"descricao": "Acha prazos e eventos que já passaram e rascunhos parados. Regras em código; o modelo barato só confirma os candidatos.",
                         "intervalo_horas": 20, "modelo": None, "confirmacao_tokens": (2500, 300)},
    "cacador_lacunas": {"descricao": "Agrupa perguntas que o chat não soube responder e sugere quem procurar. Modelo barato.",
                        "intervalo_horas": 20, "modelo": "barato", "estimativa_tokens": (6000, 1500)},
    "detector_contradicao": {"descricao": "Compara as páginas que mudaram com as páginas de tema parecido (na primeira vez, a wiki inteira). Modelo forte; só vale quando a wiki mudou.",
                             "intervalo_horas": 24 * 7, "modelo": "forte", "estimativa_tokens": (16000, 2000)},
    "moderador": {"descricao": "Triagem das fontes novas da caixa de entrada (injeção e nomes). Modelo barato.",
                  "intervalo_horas": 0, "modelo": "barato", "estimativa_tokens": (3000, 300)},
    "acompanhamento": {"descricao": "Revisa as tarefas abertas: marca as que parecem resolvidas e lembra as paradas. Custo zero.",
                       "intervalo_horas": 20, "modelo": None},
}


def _horas_desde(iso, agora):
    if not iso:
        return None
    return (agora - datetime.fromisoformat(iso)).total_seconds() / 3600


def observar(estado, paginas, perguntas_novas, entrada, tarefas_abertas, agora, gatilho=None):
    """O que o coordenador vê antes de decidir. Sem texto bruto, só contagens."""
    ultima = estado.get("ultima_execucao", {})
    return {
        "agora": agora.isoformat(timespec="minutes"),
        "gatilho": gatilho or {"tipo": "terminal"},
        "paginas": len(paginas),
        "wiki_mudou_desde_ultima_comparacao": estado.get("hash_wiki_contradicao") != hash_wiki(paginas),
        "paginas_mudadas_desde_ultima_comparacao": (lambda m: "todas (primeira comparação por página)" if m is None
                                                    else len(m))(paginas_mudadas(paginas, estado.get("hashes_paginas_contradicao"))),
        "tokens_previstos_detector": tokens_do_detector(paginas, paginas_mudadas(paginas, estado.get("hashes_paginas_contradicao"))),
        "perguntas_sem_resposta_novas": len(perguntas_novas),
        "fontes_novas_na_entrada": len(entrada),
        "tarefas_abertas": len(tarefas_abertas),
        "horas_desde_ultima_execucao": {f: _horas_desde(ultima.get(f), agora) for f in FERRAMENTAS},
    }


def elegivel(ferramenta, obs):
    """Pré-condições em código. Devolve (pode_rodar, motivo_do_corte)."""
    horas = obs["horas_desde_ultima_execucao"].get(ferramenta)
    intervalo = FERRAMENTAS[ferramenta]["intervalo_horas"]
    if ferramenta == "moderador" and obs["fontes_novas_na_entrada"] == 0:
        return False, "não há fonte nova na entrada"
    if ferramenta == "cacador_lacunas" and obs["perguntas_sem_resposta_novas"] == 0:
        return False, "não há pergunta sem resposta nova"
    if ferramenta == "acompanhamento" and obs.get("tarefas_abertas", 0) == 0:
        return False, "não há tarefa aberta"
    if ferramenta == "detector_contradicao" and not obs["wiki_mudou_desde_ultima_comparacao"]:
        return False, "a wiki não mudou desde a última comparação"
    if horas is not None and horas < intervalo and ferramenta != "detector_contradicao":
        return False, f"rodou há {horas:.1f} h (intervalo mínimo {intervalo} h)"
    return True, None


def plano_por_regras(obs):
    """Plano sem modelo: roda todo agente elegível (usado quando o coordenador falha)."""
    return [{"ferramenta": f, "motivo": "plano de reserva por regras"} for f in FERRAMENTAS if elegivel(f, obs)[0]]


def planejar(obs, llm, modelo, cfg, medidor):
    """O modelo propõe; o código corta o que não pode rodar e o que estoura o orçamento."""
    proposta, origem, erro = [], "modelo", None
    try:
        descricoes = "\n".join(f"- {n}: {d['descricao']}" for n, d in FERRAMENTAS.items())
        resposta = llm(caminhos.prompt("zelador-coordenador").replace("{{ferramentas}}", descricoes)
                       .replace("{{observacao}}", json.dumps(obs, ensure_ascii=False, indent=1))
                       .replace("{{orcamento}}", f"{cfg['orcamento_usd']:.2f}"), modelo, "coordenador")
        proposta = [a for a in resposta.get("acoes", []) if isinstance(a, dict)]
        resumo = str(resposta.get("resumo", ""))[:500]
    except Exception as falha:  # o coordenador nunca derruba o ciclo
        origem, erro, resumo = "regras", str(falha)[:200], "Plano de reserva: o coordenador falhou."
        proposta = plano_por_regras(obs)

    gasto = medidor.total_usd()
    executar, cortadas, vistas = [], [], set()
    for acao in proposta:
        nome = acao.get("ferramenta")
        if nome not in FERRAMENTAS or nome in vistas:
            cortadas.append({"ferramenta": nome, "corte": "ferramenta desconhecida ou repetida"})
            continue
        vistas.add(nome)
        pode, motivo = elegivel(nome, obs)
        if not pode:
            cortadas.append({"ferramenta": nome, "corte": motivo})
            continue
        info = FERRAMENTAS[nome]
        if info["modelo"]:
            modelo_f = cfg["modelo_barato"] if info["modelo"] == "barato" else cfg["modelo_forte"]
            entrada_t, saida_t = info["estimativa_tokens"]
            if nome == "detector_contradicao" and obs.get("tokens_previstos_detector"):
                entrada_t = obs["tokens_previstos_detector"] + 1500  # páginas + prompt e pendências
            custo = medidor.estimar(modelo_f, entrada_t, saida_t)
            if gasto + custo > cfg["orcamento_usd"]:
                cortadas.append({"ferramenta": nome, "corte": f"estouraria o orçamento (estimativa US$ {custo:.4f})"})
                continue
            gasto += custo
        executar.append({"ferramenta": nome, "motivo": str(acao.get("motivo", ""))[:300]})
    # O coordenador decide o que gasta modelo. O que é só regra (auditor, acompanhamento) roda sempre
    # que está elegível: pular uma checagem grátis não economiza nada e já deixou normas antigas sem aviso.
    for nome, info in FERRAMENTAS.items():
        if info["modelo"] is None and nome not in vistas and elegivel(nome, obs)[0]:
            executar.append({"ferramenta": nome, "motivo": "sem custo: regras rodam sempre que elegíveis"})
    return {"origem": origem, "erro": erro, "resumo": resumo, "proposta": proposta,
            "executar": executar, "cortadas": cortadas}


def rodar_ciclo(armazem, llm, cfg, medidor, perguntas, perguntas_novas, entrada, classificar, agora=None, base=caminhos.CONHECIMENTO,
                gatilho=None, estado=None):
    """Um ciclo completo: observar, planejar, executar, gravar tarefas e o relatório.

    perguntas: perguntas sem resposta da janela de análise (ex.: últimos 30 dias),
    para os temas acumularem. perguntas_novas: as que chegaram desde o último
    ciclo; só elas fazem o caçador acordar.
    gatilho: o que acordou o zelador ({"tipo": "cron" | "evento" | "terminal", ...}).
    estado: já lido (ex.: pela rota de evento); senão, é lido do armazém.
    """
    agora = agora or datetime.now(timezone.utc)
    estado = estado if estado is not None else armazem.ler_estado()
    paginas = ler_paginas(base)
    abertas = armazem.listar_tarefas(status="aberta")
    obs = observar(estado, paginas, perguntas_novas, entrada, abertas, agora, gatilho)
    plano = planejar(obs, llm, cfg["modelo_barato"], cfg, medidor)

    novas, execucoes = [], []
    for acao in plano["executar"]:
        nome = acao["ferramenta"]
        try:
            if nome == "auditor_validade":
                # A confirmação pelo modelo só entra se couber no orçamento.
                cabe = medidor.total_usd() + medidor.estimar(cfg["modelo_barato"], *FERRAMENTAS[nome]["confirmacao_tokens"]) <= cfg["orcamento_usd"]
                tarefas, extra = auditor_validade(paginas, cfg.get("hoje") or agora.date(), cfg["dias_rascunho"], cfg["dias_revisao"],
                                                  llm if cabe else None, cfg["modelo_barato"], ler_fontes(base),
                                                  cfg["anos_norma"])
            elif nome == "cacador_lacunas":
                tarefas, extra = cacador_lacunas(perguntas, paginas, llm, cfg["modelo_barato"], cfg["min_perguntas_tema"])
            elif nome == "detector_contradicao":
                mudadas = paginas_mudadas(paginas, estado.get("hashes_paginas_contradicao"))
                tarefas, extra = detector_contradicao(paginas, llm, cfg["modelo_forte"], mudadas)
                estado["hash_wiki_contradicao"] = hash_wiki(paginas)
                estado["hashes_paginas_contradicao"] = hashes_por_pagina(paginas)
            elif nome == "acompanhamento":
                mudancas, extra = acompanhamento(abertas, paginas, agora.date(), cfg["dias_parada"])
                for tarefa_id, atualizada in mudancas:
                    armazem.atualizar_tarefa(tarefa_id, atualizada)
                tarefas = []
            else:
                tarefas, extra = moderador(entrada, classificar)
                estado.setdefault("entrada_processada", []).extend(a["hash"] for a in entrada)
            estado.setdefault("ultima_execucao", {})[nome] = agora.isoformat()
            novas.extend(tarefas)
            execucoes.append({"ferramenta": nome, "tarefas": len(tarefas), **extra})
        except Exception as falha:
            execucoes.append({"ferramenta": nome, "erro": str(falha)[:200]})

    # Só "consome" as perguntas novas se o caçador rodou; senão elas acordam o próximo ciclo.
    if not perguntas_novas or any(e["ferramenta"] == "cacador_lacunas" and "erro" not in e for e in execucoes):
        estado["perguntas_desde"] = agora.isoformat()

    ids_existentes = {t["id"] for t in armazem.listar_tarefas()}
    ineditas = [t for t in novas if t["id"] not in ids_existentes]
    gravadas = ineditas[:MAX_TAREFAS_CICLO]
    for t in gravadas:
        t["criada_em"] = agora.isoformat()
    armazem.adicionar_tarefas(gravadas)
    armazem.salvar_estado(estado)
    relatorio = {
        "iniciado_em": agora.isoformat(),
        "gatilho": obs["gatilho"],
        "observacao": obs,
        "plano": plano,
        "execucoes": execucoes,
        "tarefas_novas": len(gravadas),
        "tarefas_repetidas_ignoradas": len(novas) - len(ineditas),
        "tarefas_adiadas_pelo_limite": len(ineditas) - len(gravadas),
        "custo": medidor.resumo(),
    }
    armazem.registrar_ciclo(relatorio)
    return relatorio
