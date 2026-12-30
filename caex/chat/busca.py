"""Busca híbrida da wiki: palavras (BM25) e significado (vetores), juntados por RRF.

Ideia tirada do STAIR (IBM): a unidade de busca é a seção que o compilador já escreve
(página > ## > ###), não um pedaço de tamanho fixo. Cada seção tem tema e fronteira claros,
então os pedaços não competem entre si. A busca acha seções, mas o chat recebe as páginas
inteiras dessas seções, para não perder o contexto (o que foi substituído, o que ainda não
se sabe). O índice da wiki (o "sumário") sempre vai junto.

O modelo não escolhe nada aqui: o código ranqueia, junta e limita.
Os vetores vêm de vetores.py (padrão: e5-small local, sem cota). Sem o arquivo de vetores,
com índice de outro modelo ou com falha no modelo, a busca usa só palavras (nunca quebra o chat).
"""
import hashlib
import json
import math
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from caex.chat import vetores as emb
from caex.chat.vetores import ErroEmbedding  # noqa: F401  (as ferramentas usam busca.ErroEmbedding)
from caex.comum import caminhos

ARQUIVO_VETORES = "indice/vetores.json"

INDICE = "wiki/index.md"
FORA_DA_BUSCA = {INDICE, "wiki/log.md", "wiki/pendencias.md"}
SECOES_IGNORADAS = {"quem procurar", "paginas relacionadas"}  # iguais em quase toda página
MAX_CARACTERES = 1500  # seção maior que isso é dividida (por linhas, sem cortar frase)
RRF_K = 60
K_PAGINAS = 5
PAGINA_GESTAO = "wiki/gestao.md"
PERGUNTA_DE_CARGO = re.compile(
    r"\b(quem|presidente|vice|diretor\w*|diretoria|gest[aã]o|cargo\w*|tesoureir\w*|secret[aá]ri\w*|"
    r"coordenador\w*|representante\w*|\brds?\b|titular\w*|suplente\w*)\b", re.I)

PALAVRAS_VAZIAS = set("""
de da do das dos em no na nos nas um uma uns umas o a os as e ou que se por com ao aos sem sob
para pela pelo pelas pelos como mais entre sobre quando onde qual quais cada todo toda todos todas
este esta estes estas esse essa esses essas isso isto ainda tambem foi foram ser sao era eram
deve devem pode podem fica apos antes depois seu sua seus suas nossa nosso dele dela eles elas
muito outro outra outros outras mesmo mesma assim entao existe existem tem tenho temos ter ja
me meu minha eu voce faz faco fazer da dar quero dá ha nao sim the
""".split())


# ---------- Seções ----------

@dataclass(frozen=True)
class Secao:
    pagina: str  # "wiki/processos/reingresso.md"
    trilha: str  # "Reingresso > O que as fontes dizem"
    texto: str

    @property
    def id(self):
        """Identificador estável da seção: muda só quando a página, a trilha ou o texto mudam."""
        return hashlib.sha256(f"{self.pagina}\n{self.trilha}\n{self.texto}".encode("utf-8")).hexdigest()[:16]

    @property
    def para_indexar(self):
        """Texto que vira vetor: a trilha de títulos e o conteúdo da seção."""
        return f"{self.trilha}\n{self.texto}"


def _sem_acento(texto):
    return unicodedata.normalize("NFKD", texto.lower()).encode("ascii", "ignore").decode("ascii")


def _tirar_frontmatter(texto):
    titulo = None
    if texto.startswith("---"):
        partes = texto.split("---", 2)
        if len(partes) == 3:
            m = re.search(r"^titulo:\s*(.+)$", partes[1], re.M)
            titulo = m.group(1).strip() if m else None
            texto = partes[2]
    return titulo, texto


def _dividir(linhas, limite=MAX_CARACTERES):
    """Junta linhas em blocos de até `limite` caracteres, sem cortar uma linha no meio."""
    blocos, atual = [], []
    for linha in linhas:
        if atual and sum(len(x) + 1 for x in atual) + len(linha) > limite:
            blocos.append(atual)
            atual = []
        atual.append(linha)
    if atual:
        blocos.append(atual)
    return ["\n".join(b) for b in blocos]


