# Ingestão em lote: do compilado bagunçado à wiki

**Papel:** transformar um zip ou uma pasta com dezenas de documentos em páginas com fonte.
**Não faz:** não publica sozinha. Há três pontos de revisão humana antes do commit.

O formulário do site recebe **uma ata por vez** e abre um PR. Estas ferramentas de terminal cuidam do
**acervo antigo**: muitos documentos, em formatos diferentes, com repetição e nomes de pessoas.

```text
 compilado (zip, pasta, PDF, DOCX, HTML, texto, conversa exportada)
   │ 1. ORGANIZAR   tools/organizar.py <compilado>
   │    o código ignora mídia e descarta duplicatas; o modelo barato aponta onde começa cada documento
   ▼
 entrada/organizado/    ainda com nomes: fora do git
   │ 2. TRIAR       tools/triar.py
   │    o modelo barato detecta injeção e nomes; o código troca os nomes em todas as fontes e confere
   ▼
 entrada/triado/        anonimizado: ainda fora do git
   │ 3. COMPILAR    tools/compilar.py plano  →  revisão  →  tools/compilar.py rodar
   │    o plano não usa modelo; ao rodar, o modelo forte propõe operações e o código valida ou desfaz
   ▼
 conhecimento/fontes/ e conhecimento/wiki/  →  git diff, lint e commit por uma pessoa
```

## O modelo aponta, o código faz

- **Organizar:** o modelo copia as primeiras palavras de cada documento. O código procura esse trecho e corta; um início inventado é descartado.
- **Triar:** o modelo lista nomes. O código troca, inclusive nas fontes em que o modelo não achou, e avisa sobre rótulos de fala que ainda parecem nome.
- **Compilar:** o modelo propõe operações. O código recusa citação inexistente e nome de pessoa, e desfaz tudo se o lint falhar.

## Decisões

- **Documento longo vai em pedaços**, e o compilador recebe só o índice e as páginas parecidas, não a wiki inteira.
- **Fonte sem data fica fora do plano.** A regra "a decisão mais nova vence" depende da data, e inventar uma seria pior.
- **Só o lote aceita fonte `oficial`.** No formulário público, ninguém declara a própria fonte como oficial.
- **Tudo é retomável.** Se a cota diária do modelo acaba, a ferramenta para e continua de onde parou.
- **Zip é lido em memória**, com limite de tamanho e de profundidade.

## Como rodar

```bash
python3 tools/organizar.py caminho/compilado.zip --sem-modelo   # sem chave: extrai e deduplica
python3 tools/organizar.py caminho/compilado.zip                # com o modelo barato
python3 tools/triar.py
python3 tools/compilar.py plano                                 # revise entrada/compilacao/plano.md
python3 tools/compilar.py rodar --limite 3
python3 tools/lint_wiki.py
```

## Revisão humana

1. Depois de triar: os rótulos suspeitos do relatório são nomes ou não?
2. Antes de compilar: autoridade, data e inclusão de cada fonte no plano.
3. Depois de compilar: `git diff` e leitura das páginas.

Testes, sem rede e com textos inventados: `tests/test_organizador.py`, `tests/test_triagem_lote.py` e `tests/test_compilacao.py`.
