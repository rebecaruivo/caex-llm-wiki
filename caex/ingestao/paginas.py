"""Edição do Markdown da wiki: seções, citações, frontmatter, índice, log e pendências.

Funções sobre listas de linhas. Nenhuma grava arquivo nem conhece o modelo.
"""

import hashlib
import re
from datetime import date
from pathlib import Path

from caex.ingestao.erros import ErroOperacao, ErroPii
from caex.ingestao.privacidade import contem_nome, remover_nomes

CITACAO = re.compile(r"\[fonte: ([A-Z0-9-]+)\]")

SECOES_OBRIGATORIAS = (
    "Resumo",
    "O que as fontes dizem",
    "O que ainda não sabemos",
    "Quem procurar",
    "Páginas relacionadas",
)


SECOES_COM_CITACAO = ("O que as fontes dizem", "Passo a passo")

PASTAS_POR_TIPO_PAGINA = {"processos": "processo", "decisoes": "decisao"}

ARQUIVOS_DO_CODIGO = ("wiki/index.md", "wiki/log.md", "wiki/pendencias.md")

ARQUIVO_CONTATOS = "wiki/contatos.md"

# Páginas mantidas por pessoas: uma mudança sugerida pelo ingest vira pendência, nunca edição.
ARQUIVOS_SO_HUMANOS = (ARQUIVO_CONTATOS, "wiki/gestao.md")


def hash_linha(linha):
    """Hash curto (4 hexadecimais) de uma linha exata da wiki."""
    return hashlib.sha256(linha.encode("utf-8")).hexdigest()[:4]


def normalizar_secao(secao):
    return str(secao or "").strip().removeprefix("## ").strip()


def formatar_linha(texto):
    texto = str(texto).strip()
    if not texto:
        raise ErroOperacao("operação adicionar_linha com texto vazio")
    if texto.startswith("- ") or re.match(r"^\d+\. ", texto):
        return texto
    return f"- {texto}"


def validar_citacoes(texto, fontes_validas, exigir=True):
    citadas = CITACAO.findall(texto)
    if exigir and not citadas:
        raise ErroOperacao("linha sem citação [fonte: ID]")
    desconhecidas = sorted(set(citadas) - set(fontes_validas))
    if desconhecidas:
        raise ErroOperacao(f"citação de fonte desconhecida: {', '.join(desconhecidas)}")
    return citadas


def _strings_de(valor):
    if isinstance(valor, str):
        return [valor]
    if isinstance(valor, list):
        textos = []
        for item in valor:
            textos.extend(_strings_de(item))
        return textos
    if isinstance(valor, dict):
        textos = []
        for item in valor.values():
            textos.extend(_strings_de(item))
        return textos
    return []


def _textos_gerados(dados):
    """Textos da proposta que virarão páginas, índice, log ou pendências."""
    textos = []
    for campo in ("fatos_novos", "mudancas"):
        for item in dados.get(campo, []):
            if isinstance(item, dict):
                textos.append(str(item.get("texto", "")))
    for item in dados.get("lacunas", []):
        if isinstance(item, dict):
            textos.append(str(item.get("texto", "")))
    for item in dados.get("contradicoes", []):
        if isinstance(item, dict):
            textos.append(str(item.get("resumo", "")))
    for operacao in dados.get("operacoes", []):
        if not isinstance(operacao, dict):
            continue
        if "texto" in operacao:
            textos.append(str(operacao.get("texto", "")))
        if operacao.get("tipo") == "criar_pagina":
            textos.extend(_strings_de(operacao.get("secoes") or {}))
    return textos


def validar_textos_gerados(dados, nomes):
    if not nomes:
        return
    for texto in _textos_gerados(dados):
        if contem_nome(texto, nomes):
            raise ErroPii("nome de pessoa em texto gerado")


def _indice_da_secao(linhas, secao):
    alvo = f"## {secao}"
    for indice, linha in enumerate(linhas):
        if linha.strip() == alvo:
            return indice
    raise ErroOperacao(f"seção não encontrada: {secao!r}")


def secao_da_linha(linhas, numero):
    for indice in range(min(numero, len(linhas)) - 1, -1, -1):
        if linhas[indice].startswith("## "):
            return normalizar_secao(linhas[indice])
    return ""


def inserir_na_secao(linhas, secao, nova_linha):
    inicio = _indice_da_secao(linhas, secao)
    fim = len(linhas)
    for indice in range(inicio + 1, len(linhas)):
        if linhas[indice].startswith("## "):
            fim = indice
            break
    posicao = fim
    while posicao > inicio + 1 and linhas[posicao - 1].strip() == "":
        posicao -= 1
    linhas.insert(posicao, nova_linha)
    if posicao + 1 < len(linhas) and linhas[posicao + 1].startswith("## "):
        linhas.insert(posicao + 1, "")


