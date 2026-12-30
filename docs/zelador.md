# Zelador da wiki

**Papel:** vigiar a wiki que já existe e propor tarefas para a gestão.
**Não faz:** não altera páginas, não ingere documentos (isso é o ingest) e não responde perguntas (isso é o chat).

O oráculo **reage**: alguém pergunta, ele responde. O zelador **toma a iniciativa**: ninguém pediu,
mas um prazo venceu, então ele avisa. O resultado são tarefas na página `/zelador`.

## Arquitetura

```text
   evento do banco (pergunta sem resposta, lacuna marcada), ronda diária do cron ou terminal
                                      │
                                      ▼
   COORDENADOR (modelo barato): olha só contagens (páginas mudadas, perguntas novas,
   tarefas abertas) e propõe um plano em JSON: quais agentes rodar e por quê
                                      │
                                      ▼
   CÓDIGO CONFERE O PLANO: a ferramenta existe? tem motivo para rodar? cabe no orçamento?
                                      │
      ┌──────────────┬────────────────┼────────────────┬────────────────┐
      ▼              ▼                ▼                ▼                ▼
  auditor de     caçador de      detector de       moderador      acompanhamento
  validade       lacunas         contradição       (só terminal)  (sem modelo)
      └──────────────┴────────────────┼────────────────┴────────────────┘
                                      ▼
             tarefas (sem duplicar, no máximo 10 por ciclo) → uma pessoa decide
```

## Os agentes

| Agente | O que procura | Modelo |
|---|---|---|
| Auditor de validade | Prazo que passou sem desfecho, rascunho parado há 30 dias, norma oficial com mais de 5 anos, mandato vencido | Regras; o barato só confirma os prazos |
| Caçador de lacunas | Perguntas do chat sem resposta, agrupadas por tema (2 perguntas, ou 1 marcada como lacuna) | Barato |
| Detector de contradição | Afirmações incompatíveis entre as páginas que mudaram e as vizinhas de tema | Forte |
| Moderador | Arquivos soltos em `entrada/`: injeção de prompt e nomes. Só no terminal, porque o site não tem essa pasta | Barato |
| Acompanhamento | Tarefas abertas que parecem resolvidas ou estão paradas há 14 dias. Nunca fecha nada | Nenhum |

O detector é incremental: guarda um hash de cada página e manda ao modelo só as que mudaram, com até 6 vizinhas.

## Limites (no código, não no prompt)

1. **Não altera a wiki.** Um teste confere o hash antes e depois de um ciclo.
2. **Lista fechada de ferramentas.** Um nome inventado pelo modelo é descartado.
3. **Orçamento por ciclo** (`ZELADOR_ORCAMENTO_USD`, padrão US$ 0,10). O código estima antes e corta o que estouraria.
4. **Evidência conferida.** Uma contradição só vira tarefa se os dois trechos existirem nas páginas.
5. **Sem dados pessoais.** E-mails e telefones são removidos do que é gravado.
6. **Rajadas.** Entre ciclos por evento há um intervalo mínimo (30 minutos); os outros eventos ficam anotados.
7. **Plano de reserva.** Se o coordenador falhar, um plano por regras assume.
8. **Site público, decisão da gestão.** Qualquer pessoa lê as tarefas; mudar a situação exige `GESTAO_TOKEN`.

## Como rodar

```bash
python3 tools/zelador.py ciclo --sem-modelo --local --hoje 2030-05-15   # só regras, custo zero
python3 tools/zelador.py ciclo --local --hoje 2030-05-15                # com os agentes (usa o Gemini)
python3 tools/zelador.py tarefas --local
python3 tools/zelador.py feita <id> --local
python3 tools/avaliar_contradicao.py --juntos                           # contradições plantadas (usa o Gemini)
```

`--hoje` existe porque a wiki fictícia fica em 2030; no site, a mesma data vem de `ZELADOR_HOJE`. Ela só
serve para comparar com as datas da wiki: os intervalos entre ciclos usam o relógio real. Sem banco, as
perguntas sem resposta vêm de `zelador/perguntas.jsonl`.

### Na Vercel
1. Rode `caex/banco/sql/zelador.sql` no Supabase.
2. Crie as variáveis `CRON_SECRET`, `GESTAO_TOKEN` e `ZELADOR_HOJE`.
3. O `vercel.json` já agenda a ronda diária em `/api/zelador/ciclo`.
4. Para os eventos, siga os comentários de `caex/banco/sql/zelador-eventos.sql`. Depois faça no chat uma
   pergunta que a wiki não cobre e veja o ciclo "evento" em `/zelador`.

## Limitações
- O nome do tema vem do modelo: o mesmo assunto com outro nome pode gerar tarefa repetida.
- O auditor só enxerga datas no formato dd/mm. "Em agosto" não é detectado.
- Uma contradição entre páginas de vocabulário muito diferente pode escapar do detector incremental.
- A avaliação do detector ainda não foi rodada com os casos fictícios deste repositório.
