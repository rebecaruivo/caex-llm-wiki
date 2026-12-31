"""Agentes do zelador. Cada um olha a wiki de um jeito e devolve tarefas; nenhum altera a wiki.

- auditor_validade: prazos vencidos, rascunhos parados, normas antigas e mandatos vencidos;
- detector_contradicao: afirmações incompatíveis entre páginas que mudaram e as vizinhas;
- cacador_lacunas: perguntas sem resposta agrupadas por tema;
- moderador: triagem de arquivos soltos em entrada/;
- acompanhamento: tarefas abertas que parecem resolvidas ou paradas.
"""
import hashlib
import json
from datetime import date

from caex.comum import caminhos
from caex.zelador.leitura import DATA, limpar, MARCA_FUTURO, ler_data, normalizar_texto, ler_frontmatter, nova_tarefa


def confirmar_prazos(candidatos, hoje, llm, modelo):
    """Segundo passo da cascata: o modelo barato separa o que ainda pede desfecho
    do que é só histórico. Devolve os índices confirmados."""
    lista = "\n".join(f"{i}. [{c['pagina']}] {c['trecho']}" for i, c in enumerate(candidatos))
    # O contexto de cada página vai junto: o desfecho pode estar em outra linha da mesma página.
    contexto = "\n\n".join(f"### {caminho}\n" + "\n".join(fatos[:40])
                            for caminho, fatos in {c["pagina"]: c["fatos_pagina"] for c in candidatos}.items())
    resposta = llm(caminhos.prompt("zelador-validade").replace("{{hoje}}", hoje.strftime("%d/%m/%Y"))
                   .replace("{{contexto}}", contexto).replace("{{linhas}}", lista), modelo, "auditor_validade")
    return {i for i in resposta.get("pendentes", []) if isinstance(i, int) and 0 <= i < len(candidatos)}


def normas_antigas(paginas, fontes, hoje, anos=5):
    """Páginas apoiadas em norma oficial com mais de `anos` anos e nenhuma oficial mais nova. Custo zero.

    Uma regra antiga pode ter sido revogada, e o chat responderia com ela.
    """
    tarefas = []
    limite = date(hoje.year - anos, hoje.month, min(hoje.day, 28))
    for p in paginas:
        oficiais = [(fontes[f]["data"], f) for f in p.get("fontes", [])
                    if fontes.get(f, {}).get("autoridade") == "oficial" and ler_data(fontes[f].get("data"))]
        if not oficiais:
            continue
        mais_nova, fonte_id = max(oficiais)
        if ler_data(mais_nova) >= limite:
            continue
        tarefas.append(nova_tarefa(
            "norma_antiga", "auditor_validade",
            f"\"{p['titulo']}\" se apoia em norma de {mais_nova[:4]}",
            f"A norma oficial mais recente citada é de {mais_nova} ({fonte_id}). Pode ter sido revogada ou alterada.",
            "Conferir no site da universidade se a norma ainda vale. Se mudou, ingerir a norma nova;"
            " se vale, registrar a conferência no log.",
            [{"pagina": p["caminho"], "trecho": f"fonte oficial mais recente: {fonte_id} ({mais_nova})"}],
            prioridade="media", chave=f"{p['caminho']}|{mais_nova}",
        ))
    return tarefas


def gestao_vencida(paginas, hoje):
    """`wiki/gestao.md` com `mandato_ate` no passado vira tarefa: a página não pode listar ex-ocupantes."""
    for p in paginas:
        if p["caminho"] != "wiki/gestao.md":
            continue
        fim = ler_data(ler_frontmatter(p["texto"]).get("mandato_ate"))
        if fim and fim < hoje:
            return [nova_tarefa(
                "gestao_vencida", "auditor_validade", "O mandato registrado na página da gestão terminou",
                f"wiki/gestao.md diz que o mandato vai até {fim:%d/%m/%Y}. A página só pode listar quem ocupa o cargo hoje.",
                "Substituir a lista pela gestão e pelos representantes atuais (com a ata de posse) e atualizar mandato_ate.",
                [{"pagina": p["caminho"], "trecho": f"mandato_ate: {fim.isoformat()}"}],
                prioridade="alta", chave=f"gestao|{fim.isoformat()}",
            )]
    return []