def substituir_secao(linhas, secao, novas_linhas):
    inicio = _indice_da_secao(linhas, secao)
    fim = len(linhas)
    for indice in range(inicio + 1, len(linhas)):
        if linhas[indice].startswith("## "):
            fim = indice
            break
    novas = [""] + list(novas_linhas)
    if fim < len(linhas):
        novas.append("")
    linhas[inicio + 1 : fim] = novas


def sincronizar_fontes(linhas):
    """Acrescenta ao frontmatter todo ID citado no corpo."""
    if not linhas or linhas[0].strip() != "---":
        return
    try:
        fim = linhas.index("---", 1)
    except ValueError:
        return
    citadas = set(CITACAO.findall("\n".join(linhas[fim + 1 :])))
    for indice in range(1, fim):
        casamento = re.match(r"^fontes:\s*\[(.*)\]\s*$", linhas[indice])
        if not casamento:
            continue
        atuais = [item.strip() for item in casamento.group(1).split(",") if item.strip()]
        novas = sorted(citadas - set(atuais))
        if novas:
            linhas[indice] = "fontes: [" + ", ".join(atuais + novas) + "]"
        return


def _definir_campo(linhas, campo, valor):
    if not linhas or linhas[0].strip() != "---":
        return
    try:
        fim = linhas.index("---", 1)
    except ValueError:
        return
    for indice in range(1, fim):
        if re.match(rf"^{re.escape(campo)}:", linhas[indice]):
            linhas[indice] = f"{campo}: {valor}"
            return
    linhas.insert(fim, f"{campo}: {valor}")


def atualizar_frontmatter_tocado(linhas, data_documento):
    """Volta a página tocada a rascunho e atualiza a data, mantendo confiança."""
    if not linhas or linhas[0].strip() != "---":
        return
    _definir_campo(linhas, "status", "rascunho")
    _definir_campo(linhas, "validado_por", "null")
    _definir_campo(linhas, "validado_em", "null")
    if not data_documento:
        return
    try:
        nova = date.fromisoformat(str(data_documento))
    except ValueError:
        return
    atual = None
    try:
        fim = linhas.index("---", 1)
    except ValueError:
        return
    for indice in range(1, fim):
        casamento = re.match(r"^atualizado_em:\s*(\S+)", linhas[indice])
        if casamento:
            try:
                atual = date.fromisoformat(casamento.group(1))
            except ValueError:
                atual = None
            break
    if atual is None or nova > atual:
        _definir_campo(linhas, "atualizado_em", nova.isoformat())


def caminho_da_pagina(base, pagina):
    if not isinstance(pagina, str) or not pagina.strip():
        raise ErroOperacao("operação sem 'pagina'")
    relativo = Path(pagina)
    if relativo.is_absolute() or ".." in relativo.parts:
        raise ErroOperacao(f"caminho de página inválido: {pagina!r}")
    alvo = (Path(base) / relativo).resolve()
    wiki = (Path(base) / "wiki").resolve()
    if not alvo.is_relative_to(wiki):
        raise ErroOperacao(f"página fora da wiki: {pagina!r}")
    if not alvo.is_file():
        raise ErroOperacao(f"página não encontrada: {pagina!r}")
    return alvo


def caminho_novo(base, caminho):
    if not isinstance(caminho, str) or not caminho.strip():
        raise ErroOperacao("criar_pagina sem 'caminho'")
    relativo = Path(caminho)
    if relativo.is_absolute() or ".." in relativo.parts or relativo.suffix != ".md":
        raise ErroOperacao(f"caminho de página nova inválido: {caminho!r}")
    partes = relativo.parts
    if (
        len(partes) != 3
        or partes[0] != "wiki"
        or partes[1] not in PASTAS_POR_TIPO_PAGINA
    ):
        raise ErroOperacao(
            "página nova só pode ficar em wiki/processos ou wiki/decisoes"
        )
    alvo = (Path(base) / relativo).resolve()
    wiki = (Path(base) / "wiki").resolve()
    if not alvo.is_relative_to(wiki):
        raise ErroOperacao(f"página fora da wiki: {caminho!r}")
    if alvo.exists():
        raise ErroOperacao(f"página nova já existe: {caminho!r}")
    return relativo.as_posix(), alvo