def secoes_da_pagina(rel, texto):
    """Divide uma página nas seções do sumário (# > ## > ###), com a trilha de títulos."""
    titulo, corpo = _tirar_frontmatter(texto)
    h1, h2, h3 = titulo, None, None
    secoes, linhas = [], []

    def fechar():
        conteudo = [l for l in linhas if l.strip()]
        if conteudo and not (h2 and _sem_acento(h2) in SECOES_IGNORADAS):
            trilha = " > ".join(t for t in (h1 or Path(rel).stem, h2, h3) if t)
            for bloco in _dividir(conteudo):
                secoes.append(Secao(rel, trilha, bloco))
        linhas.clear()

    for linha in corpo.splitlines():
        m = re.match(r"^(#{1,3})\s+(.+?)\s*$", linha)
        if not m:
            linhas.append(linha)
            continue
        fechar()
        nivel, nome = len(m.group(1)), m.group(2)
        if nivel == 1:
            h1 = h1 or nome
        elif nivel == 2:
            h2, h3 = nome, None
        else:
            h3 = nome
    fechar()
    return secoes


def carregar_secoes(base=caminhos.CONHECIMENTO):
    """Todas as seções das páginas da wiki, menos índice, log e pendências."""
    base = Path(base)
    secoes = []
    for pagina in sorted((base / "wiki").rglob("*.md")):
        rel = pagina.relative_to(base).as_posix()
        if rel not in FORA_DA_BUSCA:
            secoes += secoes_da_pagina(rel, pagina.read_text(encoding="utf-8"))
    return secoes


# ---------- Palavras (BM25) ----------

def termos(texto):
    """Palavras sem acento, sem as vazias, cortadas em 6 letras.

    O corte é um radical barato: "diretores" e "diretoria" viram "direto";
    "revalidar" e "revalidação" viram "revali". Siglas curtas ficam inteiras.
    """
    return [p[:6] for p in re.findall(r"[a-z0-9]+", _sem_acento(texto))
            if len(p) >= 2 and p not in PALAVRAS_VAZIAS]


def ranking_bm25(pergunta, secoes, k1=1.5, b=0.75):
    """Seções ordenadas por BM25. A trilha de títulos conta duas vezes (título pesa mais)."""
    docs = [termos(s.trilha) * 2 + termos(s.texto) for s in secoes]
    if not docs:
        return []
    media = sum(map(len, docs)) / len(docs)
    df = {}
    for d in docs:
        for t in set(d):
            df[t] = df.get(t, 0) + 1
    n = len(docs)
    consulta = set(termos(pergunta))
    notas = []
    for i, d in enumerate(docs):
        freq = {}
        for t in d:
            if t in consulta:
                freq[t] = freq.get(t, 0) + 1
        nota = 0.0
        for t, f in freq.items():
            idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
            nota += idf * f * (k1 + 1) / (f + k1 * (1 - b + b * len(d) / media))
        if nota > 0:
            notas.append((nota, i))
    return [i for _, i in sorted(notas, key=lambda x: (-x[0], x[1]))]


# ---------- Significado (vetores) ----------

def ler_vetores(base=caminhos.CONHECIMENTO):
    """Conteúdo de conhecimento/indice/vetores.json, ou None se ainda não foi gerado."""
    arquivo = Path(base) / ARQUIVO_VETORES
    if not arquivo.exists():
        return None
    return json.loads(arquivo.read_text(encoding="utf-8"))


def indexar(base=caminhos.CONHECIMENTO, chave=None, gerar=None, identificador=None):
    """Atualiza indice/vetores.json: gera vetor só para seção nova ou mudada e apaga as que sumiram.

    Roda no terminal depois de compilar (como o lint), nunca no site. Se o modelo mudou
    (outro nome ou outro arquivo), gera tudo de novo. Devolve {"total", "novas", "removidas", "modelo"}.
    """
    base = Path(base)
    if gerar is None:
        identificador = emb.identificador()
        gerar = lambda textos: emb.gerar(textos, "documento", chave=chave)  # noqa: E731
    secoes = carregar_secoes(base)
    antigo = ler_vetores(base) or {}
    vetores = dict(antigo.get("vetores", {})) if antigo.get("modelo") == identificador else {}
    faltando = [s for s in secoes if s.id not in vetores]
    if faltando:
        for s, v in zip(faltando, gerar([s.para_indexar for s in faltando])):
            vetores[s.id] = [round(x, 5) for x in v]
    ids = {s.id for s in secoes}
    removidas = [i for i in vetores if i not in ids]
    for i in removidas:
        del vetores[i]
    arquivo = base / ARQUIVO_VETORES
    arquivo.parent.mkdir(parents=True, exist_ok=True)
    arquivo.write_text(json.dumps({"modelo": identificador, "vetores": vetores},
                                  separators=(",", ":"), sort_keys=True), encoding="utf-8")
    return {"total": len(secoes), "novas": len(faltando), "removidas": len(removidas), "modelo": identificador}