def auditor_validade(paginas, hoje, dias_rascunho=30, dias_revisao=180, llm=None, modelo=None, fontes=None,
                     anos_norma=5):
    """Regras em código acham candidatos (custo zero); com llm, o modelo barato confirma.

    Devolve (tarefas, estatísticas). Sem llm, todo candidato vira tarefa marcada como
    "não confirmada pelo modelo". Com `fontes` (o manifesto), aponta também normas antigas.
    """
    tarefas, candidatos = (normas_antigas(paginas, fontes, hoje, anos_norma) if fontes else []), []
    tarefas += gestao_vencida(paginas, hoje)
    n_normas = len(tarefas)
    for p in paginas:
        ano_base = (ler_data(p["atualizado_em"]) or hoje).year
        vencidos = []
        for linha in p["fatos"]:
            if not MARCA_FUTURO.search(linha):
                continue
            for dia, mes, ano in DATA.findall(linha):
                try:
                    quando = date(int(ano or ano_base), int(mes), int(dia))
                except ValueError:
                    continue
                if quando < hoje:
                    vencidos.append({"pagina": p["caminho"], "trecho": linha[:240], "titulo": p["titulo"], "fatos_pagina": p["fatos"]})
                    break
        candidatos.extend(vencidos)
        atualizado = ler_data(p["atualizado_em"])
        if p["status"] == "rascunho" and atualizado and (hoje - atualizado).days >= dias_rascunho:
            tarefas.append(nova_tarefa(
                "validacao_pendente", "auditor_validade",
                f"\"{p['titulo']}\" está em rascunho há {(hoje - atualizado).days} dias",
                "Páginas em rascunho não foram conferidas por uma pessoa.",
                "Revisar a página e mudar o status para validado, com validado_por (função) e validado_em.",
                [{"pagina": p["caminho"], "trecho": f"status: rascunho, atualizado_em: {p['atualizado_em']}"}],
                prioridade="baixa", chave=p["caminho"],
            ))
        elif atualizado and (hoje - atualizado).days >= dias_revisao:
            tarefas.append(nova_tarefa(
                "revisao_periodica", "auditor_validade",
                f"\"{p['titulo']}\" não é atualizada há mais de {dias_revisao} dias",
                "Informação antiga pode ter mudado.",
                "Conferir se há fonte nova sobre o tema.",
                [{"pagina": p["caminho"], "trecho": f"atualizado_em: {p['atualizado_em']}"}],
                prioridade="baixa", chave=p["caminho"] + "|" + str(p["atualizado_em"]),
            ))

    confirmados, confirmou = set(range(len(candidatos))), False
    if llm and candidatos:
        confirmados, confirmou = confirmar_prazos(candidatos, hoje, llm, modelo), True
    por_pagina = {}
    for i, c in enumerate(candidatos):
        if i in confirmados:
            por_pagina.setdefault((c["pagina"], c["titulo"]), []).append({"pagina": c["pagina"], "trecho": c["trecho"]})
    for (caminho, titulo), linhas in por_pagina.items():
        aviso = "" if confirmou else " Não confirmado pelo modelo: pode ser só histórico."
        tarefas.append(nova_tarefa(
            "prazo_passado", "auditor_validade", f"Prazo ou evento que já passou em \"{titulo}\"",
            f"{len(linhas)} linha(s) falam de algo previsto para antes de {hoje:%d/%m/%Y}, sem desfecho registrado.{aviso}",
            "Conferir se aconteceu e registrar o desfecho com uma fonte nova (ata ou comunicado).",
            linhas, chave=caminho + "|" + "|".join(l["trecho"] for l in linhas),
        ))
    return tarefas, {"candidatos_por_regra": len(candidatos), "confirmados": len(confirmados) if candidatos else 0,
                     "confirmado_pelo_modelo": confirmou, "normas_antigas": n_normas}


TOKENS_POR_CHAMADA_DETECTOR = 30_000  # acima disso, o detector divide as páginas mudadas em lotes


VIZINHAS_POR_PAGINA = 6  # 3 pelo critério normalizado + 3 pela contagem bruta (podem coincidir)


def hashes_por_pagina(paginas):
    """Hash de cada página, para saber quais mudaram desde o último ciclo."""
    return {p["caminho"]: hashlib.sha256(p["texto"].encode("utf-8")).hexdigest()[:16] for p in paginas}