def limpar_titulo(titulo, nomes):
    titulo = str(titulo or "").strip()
    if not titulo:
        raise ErroOperacao("criar_pagina sem 'titulo'")
    titulo = remover_nomes(titulo, nomes)
    titulo = re.sub(r"\s+", " ", titulo).strip()
    if not titulo:
        raise ErroOperacao("título da página nova ficou vazio")
    return titulo


def secoes_como_dict(secoes):
    """Aceita as seções da página nova como lista ou como objeto.

    O esquema do Gemini usa uma lista `[{"secao": ..., "linhas": [...]}]`,
    porque nomes de seção com espaço e acento não cabem bem como chaves do
    esquema. O formato antigo, um objeto `{"Resumo": [...]}`, continua aceito.
    """
    if secoes is None:
        return {}
    if isinstance(secoes, dict):
        return secoes
    if not isinstance(secoes, list):
        raise ErroOperacao("'secoes' da página nova precisa ser uma lista de seções")
    resultado = {}
    for item in secoes:
        if not isinstance(item, dict) or not isinstance(item.get("secao"), str):
            raise ErroOperacao("cada seção da página nova precisa de 'secao' e 'linhas'")
        nome = item["secao"]
        if nome in resultado:
            raise ErroOperacao(f"seção repetida na página nova: {nome!r}")
        resultado[nome] = item.get("linhas") or []
    return resultado


def linhas_de_conteudo(valor, formatar=True):
    if isinstance(valor, str):
        itens = [valor]
    elif isinstance(valor, list):
        itens = valor
    else:
        raise ErroOperacao("conteúdo de seção precisa ser texto ou lista de textos")
    linhas = []
    for item in itens:
        if not isinstance(item, str):
            raise ErroOperacao("conteúdo de seção precisa conter apenas textos")
        for pedaco in item.splitlines():
            pedaco = pedaco.strip()
            if not pedaco:
                continue
            linhas.append(formatar_linha(pedaco) if formatar else pedaco)
    return linhas


def proximo_id_pendencia(linhas):
    maior = 0
    for linha in linhas:
        for achado in re.findall(r"\bP-(\d+)\b", linha):
            maior = max(maior, int(achado))
    return maior + 1


def linha_pendencia(identificador, resumo, fontes):
    resumo = " ".join(str(resumo).split()).replace("|", "/")
    citacoes = " ".join(f"[fonte: {fonte}]" for fonte in fontes)
    return (
        f"| {identificador} | {resumo} {citacoes} | "
        "Gerado pelo ingest; revisar a fonte. | Gestão |"
    )


def inserir_linha_tabela(linhas, nova_linha):
    indices = [i for i, linha in enumerate(linhas) if linha.lstrip().startswith("|")]
    if indices:
        linhas.insert(max(indices) + 1, nova_linha)
        return
    posicao = 1
    while posicao < len(linhas) and not linhas[posicao].startswith("## "):
        posicao += 1
    linhas[posicao:posicao] = [
        "",
        "| ID | Problema | Tratamento atual | Quem resolve |",
        "|---|---|---|---|",
        nova_linha,
        "",
    ]


def adicionar_ao_indice(linhas, caminho_relativo, titulo):
    if f"({caminho_relativo})" in "\n".join(linhas):
        return
    pasta = Path(caminho_relativo).parts[0]
    secao = "## Processos" if pasta == "processos" else "## Decisões"
    try:
        inicio = _indice_da_secao(linhas, secao.removeprefix("## "))
    except ErroOperacao:
        linhas.extend(["", secao, ""])
        inicio = len(linhas) - 2
    fim = len(linhas)
    for indice in range(inicio + 1, len(linhas)):
        if linhas[indice].startswith("## "):
            fim = indice
            break
    posicao = fim
    while posicao > inicio + 1 and linhas[posicao - 1].strip() == "":
        posicao -= 1
    linhas.insert(posicao, f"- [{titulo}]({caminho_relativo})")
    if posicao + 1 < len(linhas) and linhas[posicao + 1].startswith("## "):
        linhas.insert(posicao + 1, "")


def adicionar_log(linhas, data_documento, source_id, operacoes, novas, contradicoes):
    if linhas and linhas[-1].strip():
        linhas.append("")
    data = data_documento or "data desconhecida"
    linhas.append(f"## {data}: ingestão de {source_id}")
    linhas.append("")
    linhas.append(f"- Operações aplicadas: {operacoes}.")
    if novas:
        linhas.append(f"- Páginas novas: {novas}.")
    if contradicoes:
        linhas.append(f"- Contradições registradas: {contradicoes}.")