def ranking_vetores(vetor_pergunta, secoes, vetores):
    """Índices das seções em ordem de semelhança (cosseno) com o vetor da pergunta."""
    notas = []
    for i, s in enumerate(secoes):
        v = vetores.get(s.id)
        if v:
            notas.append((sum(a * b for a, b in zip(vetor_pergunta, v)), i))
    return [i for _, i in sorted(notas, key=lambda x: (-x[0], x[1]))]


# ---------- Juntar ----------

def rrf(*rankings, k=RRF_K):
    """Reciprocal Rank Fusion: cada lista dá 1/(k + posição). Não precisa calibrar notas."""
    notas = {}
    for ranking in rankings:
        for pos, i in enumerate(ranking, 1):
            notas[i] = notas.get(i, 0.0) + 1.0 / (k + pos)
    return [i for i, _ in sorted(notas.items(), key=lambda x: (-x[1], x[0]))]


def paginas_do_ranking(ranking, secoes, k=K_PAGINAS):
    """Da lista de seções para a lista de páginas, na ordem da melhor seção de cada uma."""
    paginas = []
    for i in ranking:
        if secoes[i].pagina not in paginas:
            paginas.append(secoes[i].pagina)
        if len(paginas) == k:
            break
    return paginas


def buscar(pergunta, base=caminhos.CONHECIMENTO, chave=None, k=K_PAGINAS, modo="hibrida", vetor_pergunta=None,
           secoes=None, vetores=None):
    """Páginas mais relevantes para a pergunta.

    modo: "hibrida" (palavras + vetores), "palavras" ou "vetores".
    Devolve {"paginas", "modo", "aviso"}: "modo" é o que de fato rodou
    (sem chave, sem índice ou com falha no embedding, cai para "palavras").
    """
    secoes = secoes if secoes is not None else carregar_secoes(base)
    aviso = None
    rankings = []
    if modo in ("hibrida", "palavras"):
        rankings.append(ranking_bm25(pergunta, secoes))
    if modo in ("hibrida", "vetores"):
        try:
            if vetores is None:
                indice = ler_vetores(base)
                if not indice or not indice.get("vetores"):
                    raise ErroEmbedding(f"sem {ARQUIVO_VETORES}; rode tools/indexar.py")
                # Pergunta e seções precisam do mesmo modelo, senão a comparação não vale nada.
                atual = emb.identificador()
                if indice.get("modelo") != atual:
                    raise ErroEmbedding(f"índice feito com {indice.get('modelo')}, servidor usa {atual}; "
                                        "rode tools/indexar.py")
                vetores = indice["vetores"]
            if vetor_pergunta is None:
                vetor_pergunta = emb.gerar([pergunta], "pergunta", chave=chave)[0]
            rankings.append(ranking_vetores(vetor_pergunta, secoes, vetores))
        except ErroEmbedding as erro:
            aviso = str(erro)
            if modo == "vetores":
                return {"paginas": [], "modo": "nenhum", "aviso": aviso}
            modo = "palavras"
    paginas = paginas_do_ranking(rrf(*rankings), secoes, k)
    # Pergunta sobre quem ocupa um cargo: a página da gestão sempre entra (é curta).
    if PERGUNTA_DE_CARGO.search(pergunta) and PAGINA_GESTAO not in paginas \
            and any(s.pagina == PAGINA_GESTAO for s in secoes):
        paginas.append(PAGINA_GESTAO)
    return {"paginas": paginas, "modo": modo, "aviso": aviso}


def montar_contexto(paginas, base=caminhos.CONHECIMENTO):
    """O sumário (index.md) e as páginas escolhidas, no mesmo formato que o oráculo já usa."""
    base = Path(base)
    blocos = []
    for rel in [INDICE] + [p for p in paginas if p != INDICE]:
        arquivo = base / rel
        if arquivo.exists():
            texto = re.sub(r"^id: .*\n", "", arquivo.read_text(encoding="utf-8"), count=1, flags=re.M)
            blocos.append(f'<pagina caminho="{rel}">\n{texto}\n</pagina>')
    return "\n\n".join(blocos)