def paginas_mudadas(paginas, hashes_anteriores):
    """Caminhos novos ou alterados desde a última comparação. Sem histórico: None (compara tudo)."""
    if not hashes_anteriores:
        return None
    atuais = hashes_por_pagina(paginas)
    return sorted(c for c, h in atuais.items() if hashes_anteriores.get(c) != h and not c.endswith("pendencias.md"))


def lotes_do_detector(paginas, mudadas, vizinhas=VIZINHAS_POR_PAGINA, limite=TOKENS_POR_CHAMADA_DETECTOR):
    """Agrupa cada página mudada com as mais parecidas (busca por palavras) até o limite de tokens.

    Uma contradição envolve pelo menos uma página que mudou: pares de páginas que não mudaram
    já foram comparados antes. As vizinhas trazem os temas em comum, onde a contradição aparece.
    Devolve lista de (caminhos_do_lote, caminhos_mudados_no_lote).
    """
    from caex.conhecimento import palavras
    por_caminho = {p["caminho"]: p for p in paginas}
    textos = {c: p["texto"] for c, p in por_caminho.items() if not c.endswith("pendencias.md")}
    vocab = {c: palavras.palavras(t) for c, t in textos.items()}
    titulos = {c: palavras.palavras(por_caminho[c].get("titulo") or "") for c in textos}
    lotes, atual, mudadas_lote, tokens = [], set(), [], 0
    for caminho in mudadas:
        if caminho not in textos:
            continue
        alvo = vocab[caminho]
        outras = [c for c in textos if c != caminho]
        # Dois critérios, porque cada um erra onde o outro acerta (medido com evals/contradicao):
        # - normalizado (+ bônus de título): acha a página curta do mesmo tema, que a contagem bruta perde;
        # - contagem bruta de palavras em comum: acha a página longa (histórico), que a normalização pune.
        normalizado = sorted(outras, key=lambda c: (-(palavras.semelhanca(alvo, vocab[c]) + 0.1 * len(titulos[c] & alvo)), c))
        bruto = sorted(outras, key=lambda c: (-len(alvo & vocab[c]), c))
        metade = max(1, (vizinhas + 1) // 2)
        grupo = {caminho} | {c for c in normalizado[:metade] if alvo & vocab[c]} | {c for c in bruto[:metade] if alvo & vocab[c]}
        extra = sum(len(textos[c]) // 4 for c in grupo - atual)
        if atual and tokens + extra > limite:
            lotes.append((sorted(atual), mudadas_lote))
            atual, mudadas_lote, tokens = set(), [], 0
            extra = sum(len(textos[c]) // 4 for c in grupo)
        atual |= grupo
        mudadas_lote.append(caminho)
        tokens += extra
    if atual:
        lotes.append((sorted(atual), mudadas_lote))
    return lotes


def tokens_do_detector(paginas, mudadas):
    """Estimativa de tokens de entrada do próximo detector (para o orçamento)."""
    if mudadas is None:
        return sum(len(p["texto"]) for p in paginas) // 4
    por_caminho = {p["caminho"]: p["texto"] for p in paginas}
    return sum(sum(len(por_caminho[c]) for c in do_lote) // 4 for do_lote, _ in lotes_do_detector(paginas, mudadas))


def detector_contradicao(paginas, llm, modelo, mudadas=None):
    """O modelo aponta contradições; o código confere cada trecho na página.

    `mudadas` None: compara a wiki inteira (primeira vez). Lista: só lotes com as páginas que
    mudaram e as vizinhas delas, e o prompt pede para comparar sempre com uma página mudada.
    """
    pendencias = next((p["texto"] for p in paginas if p["caminho"].endswith("pendencias.md")), "")
    por_pagina = {p["caminho"]: p for p in paginas}
    if mudadas is None:
        lotes = [([p["caminho"] for p in paginas if not p["caminho"].endswith("pendencias.md")], None)]
    else:
        lotes = lotes_do_detector(paginas, mudadas)
    respostas = []
    for do_lote, mudadas_lote in lotes:
        wiki = "\n\n".join(f'<pagina caminho="{c}">\n{por_pagina[c]["texto"]}\n</pagina>' for c in do_lote)
        foco = ("" if mudadas_lote is None else
                "Só interessam contradições em que pelo menos uma das duas páginas está nesta lista "
                "(as que mudaram desde a última comparação): " + ", ".join(mudadas_lote))
        prompt = (caminhos.prompt("zelador-contradicao").replace("{{pendencias}}", pendencias)
                  .replace("{{foco}}", foco).replace("{{paginas}}", wiki))
        respostas.append((llm(prompt, modelo, "detector_contradicao"), set(mudadas_lote or do_lote)))
    por_caminho = {p["caminho"]: normalizar_texto(p["texto"]) for p in paginas}
    tarefas, descartadas, fora_do_foco = [], 0, 0
    contradicoes = []
    for resposta, foco_lote in respostas:
        for c in resposta.get("contradicoes", [])[:20]:
            if c.get("pagina_a") not in foco_lote and c.get("pagina_b") not in foco_lote:
                fora_do_foco += 1  # par de páginas que não mudaram: já comparado antes
                continue
            contradicoes.append(c)
    for c in contradicoes:
        a, b = c.get("pagina_a", ""), c.get("pagina_b", "")
        ta, tb = c.get("trecho_a", ""), c.get("trecho_b", "")
        confere = (len(ta) >= 15 and len(tb) >= 15
                   and normalizar_texto(ta) in por_caminho.get(a, "") and normalizar_texto(tb) in por_caminho.get(b, ""))
        if not confere:
            descartadas += 1
            continue
        tarefas.append(nova_tarefa(
            "contradicao", "detector_contradicao",
            f"Possível contradição entre {a} e {b}",
            c.get("explicacao", ""),
            "Conferir as fontes citadas e registrar o tratamento em pendencias.md.",
            [{"pagina": a, "trecho": ta}, {"pagina": b, "trecho": tb}],
            prioridade="alta", chave=f"{a}|{b}|{normalizar_texto(ta)}|{normalizar_texto(tb)}",
        ))
    return tarefas, {"descartadas_sem_evidencia": descartadas, "fora_do_foco": fora_do_foco,
                     "chamadas": len(lotes), "paginas_mudadas": None if mudadas is None else len(mudadas)}


MARCA_MEMBRO = "[marcada por um membro] "


def cacador_lacunas(perguntas, paginas, llm, modelo, min_perguntas=2):
    """Agrupa perguntas sem resposta por tema e sugere quem procurar.

    Um tema vira tarefa com `min_perguntas` perguntas ou com uma só, se um membro a marcou como
    lacuna: a marcação é um sinal humano, mais forte que a resposta sem fonte.
    """
    perguntas = [limpar(q)[:300] for q in perguntas][:60]
    if not perguntas:
        return [], {"perguntas": 0}
    indice = "\n".join(f"- {p['titulo']} ({p['caminho']})" for p in paginas)
    contatos = next((p["texto"] for p in paginas if p["caminho"].endswith("contatos.md")), "")
    lista = "\n".join(f"{i}. {q}" for i, q in enumerate(perguntas))
    resposta = llm(caminhos.prompt("zelador-lacunas").replace("{{indice}}", indice)
                   .replace("{{contatos}}", contatos).replace("{{perguntas}}", lista), modelo, "cacador_lacunas")
    tarefas = []
    for t in resposta.get("temas", [])[:15]:
        idx = sorted({i for i in t.get("perguntas", []) if isinstance(i, int) and 0 <= i < len(perguntas)})
        marcada = any(perguntas[i].startswith(MARCA_MEMBRO) for i in idx)
        if not idx or (len(idx) < min_perguntas and not marcada):
            continue
        exemplos = [{"pagina": "pergunta", "trecho": perguntas[i].removeprefix(MARCA_MEMBRO)} for i in idx[:5]]
        if t.get("existe_na_wiki"):
            tarefas.append(nova_tarefa(
                "chat_nao_achou", "cacador_lacunas",
                f"O chat não achou \"{t.get('tema', '')}\", mas a wiki parece ter ({len(idx)} perguntas)",
                f"Página provável: {t.get('pagina') or 'não indicada'}.",
                "Conferir se a página responde mesmo e, se sim, melhorar título, resumo ou o prompt do oráculo.",
                exemplos, prioridade="media", chave=str(t.get("tema", "")).strip().lower(),
            ))
        else:
            tarefas.append(nova_tarefa(
                "lacuna_recorrente", "cacador_lacunas",
                (f"Perguntaram {len(idx)} vezes sobre \"{t.get('tema', '')}\"" if len(idx) > 1
                 else f"Um membro marcou como lacuna: \"{t.get('tema', '')}\""),
                "A wiki não tem fonte sobre o tema." + (" Marcada como lacuna por um membro." if marcada else ""),
                "Pedir a fonte a quem pode responder e, quando chegar, registrar no manifest.",
                exemplos, quem_procurar=t.get("quem_procurar"), rascunho=t.get("rascunho_pedido"),
                prioridade="alta" if len(idx) >= 5 else "media", chave=str(t.get("tema", "")).strip().lower(),
            ))
    return tarefas, {"perguntas": len(perguntas)}


def moderador(arquivos, classificar):
    """Triagem das fontes novas com o classificador do ingest. Nunca grava nomes."""
    tarefas = []
    for arquivo in arquivos:
        texto = arquivo["texto"]
        resultado = classificar(arquivo["nome"], texto)
        if resultado["injecao"]:
            tarefas.append(nova_tarefa(
                "fonte_suspeita", "moderador", f"Fonte com possível injeção: {arquivo['nome']}",
                f"Sinais: {', '.join(resultado['sinais']) or 'não informados'}.",
                "Não usar. Registrar no manifest com uso: quarentena, se for guardar.",
                prioridade="alta", chave=arquivo["hash"],
            ))
        else:
            n = len(resultado["nomes"])
            tarefas.append(nova_tarefa(
                "fonte_nova", "moderador", f"Fonte nova pronta para ingest: {arquivo['nome']}",
                f"Sem sinal de injeção. {n} nome(s) de pessoa detectado(s) para anonimizar.",
                "Anonimizar, registrar no manifest com a autoridade correta e compilar as páginas.",
                prioridade="media", chave=arquivo["hash"],
            ))
    return tarefas, {"fontes": len(arquivos)}


def acompanhamento(tarefas_abertas, paginas, hoje, dias_parada=14):
    """Revisa as tarefas abertas. Nunca muda o status: só anota.

    - "parece resolvida" quando a evidência sumiu da página ou a página foi validada;
    - lembrete quando a tarefa está parada há dias_parada dias ou mais (no máximo
      um por semana), subindo a prioridade um degrau a cada lembrete.
    Devolve (lista de (id, tarefa_atualizada), estatísticas).
    """
    texto_por_caminho = {p["caminho"]: normalizar_texto(p["texto"]) for p in paginas}
    status_por_caminho = {p["caminho"]: p["status"] for p in paginas}
    degraus = ["baixa", "media", "alta"]
    mudancas, resolvidas, lembretes = [], 0, 0
    for tarefa in tarefas_abertas:
        t = json.loads(json.dumps(tarefa))  # cópia
        notas = t.setdefault("acompanhamento", [])
        mudou = False

        if not t.get("parece_resolvida"):
            motivo = None
            evid = [e for e in t.get("evidencias", []) if str(e.get("pagina", "")).startswith("wiki/")]
            if t["tipo"] == "validacao_pendente" and evid:
                if status_por_caminho.get(evid[0]["pagina"]) not in (None, "rascunho"):
                    motivo = "a página não está mais em rascunho"
            elif evid and t["tipo"] in ("prazo_passado", "contradicao", "revisao_periodica"):
                sumidos = [e for e in evid if normalizar_texto(e.get("trecho", "")) not in texto_por_caminho.get(e["pagina"], "")]
                todos = t["tipo"] == "prazo_passado"
                if (todos and len(sumidos) == len(evid)) or (not todos and sumidos):
                    motivo = "o trecho citado não está mais na página"
            if motivo:
                t["parece_resolvida"] = motivo
                notas.append({"em": hoje.isoformat(), "nota": f"Parece resolvida: {motivo}. Confirme e marque como feita."})
                resolvidas += 1
                mudou = True

        criada = ler_data(t.get("criada_em"))
        ultimo = ler_data(t.get("ultimo_lembrete"))
        if (not t.get("parece_resolvida") and criada and (hoje - criada).days >= dias_parada
                and (ultimo is None or (hoje - ultimo).days >= 7)):
            antes = t.get("prioridade", "media")
            t["prioridade"] = degraus[min(degraus.index(antes) + 1, 2)] if antes in degraus else "media"
            t["ultimo_lembrete"] = hoje.isoformat()
            notas.append({"em": hoje.isoformat(),
                          "nota": f"Parada há {(hoje - criada).days} dias. Prioridade: {antes} → {t['prioridade']}."})
            lembretes += 1
            mudou = True
        if mudou:
            mudancas.append((t["id"], t))
    return mudancas, {"parecem_resolvidas": resolvidas, "lembretes": lembretes}