def fontes_da_operacao(operacao, source_id, fontes_validas):
    citadas = CITACAO.findall(str(operacao.get("texto", "")))
    if citadas:
        desconhecidas = set(citadas) - set(fontes_validas)
        if desconhecidas:
            raise ErroOperacao(
                "operação em contatos cita fonte desconhecida: "
                + ", ".join(sorted(desconhecidas))
            )
        return sorted(set(citadas))
    if source_id and source_id in fontes_validas:
        return [source_id]
    raise ErroOperacao("operação em contatos sem fonte para a pendência")


def validar_contradicoes(contradicoes, fontes_validas):
    itens = []
    if contradicoes is None:
        return itens
    if not isinstance(contradicoes, list):
        raise ErroOperacao("'contradicoes' precisa ser uma lista")
    for contradicao in contradicoes:
        if not isinstance(contradicao, dict):
            raise ErroOperacao("contradição precisa ser um objeto JSON")
        resumo = str(contradicao.get("resumo") or "").strip()
        if not resumo:
            raise ErroOperacao("contradição sem resumo")
        fontes = contradicao.get("fontes")
        if not isinstance(fontes, list) or not fontes:
            raise ErroOperacao("contradição sem linha P-xx: falta a fonte")
        for fonte_id in fontes:
            if not isinstance(fonte_id, str) or fonte_id not in fontes_validas:
                raise ErroOperacao(
                    f"contradição cita fonte desconhecida: {fonte_id!r}"
                )
        itens.append({"resumo": resumo, "fontes": sorted(set(fontes))})
    return itens


def posicao_sugerida(linhas, linha, hash_referencia):
    """Linha depois da qual inserir, ou None para ir ao fim da seção.

    Usa a sugestão só quando ela é coerente: número válido e hash da própria
    linha (ou hash inventado, que não carrega informação, como em
    `conferir_hash`). Qualquer outra coisa descarta a sugestão.
    """
    if linha is None:
        return None
    if isinstance(linha, str):
        texto = linha.strip().lstrip("Ll")
        linha = int(texto) if texto.isdigit() else None
    if isinstance(linha, bool) or not isinstance(linha, int):
        return None
    if not (1 <= linha <= len(linhas)):
        return None
    if not isinstance(hash_referencia, str) or not hash_referencia:
        return None
    try:
        conferir_hash(linhas, linha, hash_referencia)
    except ErroOperacao:
        return None
    return linha


def conferir_hash(linhas, linha, hash_referencia):
    """Confere se `linha` e `hash` apontam para o mesmo lugar.

    Dentro de uma compilação a wiki não muda, então o hash só protege contra
    o modelo apontar a linha errada. Se o hash é de outra linha, número e hash
    discordam e a operação é recusada. Se o hash não existe em linha nenhuma,
    o modelo o inventou: ele não carrega informação, e vale o número.
    """
    if hash_linha(linhas[linha - 1]) == hash_referencia:
        return
    outras = [
        numero
        for numero, texto in enumerate(linhas, 1)
        if hash_linha(texto) == hash_referencia
    ]
    if outras:
        raise ErroOperacao(
            f"linha {linha} e hash {hash_referencia} apontam para linhas diferentes "
            f"(o hash é da linha {outras[0]}; o da linha {linha} é "
            f"{hash_linha(linhas[linha - 1])})"
        )


def resolver_linha(linhas, linha, hash_referencia):
    """Número da linha referenciada, tolerante ao formato que o modelo vê.

    O contexto mostra `L12 [hash=2a71]`, então o modelo às vezes manda `"L12"`
    ou só o hash. Aceita `12`, `"12"` e `"L12"`; sem número, procura a linha
    pelo hash e só aceita se ele for único na página. O hash continua sendo
    conferido depois por quem chama.
    """
    if isinstance(linha, str):
        texto = linha.strip()
        if texto[:1] in ("L", "l"):
            texto = texto[1:]
        linha = int(texto) if texto.isdigit() else linha
    if isinstance(linha, bool):
        raise ErroOperacao("'linha' precisa ser um inteiro")
    if isinstance(linha, int):
        return linha
    if linha is None and isinstance(hash_referencia, str) and hash_referencia:
        achadas = [
            numero
            for numero, texto in enumerate(linhas, 1)
            if hash_linha(texto) == hash_referencia
        ]
        if len(achadas) == 1:
            return achadas[0]
        if len(achadas) > 1:
            raise ErroOperacao(
                f"hash {hash_referencia} aparece em mais de uma linha; informe 'linha'"
            )
        raise ErroOperacao(f"nenhuma linha com hash {hash_referencia}; copie 'linha' e 'hash' do texto atual")
    raise ErroOperacao("'linha' precisa ser um inteiro")
