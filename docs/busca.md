# Busca do chat (RAG híbrido sobre a wiki)

O chat não manda a wiki inteira ao modelo. Ele manda o **índice** e as **páginas mais
relacionadas** à pergunta, então o custo de cada pergunta quase não muda quando a wiki cresce.
Na wiki fictícia, que é pequena, isso quase não faz diferença; no CA real que inspirou esta
demonstração, o contexto caiu de ~18 mil para ~4 mil tokens por pergunta.

## Como funciona

```text
pergunta (já reescrita, se for continuação)
   │
   ├─ palavras: BM25 nas seções ───────────┐
   │                                       ├─ RRF junta as listas → páginas das melhores seções
   └─ significado: vetor da pergunta  ─────┘        │
      × vetores das seções (indice/vetores.json)    ▼
                                         índice + até 5 páginas inteiras → oráculo
```

- **Unidade de busca = seção** (`página > ## > ###`), não pedaço de tamanho fixo. Ideia do STAIR
  (IBM): a estrutura do sumário dá a cada pedaço um tema e uma fronteira claros. Seções que se
  repetem em toda página ("Quem procurar", "Páginas relacionadas") ficam fora da busca.
- **O modelo recebe a página inteira**, não só a seção, para ver o que foi substituído e o que
  ainda não se sabe. O índice sempre vai junto, como sumário.
- **Palavras (BM25):** sem acento, sem palavras vazias, cortadas em 6 letras ("reagendou" e
  "reagendamento" casam). Acerta siglas e termos exatos.
- **Significado (vetores):** `multilingual-e5-small` em ONNX int8 (`vetores.py`), que roda dentro
  do próprio servidor: sem chave, sem cota. Acerta paráfrases ("novatos" → Semana de Integração).
- **RRF** (Reciprocal Rank Fusion): cada lista dá `1/(60 + posição)`; não precisa calibrar notas.
- **O código escolhe, não o modelo.** Nenhuma chamada de geração a mais por pergunta.

## Quando algo falha

| Situação | O que acontece |
|---|---|
| Sem `indice/vetores.json` ou com falha no modelo de embedding | Busca só por palavras |
| Índice feito com outro modelo | Busca só por palavras, com aviso no log (vetores de modelos diferentes não se comparam) |
| Nada casou | Vai a wiki inteira, para não inventar uma lacuna |
| `BUSCA_MODO=tudo` | Volta ao comportamento antigo (wiki inteira) |

## Rotina

```bash
python3 tools/lint_wiki.py
python3 tools/indexar.py         # só as seções novas ou mudadas; 1ª vez baixa ~135 MB do modelo
python3 tools/avaliar_busca.py   # mede a busca, sem cota
git add wiki sources indice
```

Na Vercel, a primeira pergunta de cada instância baixa o modelo do Hugging Face para `/tmp` e
demora alguns segundos a mais. O modelo não vai no git (passa do limite de 100 MB por arquivo).

## Avaliação

`evals/busca/perguntas.json`: 15 perguntas fictícias, cada uma com a página certa como gabarito
(estilo SearchTome), metade paráfrases.

- **acerto@1:** a página certa ficou em 1º lugar.
- **acerto@5:** a página certa ficou entre as 5 que vão ao modelo (é o que importa para a resposta).

| modo | acerto@1 | acerto@5 |
|---|---|---|
| palavras (BM25) | 67% | 87% |

Os erros do BM25 são paráfrases sem palavra em comum com a página ("Dá para entrar lá no
sábado?"), justamente o caso dos vetores. Para medir vetores e híbrida, rode `tools/indexar.py` e
`tools/avaliar_busca.py`. Para comparar modelos: `--modelos e5-small,st:<modelo>` (os `st:` usam
sentence-transformers, só no terminal).

Na wiki real do CA (45 perguntas, 107 seções), o resultado foi:

| modo | acerto@1 | acerto@5 | tokens por pergunta |
|---|---|---|---|
| wiki inteira (antes) | — | 100% (tudo vai) | ~18.000 |
| palavras (BM25) | 64% | 93% | ~3.800 |
| vetores e5-small | 71% | 98% | ~4.000 |
| híbrida | 78% | 100% | ~4.000 |

## O que do STAIR não foi usado

- **Fine-tuning de um modelo por corpus** (Mistral 7B com LoRA): não roda numa função serverless,
  e a wiki muda a cada ata.
- **O modelo escolher a seção lendo o sumário:** no paper, um modelo genérico sem ajuste fica
  abaixo do BM25, e custaria uma chamada a mais por pergunta.
