# Oráculo do CAEX: um chat que responde só com uma wiki mantida por IA

> **Todos os dados deste repositório são fictícios.** O Centro Acadêmico de Exemplo (CAEX) e a Universidade Modelo do Vale não existem.

Um oráculo para dúvidas internas de um centro acadêmico. Ele responde só com o que está numa wiki revisada por pessoas, cita a fonte de cada informação e diz quando não sabe. A wiki é mantida por um agente: qualquer pessoa envia uma ata pelo site, a IA propõe as mudanças, o código confere e a gestão aprova num Pull Request.

**No ar:** [caex-llm-wiki.vercel.app](https://caex-llm-wiki.vercel.app) · [painel](https://caex-llm-wiki.vercel.app/painel) · [enviar uma ata](https://caex-llm-wiki.vercel.app/enviar) · [revisão da wiki](https://caex-llm-wiki.vercel.app/revisar) · [documentação da API](https://caex-llm-wiki.vercel.app/docs)

**Estado:** em produção e testado de ponta a ponta. Uma ata enviada pelo site virou um PR, foi aprovada e, minutos depois, o chat respondeu com a informação nova, citando a ata. Toda segunda, uma automação no Make manda à gestão um resumo da semana com IA, e um painel público mostra o uso semana a semana.

## O que ele faz

| Função | Como funciona |
|---|---|
| **Perguntar** | Uma busca híbrida (palavras + vetores) escolhe as páginas da wiki ligadas à pergunta, e o modelo responde só com elas, citando a ata de cada fato. Citações que não existem aparecem riscadas. Quando a wiki não sabe, diz isso e indica quem procurar |
| **Revisar** | A página `/revisar` roda o lint, sem IA: citações, links, estrutura e dados pessoais |
| **Alimentar** | Qualquer pessoa envia uma ata. A IA faz a triagem (injeção de prompt, nomes) e compila as mudanças, o código aplica guardrails e lint, e um PR vai para a gestão |
| Histórico compartilhado | Todo o CA vê e continua os mesmos chats, sem login. Qualquer pessoa pode apagar um chat |
| Perguntas de continuação | "E quem organiza?" vira "Quem organiza a Semana de Integração?" antes de ser respondida |
| Cache exato | A mesma pergunta, com a mesma wiki e o mesmo modelo, reaproveita a resposta. Wiki nova invalida o cache sozinha |
| Avaliação das respostas | Cada resposta tem "Útil" e "Informar erro". A avaliação fica no histórico, e o resumo semanal mostra quais respostas foram marcadas com erro |
| **Painel** | A página `/painel` mostra, semana a semana: perguntas com e sem fonte, cache, avaliações, atas publicadas e as lacunas mais perguntadas |
| **Zelador (prévia)** | `tools/zelador.py` lê a wiki e propõe tarefas: prazos que passaram sem desfecho, lacunas registradas, rascunhos parados, fontes sem página. Nunca altera a wiki. [Prévia e versão real](#zelador-prévia-e-versão-real) |
| **Resumo semanal (Make)** | Toda segunda às 8h, um cenário no Make busca o relatório da semana na API, o Gemini analisa as lacunas e o Gmail envia à gestão o que cada ata mudou, o que travou, os avisos da semana e as pendências. [Como funciona](docs/automacao-make.md) |

## Arquitetura

```text
                         ┌──────────────── API FastAPI (Vercel) ────────────────┐
Membros do CA ─────────▶ │  Perguntar        Revisar         Enviar             │
                         └──────┬─────────────────────────────────┬─────────────┘
                                │                                 │ fila com trava
           busca híbrida (BM25 + e5) → Gemini + cache             ▼
                                                     Worker (GitHub Actions)
                                                     triagem → compilador (Gemini)
                                                     → guardrails → lint
                                                                  │
                                                                  ▼
                              Wiki publicada ◀── merge ── Pull Request ◀── Gestão revisa

Toda segunda: Make ──▶ /api/relatorio/semanal ──▶ Gemini (lacunas) ──▶ Gmail para a gestão
A qualquer hora: /painel ──▶ /api/painel (histórico agregado por semana)
```

A wiki segue o padrão **LLM Wiki**: em vez de buscar trechos soltos das atas a cada pergunta, um agente compila as fontes em páginas Markdown, com citação em cada linha, lacunas e contradições explícitas. Atas se substituem e se contradizem; um trecho solto não diz qual vale, uma página compilada diz.

Na hora de responder, o chat faz **RAG sobre a wiki compilada**: a busca acha as seções mais relacionadas à pergunta por palavras (BM25) e por significado (vetores do `multilingual-e5-small`, que roda no próprio servidor, sem cota), junta as duas listas (RRF) e manda ao modelo o índice e até 5 páginas inteiras. A unidade de busca é a seção da página, não um pedaço de tamanho fixo (ideia do paper STAIR, da IBM). Assim o custo de cada pergunta não cresce com a wiki. [Como funciona](docs/busca.md)

O princípio do ingest: **a IA propõe, o código verifica, uma pessoa aprova.** Os guardrails ficam no código, não no prompt: hierarquia de autoridade das fontes, citação válida em toda linha, nenhum nome de pessoa em texto gerado, toda substituição acompanhada da linha nova, relato não cria página.

## Avaliação

O comportamento é medido com testes, não por impressão.

| Componente | Como é avaliado | Resultado |
|---|---|---|
| Oráculo | 12 perguntas, 3 rodadas, pontuadas por código (citações) e por um modelo juiz (critérios) | 35 de 36 (97%) |
| Busca | 15 perguntas com a página certa como gabarito; acerto@1 e acerto@5, sem gastar cota | BM25: 67% no topo e 87% entre as 5. Na wiki real do CA, a híbrida chegou a 100% entre as 5 ([docs/busca.md](docs/busca.md)) |
| Reescrita de perguntas | 8 casos com checagem textual, 3 rodadas | 8 de 8 nas 3 rodadas |
| Ingest | 14 casos com o Gemini real: injeção, nomes, contradição, substituição, autoridade, página nova | 14 de 14 ([relatórios](evals/resultados/)) |
| Código | Suíte `unittest` sem rede, no CI a cada PR | Mais de 250 testes |
| Produção | Ata enviada pelo site → PR → merge → resposta citada no chat | Funcionou |

A primeira rodada do ingest com o modelo real deu 8 de 14. O caminho até 14 de 14 está registrado rodada a rodada em [`evals/resultados/historico/`](evals/resultados/historico/README.md).

## Decisões e aprendizados

- **Tirar contexto confuso venceu mais regras no prompt.** O que resolveu as citações erradas do oráculo foi remover do contexto o campo `id` das páginas.
- **O esquema JSON é parte do prompt.** Com um formato único e tudo opcional, o modelo misturava campos de operações diferentes e chegou a entrar em loop. Um formato por operação, com campos obrigatórios, resolveu. A ordem dos campos virou ordem de raciocínio: contradições são geradas antes das operações.
- **Quando um eval reprova, pergunte quem errou.** Nas rodadas do ingest erraram o modelo, o código (uma regra de segurança que nunca disparava) e o próprio eval (um juiz sem evidência). Corrigir o modelo quando o erro é do eval piora o sistema.
- **O que só pode ter um valor, o código preenche.** A fonte que substitui uma linha é sempre a ata em compilação; pedir isso ao modelo só criava mais uma chance de erro.
- **Eval e revisão humana se completam.** Com 14 de 14 no eval, a primeira ata real ainda revelou uma lacuna que nenhum caso cobria. O que a revisão acha vira caso novo.
- **O código monta os fatos, a IA interpreta.** No resumo semanal, listas de atas, motivos, datas e contagens saem prontas da API; o Gemini só agrupa as lacunas por tema e sugere ações. Um modelo pode esquecer um item ou trocar uma data; o código não.
- **A citação torna cada mudança rastreável.** Toda linha gravada pelo ingest cita a ata de origem, então "o que esta ata mudou" é só procurar a citação na wiki.
- **Cache exato, não semântico.** "Quando será a Semana?" e "Quando foi aprovada a Semana?" parecem iguais para uma busca por significado, mas pedem respostas diferentes.
- **Dados pessoais e segurança.** O navegador nunca fala com o banco; só a API tem a chave secreta, e as tabelas têm RLS sem políticas públicas. Texto do modelo entra na página sempre como texto, nunca como HTML. Erros que vão para o log público do Actions são limpos de nomes e PII.

## Processo

As funcionalidades novas seguem um fluxo guiado por especificação, com agentes de IA em papéis separados:

1. **Grill me:** um agente entrevista o plano até cada decisão ter um motivo (47 decisões no ingest).
2. **Spec:** as decisões viram [`docs/especificacao-ingest.md`](docs/especificacao-ingest.md).
3. **Tickets:** a spec vira Issues no GitHub, fatias verticais da mais arriscada para a mais simples.
4. **Implementação:** um ticket por sessão, cada um numa branch, com PR e CI.
5. **Revisão:** uma sessão separada revisa o código gerado; cada achado vira um PR com testes.

Ferramentas: Claude (planejamento, revisão e diagnóstico dos evals), OpenCode e Cursor (implementação), Gemini (o modelo do produto).

## API

| Endereço | Método | Função |
|---|---|---|
| `/api/perguntar` | POST | Responde usando só a wiki. Aceita `chat_id` para continuar uma conversa |
| `/api/chats` | GET | Lista o histórico compartilhado |
| `/api/chats/{id}` | GET / DELETE | Abre ou apaga um chat |
| `/api/wiki` | GET | Páginas, fontes e o que a wiki ainda não cobre |
| `/api/lint` | GET | Revisão automática da wiki |
| `/api/metricas` | GET | Perguntas feitas e respostas reaproveitadas |
| `/api/painel` | GET | Uso por semana (4 a 12 semanas), lacunas frequentes, respostas com erro, envios e estado da wiki |
| `/api/mensagens/{id}/avaliacao` | POST | Avalia uma resposta: útil, erro ou lacuna. Fica no histórico; erro tira a resposta do cache |
| `/api/registros` | POST | Registra uma lacuna ou um erro num webhook (usado quando a resposta não foi salva no histórico) |
| `/api/enviar/config` | GET | Estado público do formulário de envio |
| `/api/enviar` | POST | Recebe uma ata e a coloca na fila |
| `/api/ingest/{id}` | GET | Andamento público de um envio |
| `/api/ingest/manutencao` | GET | Manutenção diária (cron); exige `CRON_SECRET` |
| `/api/relatorio/semanal` | GET | Perguntas, lacunas e envios da semana, para a automação no Make; exige `RELATORIO_TOKEN` |
| `/api/saude` | GET | Confirma que a API está no ar |

```bash
curl -X POST https://caex-llm-wiki.vercel.app/api/perguntar \
  -H "Content-Type: application/json" \
  -d '{"pergunta": "Quando será a Semana de Integração?"}'
```

## Estrutura

Dados de um lado, código do outro:

```text
conhecimento/          o que a IA lê e escreve (dados)
  wiki/                páginas compiladas; comece por wiki/index.md
  fontes/              textos das fontes, por tipo, e manifest.json (ID, autoridade, data)
  indice/vetores.json  vetores das seções para a busca (gerado por tools/indexar.py)
caex/                  o código, um pacote Python
  api/                 o site: main.py monta o app; rotas/ tem um arquivo por assunto
  chat/                oráculo, busca híbrida (BM25 + e5 + RRF) e modelo de embedding
  conhecimento/        leitura da wiki e do manifesto, e o lint
  ingestao/            núcleo do ingest: privacidade (triagem), compilador, manifesto, gemini, erros
    site/              envio pelo site: regras do envio, fila, publicação do PR e manutenção diária
  zelador/             prévia do zelador: regras sem modelo que propõem tarefas
  banco/               cliente do Supabase (db.py) e os arquivos SQL (sql/)
  metricas/            painel semanal e relatório para o Make
  comum/               caminhos de tudo (caminhos.py) e relógio
tools/                 comandos de terminal: lint, worker do ingest, índice, zelador, avaliações
web/                   páginas HTML do site (servidas em /static)
prompts/               prompts do oráculo, da reescrita, do classificador e do compilador
evals/                 casos de avaliação, avaliadores e resultados
tests/                 suíte determinística, sem rede
docs/                  especificação, referência e operação do ingest; automação no Make
.github/workflows/     worker do ingest, fechamento do PR e CI
app.py                 só expõe a API para a Vercel (uvicorn app:app)
```

Documentação do ingest: [especificação](docs/especificacao-ingest.md), [referência técnica](docs/referencia-ingest.md) e [operação](docs/operacao-ingest.md). Automação: [Make](docs/automacao-make.md).

## Como rodar localmente

1. Crie um projeto no Supabase e rode `caex/banco/sql/schema.sql`, `caex/banco/sql/ingest.sql` e `caex/banco/sql/avaliacoes.sql` no SQL Editor.
2. Copie `.env.example` para `.env` e preencha a chave do Gemini, a URL e a chave secreta do Supabase.
3. Instale e rode:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn app:app --reload
```

Testes e avaliações:

```bash
python3 -m unittest discover -s tests       # suíte determinística
python3 tools/lint_wiki.py                  # revisão da wiki
python3 tools/testar_banco.py               # conexão com o Supabase
python3 tools/indexar.py                    # vetores da busca (1ª vez baixa ~135 MB do modelo)
python3 tools/avaliar_busca.py              # busca: palavras x vetores x híbrida, sem cota
python3 tools/zelador.py --hoje 2030-05-15  # um ciclo do zelador (a wiki fictícia fica em 2030)
python3 tools/run_evals.py                  # oráculo (usa o Gemini)
python3 tools/run_evals_reescrita.py        # reescrita (usa o Gemini)
python3 tools/run_evals_ingest.py           # ingest (usa o Gemini)
```

O eval do ingest respeita o plano gratuito do Gemini: espaça as chamadas e, se a cota diária acabar, permite continuar depois com `--retomar <relatório>`. `--apenas I07 I11` roda casos específicos e `--juiz <modelo>` troca o modelo avaliador.

## Zelador: prévia e versão real

### O que é

Uma wiki envelhece: um evento marcado acontece e ninguém registra o resultado, uma página fica em
rascunho para sempre, uma pergunta continua sem resposta. O zelador é um agente que **lê a wiki
periodicamente e faz uma lista de tarefas para a gestão**. Ele não corrige nada: só aponta o que
precisa de atenção e em qual página. Quem resolve é uma pessoa, pelo ingest ou editando a wiki.

### Como usar a prévia

```bash
python3 tools/zelador.py --hoje 2030-05-15   # a wiki fictícia fica em 2030; sem --hoje, usa a data de hoje
```

Exemplo de tarefa que ele cria:

```text
[alta] validade · wiki/decisoes/semana-de-integracao.md
    Prazo passou sem desfecho: "A Semana de Integração de 22/04/2030 começará às 14h, no
    Auditório Central." (22/04/2030). Aconteceu? Falta a fonte do resultado.
```

As tarefas aparecem no terminal e ficam em `zelador/tarefas.json`. A prévia tem três agentes,
todos feitos de regras simples, sem modelo de IA:

| Agente | O que procura | Tarefa que cria |
|---|---|---|
| Validade | Frase com data no futuro ("será", "começará", "até", "prazo") cuja data já passou, numa página que não foi atualizada depois | "Prazo passou sem desfecho" (prioridade alta) |
| Validade | Página em rascunho sem revisão há mais de 30 dias | "Rascunho parado" (baixa) |
| Lacunas | Itens da seção "O que ainda não sabemos" de cada página | "Procurar fonte para: ..." (média) |
| Fontes | Fonte registrada no manifesto que nenhuma página cita | "Fonte sem página" (média) |

### Como é na versão real

No CA que inspirou esta demonstração, o zelador roda sozinho e faz mais coisas:

- **Quando roda:** uma vez por dia (cron da Vercel) e também quando algo acontece no banco, por
  exemplo uma pergunta do chat que ficou sem resposta.
- **Quem decide o que rodar:** um coordenador (modelo barato) olha o que mudou desde o último
  ciclo e escolhe quais agentes rodar, dentro de um orçamento por ciclo. As regras grátis sempre rodam.
- **Agentes com modelo:**
  - *detector de contradição:* compara as páginas que mudaram com as de tema parecido e aponta
    afirmações incompatíveis. Se o trecho citado não existir na página, a tarefa é descartada;
  - *caçador de lacunas:* agrupa por tema as perguntas do chat que ficaram sem resposta e as que
    membros marcaram como lacuna;
  - *validade:* além das regras daqui, confirma com um modelo barato e vigia normas oficiais
    antigas e mandatos vencidos.
- **Onde ficam as tarefas:** no Supabase, com uma página no site para a gestão ver e fechar.

O princípio é o mesmo nas duas versões: **o modelo aponta, o código faz e uma pessoa decide.**
Nenhum agente altera a wiki.

## Próximos passos

1. **Fechar lacunas pelo ingest:** a operação `resolver_lacuna` (Issue #13) e os casos I15 e I16, vindos da revisão da primeira ata real.
2. **Eval em várias rodadas:** medir a taxa de aprovação do ingest, porque o mesmo caso pode variar entre rodadas com o modelo leve.
3. **Avisos na hora (segundo cenário do Make):** receber o webhook de notificações do ingest e avisar a gestão quando um PR abre ou um envio falha.
