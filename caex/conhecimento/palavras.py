"""Busca por palavras nas páginas da wiki, sem modelo.

Usada pelo compilador em lote (para mandar só as páginas relacionadas) e pelo chat
quando não há modelo disponível (para indicar páginas em vez de dar erro).
"""
import re
import unicodedata
from pathlib import Path

FORA_DA_BUSCA = {"wiki/index.md", "wiki/log.md", "wiki/pendencias.md"}
PALAVRAS_VAZIAS = set("""
para pela pelo pelas pelos como mais entre sobre quando onde quem qual quais cada todo toda todos todas
este esta estes estas esse essa esses essas aquele aquela isso isto ainda também tambem foram sendo será sera
deve devem pode podem fica ficam após apos antes depois seus suas nossa nosso dele dela eles elas
desde porque muito muita muitos muitas outro outra outros outras mesmo mesma assim então entao
existe existem sabe saber alguem alguém preciso precisa fazer tenho temos
""".split())


def _singular(p):
    """Plural simples para o singular ("assembleias" → "assembleia"), para as duas formas casarem."""
    if p.endswith("oes") and len(p) > 6:
        return p[:-3] + "ao"
    if p.endswith("s") and len(p) > 5 and not p.endswith("ss"):
        return p[:-1]
    return p


def palavras(texto):
    """Palavras de 5 letras ou mais, sem acento, no singular e sem as muito comuns."""
    sem_acento = unicodedata.normalize("NFKD", texto.lower()).encode("ascii", "ignore").decode("ascii")
    return {_singular(p) for p in re.findall(r"[a-z]{5,}", sem_acento) if p not in PALAVRAS_VAZIAS}


def semelhanca(a, b):
    """Palavras em comum divididas pela média geométrica dos tamanhos: página longa não ganha só por ser longa."""
    if not a or not b:
        return 0.0
    return len(a & b) / (len(a) * len(b)) ** 0.5


def titulo_da_pagina(texto, padrao):
    """Campo titulo do frontmatter, ou `padrao` se a página não tiver."""
    m = re.search(r"^titulo:\s*(.+)$", texto, re.M)
    return m.group(1).strip() if m else padrao


def paginas_relacionadas(base, texto, k=6, fora=FORA_DA_BUSCA):
    """As k páginas com mais palavras em comum com o texto. Palavra no título vale 3."""
    alvo = palavras(texto)
    pontos = []
    for pagina in sorted((Path(base) / "wiki").rglob("*.md")):
        rel = pagina.relative_to(base).as_posix()
        if rel in fora:
            continue
        conteudo = pagina.read_text(encoding="utf-8")
        nota = len(alvo & palavras(conteudo)) + 2 * len(alvo & palavras(titulo_da_pagina(conteudo, "")))
        if nota:
            pontos.append((nota, rel))
    return [rel for _, rel in sorted(pontos, key=lambda x: (-x[0], x[1]))[:k]]
