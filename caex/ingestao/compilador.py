"""Compilador: transforma uma fonte em operações nas páginas da wiki e aplica com guardrails.

O modelo propõe as operações em JSON; o código valida citação, autoridade, nomes e seções,
aplica numa cópia em memória, roda o lint e só então grava. Se algo falhar, a wiki volta como estava.
"""
import hashlib
import re
from datetime import date
from pathlib import Path

from caex.comum import caminhos
from caex.ingestao.config import AUTORIDADE_POR_TIPO, MAX_TENTATIVAS
from caex.ingestao.erros import ErroApi, ErroCompilacao, ErroLint, ErroOperacao, ErroPii, ErroResposta
from caex.ingestao.gemini import ler_json_da_resposta
from caex.ingestao.manifesto import AUTORIDADE, carregar_manifesto, fontes_validas_para_compilar, gerar_source_id, validar_fonte
from caex.ingestao.privacidade import contem_nome, remover_nomes


CITACAO = re.compile(r"\[fonte: ([A-Z0-9-]+)\]")


FONTES_VALIDAS_PLACEHOLDER = "{{fontes_validas}}"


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


TIPOS_OPERACAO = (
    "adicionar_linha",
    "marcar_substituida",
    "atualizar_resumo",
    "criar_pagina",
)


# Contrato JSON pedido ao Gemini em modo estruturado.
def _formato_operacao(tipo, campos, obrigatorios):
    """Formato JSON de um tipo de operação, na ordem em que deve ser gerado."""
    return {
        "type": "OBJECT",
        "properties": {"tipo": {"type": "STRING", "enum": [tipo]}, **campos},
        "required": ["tipo", *obrigatorios],
        "propertyOrdering": ["tipo", *campos],
    }


ESQUEMA_RESPOSTA = {
    "type": "OBJECT",
    "properties": {
        "fatos_novos": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {"texto": {"type": "STRING"}, "fonte": {"type": "STRING"}},
                "required": ["texto", "fonte"],
            },
        },
        "mudancas": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {"texto": {"type": "STRING"}, "fonte": {"type": "STRING"}},
                "required": ["texto", "fonte"],
            },
        },
        "contradicoes": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "pagina": {"type": "STRING"},
                    "linha": {"type": "INTEGER"},
                    "resumo": {"type": "STRING"},
                    "fontes": {"type": "ARRAY", "items": {"type": "STRING"}},
                },
                "required": ["pagina", "resumo", "fontes"],
            },
        },
        "lacunas": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {"texto": {"type": "STRING"}},
                "required": ["texto"],
            },
        },
        "operacoes": {
            "type": "ARRAY",
            # Um formato por tipo de operação, cada um com seus campos
            # obrigatórios. Com um formato único e tudo opcional, o modelo
            # misturava campos de tipos diferentes e chegava a entrar em loop.
            # Em modo estruturado o Gemini só devolve campos declarados aqui;
            # `tests/test_esquema_compilador.py` confere que todo campo lido
            # por `aplicar_operacoes` está em algum formato.
            "items": {"anyOf": [
                _formato_operacao(
                    "adicionar_linha",
                    {
                        "pagina": {"type": "STRING"},
                        "secao": {"type": "STRING"},
                        "texto": {"type": "STRING"},
                        "linha": {"type": "INTEGER"},
                        "hash": {"type": "STRING"},
                    },
                    ["pagina", "secao", "texto"],
                ),
                _formato_operacao(
                    "marcar_substituida",
                    {
                        "pagina": {"type": "STRING"},
                        "linha": {"type": "INTEGER"},
                        "hash": {"type": "STRING"},
                        "nova_fonte": {"type": "STRING"},
                        "data": {"type": "STRING"},
                    },
                    ["pagina", "linha", "hash"],
                ),
                _formato_operacao(
                    "atualizar_resumo",
                    {"pagina": {"type": "STRING"}, "texto": {"type": "STRING"}},
                    ["pagina", "texto"],
                ),
                _formato_operacao(
                    "criar_pagina",
                    {
                        "caminho": {"type": "STRING"},
                        "tipo_pagina": {"type": "STRING", "enum": ["processo", "decisao"]},
                        "titulo": {"type": "STRING"},
                        "secoes": {
                            "type": "ARRAY",
                            "items": {
                                "type": "OBJECT",
                                "properties": {
                                    "secao": {"type": "STRING"},
                                    "linhas": {"type": "ARRAY", "items": {"type": "STRING"}},
                                },
                                "required": ["secao", "linhas"],
                                "propertyOrdering": ["secao", "linhas"],
                            },
                        },
                    },
                    ["caminho", "tipo_pagina", "titulo", "secoes"],
                ),
            ]},
        },
    },
    "required": ["operacoes"],
    # O modelo pensa na ordem em que gera: fatos, mudanças e contradições
    # vêm antes das operações, para a decisão "é contradição?" acontecer
    # antes de ele escrever um adicionar_linha (eval I06).
    "propertyOrdering": ["fatos_novos", "mudancas", "contradicoes", "lacunas", "operacoes"],
}


def hash_linha(linha):
    """Hash curto (4 hexadecimais) de uma linha exata da wiki."""
    return hashlib.sha256(linha.encode("utf-8")).hexdigest()[:4]


def montar_contexto_numerado(base):
    """Monta a wiki como blocos `<pagina>` com linhas numeradas e hash."""
    base = Path(base)
    partes = []
    for pagina in sorted((base / "wiki").rglob("*.md")):
        relativo = pagina.relative_to(base).as_posix()
        partes.append(f'<pagina caminho="{relativo}">')
        for numero, linha in enumerate(pagina.read_text(encoding="utf-8").splitlines(), 1):
            partes.append(f"L{numero} [hash={hash_linha(linha)}] {linha}")
        partes.append("</pagina>")
    return "\n".join(partes)


def montar_prompt_compilador(fonte, source_id, contexto, fontes_validas, erros=None):
    """Preenche o prompt do compilador sem reinterpretar o texto da fonte."""
    template = caminhos.prompt("compilador")
    valores = {
        "{{fonte_id}}": source_id,
        "{{fonte_tipo}}": fonte["tipo"],
        "{{fonte_titulo}}": fonte["titulo"],
        "{{fonte_data}}": fonte["data"],
        "{{contexto_wiki}}": contexto,
        FONTES_VALIDAS_PLACEHOLDER: ", ".join(sorted(fontes_validas)),
    }
    for marcador, valor in valores.items():
        template = template.replace(marcador, valor)
    prompt = template.replace("{{fonte_texto}}", fonte["texto"])
    if erros:
        bloco = "\n".join(f"- {erro}" for erro in erros)
        prompt += (
            "\n\n## Erros da tentativa anterior\n\n"
            f"{bloco}\n\n"
            "Corrija todos os erros e responda de novo, apenas com o JSON."
        )
    return prompt


def _normalizar_secao(secao):
    return str(secao or "").strip().removeprefix("## ").strip()


def _formatar_linha(texto):
    texto = str(texto).strip()
    if not texto:
        raise ErroOperacao("operação adicionar_linha com texto vazio")
    if texto.startswith("- ") or re.match(r"^\d+\. ", texto):
        return texto
    return f"- {texto}"


def _validar_citacoes(texto, fontes_validas, exigir=True):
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


def _validar_textos_gerados(dados, nomes):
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


def _secao_da_linha(linhas, numero):
    for indice in range(min(numero, len(linhas)) - 1, -1, -1):
        if linhas[indice].startswith("## "):
            return _normalizar_secao(linhas[indice])
    return ""


def _inserir_na_secao(linhas, secao, nova_linha):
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


def _substituir_secao(linhas, secao, novas_linhas):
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


def _sincronizar_fontes(linhas):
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


def _atualizar_frontmatter_tocado(linhas, data_documento):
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


def _caminho_da_pagina(base, pagina):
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


def _caminho_novo(base, caminho):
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


def _limpar_titulo(titulo, nomes):
    titulo = str(titulo or "").strip()
    if not titulo:
        raise ErroOperacao("criar_pagina sem 'titulo'")
    titulo = remover_nomes(titulo, nomes)
    titulo = re.sub(r"\s+", " ", titulo).strip()
    if not titulo:
        raise ErroOperacao("título da página nova ficou vazio")
    return titulo


def _secoes_como_dict(secoes):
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


def _linhas_de_conteudo(valor, formatar=True):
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
            linhas.append(_formatar_linha(pedaco) if formatar else pedaco)
    return linhas


def _proximo_id_pendencia(linhas):
    maior = 0
    for linha in linhas:
        for achado in re.findall(r"\bP-(\d+)\b", linha):
            maior = max(maior, int(achado))
    return maior + 1


def _linha_pendencia(identificador, resumo, fontes):
    resumo = " ".join(str(resumo).split()).replace("|", "/")
    citacoes = " ".join(f"[fonte: {fonte}]" for fonte in fontes)
    return (
        f"| {identificador} | {resumo} {citacoes} | "
        "Gerado pelo ingest; revisar a fonte. | Gestão |"
    )


def _inserir_linha_tabela(linhas, nova_linha):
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


def _adicionar_ao_indice(linhas, caminho_relativo, titulo):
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


def _adicionar_log(linhas, data_documento, source_id, operacoes, novas, contradicoes):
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


def _fontes_da_operacao(operacao, source_id, fontes_validas):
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


def _validar_contradicoes(contradicoes, fontes_validas):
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


def copiar_wiki(base):
    """Cópia em memória de todas as páginas, para desfazer se a compilação falhar."""
    wiki = Path(base) / "wiki"
    return {
        pagina.relative_to(wiki).as_posix(): pagina.read_text(encoding="utf-8")
        for pagina in wiki.rglob("*.md")
    }


def restaurar_wiki(base, snapshot):
    """Volta a wiki ao estado de `copiar_wiki`: regrava as páginas e apaga as criadas depois."""
    wiki = Path(base) / "wiki"
    atuais = {pagina.relative_to(wiki).as_posix() for pagina in wiki.rglob("*.md")}
    for relativo in sorted(atuais - set(snapshot)):
        (wiki / relativo).unlink()
    for relativo, texto in snapshot.items():
        destino = wiki / relativo
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_text(texto, encoding="utf-8")


def normalizar_lint(resultado):
    """Resultado do lint num formato só (dicionário com erros e avisos), aceitando o antigo em lista."""
    if isinstance(resultado, dict):
        return {
            "erros": list(resultado.get("erros", []) or []),
            "avisos": list(resultado.get("avisos", []) or []),
        }
    return {"erros": list(resultado or []), "avisos": []}


def erros_de_lint(resultado, source_id):
    """Erros do lint como texto, com o ID da fonte que está sendo compilada."""
    itens = resultado.get("erros", []) if isinstance(resultado, dict) else resultado
    erros = []
    for erro in itens or []:
        if isinstance(erro, dict):
            problema = erro.get("problema")
            detalhe = str(erro.get("detalhe", ""))
            if problema == "Fonte desconhecida" and source_id and source_id in detalhe:
                continue
            pagina = erro.get("pagina", "?")
            mensagem = erro.get("mensagem") or detalhe or problema or "erro de lint"
            erros.append(f"{pagina}: {mensagem}")
        else:
            erros.append(str(erro))
    return erros


def _erros_lint(base, source_id, lint=None):
    if lint is None:
        from caex.conhecimento.lint import revisar

        lint = revisar
    return erros_de_lint(normalizar_lint(lint(base)), source_id)


def _validar_proposta(dados):
    if not isinstance(dados, dict):
        raise ErroResposta("resposta do modelo precisa ser um objeto JSON")
    for campo in ("fatos_novos", "mudancas", "contradicoes", "lacunas", "operacoes"):
        valor = dados.setdefault(campo, [])
        if not isinstance(valor, list):
            raise ErroResposta(f"'{campo}' precisa ser uma lista")
    for operacao in dados["operacoes"]:
        if not isinstance(operacao, dict):
            raise ErroResposta("operação precisa ser um objeto JSON")
        if operacao.get("tipo") not in TIPOS_OPERACAO:
            raise ErroOperacao(f"operação não suportada: {operacao.get('tipo')!r}")
    for contradicao in dados["contradicoes"]:
        if not isinstance(contradicao, dict):
            raise ErroResposta("contradição precisa ser um objeto JSON")
    return dados


def _posicao_sugerida(linhas, linha, hash_referencia):
    """Linha depois da qual inserir, ou None para ir ao fim da seção.

    Usa a sugestão só quando ela é coerente: número válido e hash da própria
    linha (ou hash inventado, que não carrega informação, como em
    `_conferir_hash`). Qualquer outra coisa descarta a sugestão.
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
        _conferir_hash(linhas, linha, hash_referencia)
    except ErroOperacao:
        return None
    return linha


def _conferir_hash(linhas, linha, hash_referencia):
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


def _resolver_linha(linhas, linha, hash_referencia):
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


def exigir_linha_nova_nas_substituicoes(operacoes, source_id):
    """Toda página com `marcar_substituida` recebe também a linha que substitui.

    Sem isto o modelo marcava uma linha como "substituída por [fonte: X]" e
    não escrevia o que X trouxe: a data nova ficava só no resumo, sem
    citação (eval I14). A linha nova precisa citar a fonte em compilação.
    """
    if not source_id:
        return
    citacao = f"[fonte: {source_id}]"
    com_linha_nova = {
        Path(str(operacao.get("pagina"))).as_posix()
        for operacao in operacoes
        if isinstance(operacao, dict)
        and operacao.get("tipo") == "adicionar_linha"
        and citacao in str(operacao.get("texto", ""))
    }
    for operacao in operacoes:
        if isinstance(operacao, dict) and operacao.get("tipo") == "marcar_substituida":
            pagina = Path(str(operacao.get("pagina"))).as_posix()
            if pagina not in com_linha_nova:
                raise ErroOperacao(
                    f"marcar_substituida em {pagina} sem a linha nova: adicione com "
                    f"adicionar_linha, em 'O que as fontes dizem' da mesma página, "
                    f"o que a fonte nova diz, citando {citacao}"
                )


def aplicar_operacoes(
    base,
    operacoes,
    fontes_validas,
    *,
    manifesto=None,
    fonte=None,
    source_id=None,
    data_documento=None,
    nomes=None,
    contradicoes=None,
):
    """Aplica a proposta inteira de forma atômica: valida tudo antes de gravar.

    Aceita `adicionar_linha`, `marcar_substituida`, `atualizar_resumo` e
    `criar_pagina`, além das contradições que viram linhas `P-xx`. O código
    escreve `index.md`, `log.md` e `pendencias.md`; o modelo nunca os edita.
    """
    if not isinstance(operacoes, list):
        raise ErroOperacao("'operacoes' precisa ser uma lista")

    base = Path(base).resolve()
    if manifesto is None:
        manifesto = carregar_manifesto(base)
    mapa = {item["id"]: item for item in manifesto.get("fontes", [])}
    nomes = list(nomes or [])
    tipo_origem = (fonte or {}).get("tipo")
    if tipo_origem is None and source_id in mapa:
        tipo_origem = mapa[source_id].get("tipo")
    # A regra "relato não cria página" é sobre a autoridade, não sobre o tipo.
    # O tipo `outro` tem autoridade `relato`; comparar o tipo com "relato"
    # nunca dava verdadeiro, e um relato conseguia criar página (eval I11).
    autoridade_origem = AUTORIDADE_POR_TIPO.get(tipo_origem, tipo_origem)
    if not (fonte or {}).get("tipo") and source_id in mapa:
        autoridade_origem = mapa[source_id].get("autoridade") or autoridade_origem
    data_documento = data_documento or (fonte or {}).get("data")
    if data_documento is None and source_id and source_id in mapa:
        data_documento = mapa[source_id].get("data")

    paginas = {}
    alteradas = []
    novas = {}
    novos_titulos = []
    aplicadas = []
    substituicoes = 0
    pendencias_novas = []
    paginas_com_marcar = set()
    pendencias_contato = 0

    def info_fonte(fonte_id):
        if fonte_id in mapa:
            return mapa[fonte_id]
        if fonte is not None and fonte_id == source_id:
            return {
                "id": fonte_id,
                "autoridade": AUTORIDADE_POR_TIPO.get(fonte["tipo"]),
                "data": fonte["data"],
            }
        return None

    def carregar(caminho):
        if caminho not in paginas:
            paginas[caminho] = caminho.read_text(encoding="utf-8").splitlines()
        return paginas[caminho]

    def marcar_alterada(caminho):
        if caminho not in alteradas:
            alteradas.append(caminho)

    for operacao in operacoes:
        if isinstance(operacao, dict) and operacao.get("tipo") == "marcar_substituida":
            referencia_pagina = operacao.get("pagina")
            if isinstance(referencia_pagina, str):
                paginas_com_marcar.add(Path(referencia_pagina).as_posix())

    for operacao in operacoes:
        if not isinstance(operacao, dict):
            raise ErroOperacao("operação precisa ser um objeto JSON")
        tipo = operacao.get("tipo")
        if tipo not in TIPOS_OPERACAO:
            raise ErroOperacao(f"operação não suportada: {tipo!r}")
        _validar_textos_gerados({"operacoes": [operacao]}, nomes)

        pagina_ref = operacao.get("pagina")
        if (
            tipo in ("adicionar_linha", "marcar_substituida", "atualizar_resumo")
            and isinstance(pagina_ref, str)
            and Path(pagina_ref).as_posix() in ARQUIVOS_SO_HUMANOS
        ):
            pendencias_novas.append(
                {
                    "resumo": f"Mudança em {Path(pagina_ref).name} sugerida pelo ingest; revisar manualmente.",
                    "fontes": _fontes_da_operacao(operacao, source_id, fontes_validas),
                }
            )
            pendencias_contato += 1
            continue

        if tipo == "criar_pagina":
            if autoridade_origem == "relato":
                raise ErroOperacao("fonte relato não pode criar página")
            caminho_relativo, alvo = _caminho_novo(base, operacao.get("caminho"))
            pasta = Path(caminho_relativo).parts[1]
            if operacao.get("tipo_pagina") != PASTAS_POR_TIPO_PAGINA[pasta]:
                raise ErroOperacao(
                    "tipo_pagina precisa bater com a pasta da página nova"
                )
            titulo = _limpar_titulo(operacao.get("titulo"), nomes)
            secoes = _secoes_como_dict(operacao.get("secoes"))
            conteudo = {}
            for chave, valor in secoes.items():
                nome_secao = _normalizar_secao(chave)
                if nome_secao == "Passo a passo" and pasta != "processos":
                    raise ErroOperacao(
                        "página de decisão não aceita 'Passo a passo'"
                    )
                if nome_secao not in SECOES_OBRIGATORIAS and nome_secao != "Passo a passo":
                    raise ErroOperacao(f"seção desconhecida na página nova: {nome_secao!r}")
                linhas_secao = _linhas_de_conteudo(
                    valor, formatar=nome_secao != "Resumo"
                )
                for linha_secao in linhas_secao:
                    _validar_citacoes(
                        linha_secao,
                        fontes_validas,
                        exigir=nome_secao in SECOES_COM_CITACAO,
                    )
                conteudo[nome_secao] = linhas_secao

            ordem = list(SECOES_OBRIGATORIAS)
            if pasta == "processos":
                ordem.insert(2, "Passo a passo")
            corpo = []
            for nome_secao in ordem:
                corpo.append(f"## {nome_secao}")
                corpo.extend(conteudo.get(nome_secao, []))
                corpo.append("")
            citadas = sorted(set(CITACAO.findall("\n".join(corpo))))
            if not data_documento:
                raise ErroOperacao("criar_pagina exige a data do documento")
            identificador = alvo.stem
            novas[alvo] = "\n".join(
                [
                    "---",
                    f"id: {identificador}",
                    f"titulo: {titulo}",
                    f"tipo: {PASTAS_POR_TIPO_PAGINA[pasta]}",
                    "status: rascunho",
                    "confianca: baixa",
                    "fontes: [" + ", ".join(citadas) + "]",
                    f"atualizado_em: {data_documento}",
                    "validado_por: null",
                    "validado_em: null",
                    "---",
                    "",
                    f"# {titulo}",
                    "",
                    *corpo,
                ]
            )
            novos_titulos.append((caminho_relativo, titulo))
            aplicadas.append(
                {"pagina": caminho_relativo, "texto": f"página nova: {titulo}"}
            )
            continue

        if (
            isinstance(pagina_ref, str)
            and Path(pagina_ref).as_posix() in ARQUIVOS_DO_CODIGO
        ):
            raise ErroOperacao(
                f"{Path(pagina_ref).as_posix()} é escrito pelo código; "
                "o modelo não edita"
            )
        caminho = _caminho_da_pagina(base, pagina_ref)
        linhas = carregar(caminho)

        if tipo == "adicionar_linha":
            secao = _normalizar_secao(operacao.get("secao"))
            texto = str(operacao.get("texto") or "")
            nova_linha = _formatar_linha(texto)
            linha = operacao.get("linha")
            hash_referencia = operacao.get("hash")
            relativo_pagina = caminho.relative_to(base).as_posix()
            exigir_citacao = (
                secao in SECOES_COM_CITACAO
                or relativo_pagina == "wiki/glossario.md"
            )
            # Em adicionar_linha, `linha` e `hash` só sugerem a POSIÇÃO ("logo
            # depois desta linha"); nada existente é alterado. Se a sugestão
            # não bater, a linha vai para o fim da seção pedida, em vez de a
            # proposta inteira ser recusada (eval I12: o modelo repetiu um hash
            # errado nas 3 tentativas). Em marcar_substituida a linha é o alvo
            # da mudança, e lá a divergência continua sendo recusada.
            linha = _posicao_sugerida(linhas, linha, hash_referencia)
            if linha is not None:
                exigir_citacao = exigir_citacao or (
                    _secao_da_linha(linhas, linha) in SECOES_COM_CITACAO
                )
            _validar_citacoes(texto, fontes_validas, exigir=exigir_citacao)
            if linha is not None:
                linhas.insert(linha, nova_linha)
            elif relativo_pagina == "wiki/glossario.md":
                linhas.append(nova_linha)
            else:
                _inserir_na_secao(linhas, secao, nova_linha)
            marcar_alterada(caminho)
            aplicadas.append(
                {
                    "pagina": caminho.relative_to(base).as_posix(),
                    "texto": nova_linha,
                }
            )
            continue

        if tipo == "marcar_substituida":
            # Quem substitui é sempre a fonte em compilação, como `data`, que
            # cai para a data do documento. O modelo pode omitir o campo.
            nova_fonte = operacao.get("nova_fonte") or source_id
            if not isinstance(nova_fonte, str) or not nova_fonte:
                raise ErroOperacao("marcar_substituida sem 'nova_fonte'")
            if source_id and nova_fonte != source_id:
                raise ErroOperacao(
                    f"'nova_fonte' precisa ser a fonte nova ({source_id}), não {nova_fonte}"
                )
            nova_info = info_fonte(nova_fonte)
            if nova_info is None:
                raise ErroOperacao(f"fonte nova desconhecida: {nova_fonte}")
            data_informada = operacao.get("data")
            data = str(
                data_informada
                or data_documento
                or nova_info.get("data")
                or ""
            )
            try:
                nova_data = date.fromisoformat(data)
            except ValueError as erro:
                raise ErroOperacao(f"marcar_substituida com data inválida: {data!r}") from erro
            if (
                data_informada is not None
                and nova_info.get("data")
                and str(data_informada) != str(nova_info["data"])
            ):
                raise ErroOperacao(
                    "marcar_substituida com data diferente da data da fonte nova"
                )
            nova_autoridade = nova_info.get("autoridade")
            if nova_autoridade not in AUTORIDADE:
                raise ErroOperacao(
                    f"fonte {nova_fonte} não pode sustentar afirmação"
                )

            hash_referencia = operacao.get("hash")
            linha = _resolver_linha(linhas, operacao.get("linha"), hash_referencia)
            if not (1 <= linha <= len(linhas)):
                raise ErroOperacao(f"linha fora da página: {linha}")
            if not isinstance(hash_referencia, str) or not hash_referencia:
                raise ErroOperacao("marcar_substituida precisa informar 'hash'")
            _conferir_hash(linhas, linha, hash_referencia)
            linha_atual = linhas[linha - 1]
            citadas = CITACAO.findall(linha_atual)
            if not citadas:
                raise ErroOperacao("linha substituída precisa citar uma fonte")
            maior_rank = 0
            maior_data = None
            for fonte_citada in citadas:
                informacao = info_fonte(fonte_citada)
                if informacao is None:
                    raise ErroOperacao(
                        f"linha cita fonte desconhecida: {fonte_citada}"
                    )
                autoridade_citada = informacao.get("autoridade")
                if autoridade_citada not in AUTORIDADE:
                    raise ErroOperacao(
                        f"linha cita fonte que não sustenta afirmação: {fonte_citada}"
                    )
                maior_rank = max(maior_rank, AUTORIDADE[autoridade_citada])
                try:
                    data_citada = date.fromisoformat(str(informacao.get("data", "")))
                except ValueError:
                    continue
                if maior_data is None or data_citada > maior_data:
                    maior_data = data_citada
            if AUTORIDADE[nova_autoridade] < maior_rank:
                raise ErroOperacao(
                    "fonte de autoridade menor não altera linha de autoridade maior"
                )
            if maior_data is None or nova_data <= maior_data:
                raise ErroOperacao(
                    "marcar_substituida exige data estritamente maior que a maior data citada"
                )
            marca = f" (substituída por [fonte: {nova_fonte}] em {data})"
            if linha_atual.rstrip().endswith(marca):
                raise ErroOperacao("linha já foi marcada como substituída")
            linhas[linha - 1] = linha_atual.rstrip() + marca
            substituicoes += 1
            marcar_alterada(caminho)
            aplicadas.append(
                {
                    "pagina": caminho.relative_to(base).as_posix(),
                    "texto": marca.strip(),
                    "linha": linha,
                    "conteudo": linhas[linha - 1],
                }
            )
            continue

        if tipo == "atualizar_resumo":
            caminho_relativo = caminho.relative_to(base).as_posix()
            if caminho_relativo not in paginas_com_marcar:
                raise ErroOperacao(
                    "atualizar_resumo exige marcar_substituida válido para a mesma página"
                )
            texto = operacao.get("texto")
            if not isinstance(texto, str) or not texto.strip():
                raise ErroOperacao("atualizar_resumo com texto vazio")
            novas_linhas = _linhas_de_conteudo(texto, formatar=False)
            for linha_resumo in novas_linhas:
                _validar_citacoes(linha_resumo, fontes_validas, exigir=False)
            _substituir_secao(linhas, "Resumo", novas_linhas)
            marcar_alterada(caminho)
            aplicadas.append(
                {
                    "pagina": caminho_relativo,
                    "texto": "resumo atualizado",
                    "conteudo": "\n".join(novas_linhas),
                }
            )
            continue

    contradicoes_validas = _validar_contradicoes(contradicoes, fontes_validas)
    for contradicao in contradicoes_validas:
        if contem_nome(contradicao["resumo"], nomes):
            raise ErroPii("nome de pessoa em texto gerado")
    pendencias_novas.extend(contradicoes_validas)

    if pendencias_novas:
        caminho_pendencias = base / "wiki/pendencias.md"
        if not caminho_pendencias.exists():
            raise ErroOperacao("wiki/pendencias.md ausente")
        linhas_pendencias = carregar(caminho_pendencias)
        proximo = _proximo_id_pendencia(linhas_pendencias)
        for item in pendencias_novas:
            identificador = f"P-{proximo:02d}"
            proximo += 1
            nova_linha = _linha_pendencia(
                identificador, item["resumo"], item["fontes"]
            )
            _inserir_linha_tabela(linhas_pendencias, nova_linha)
            pendencias_novas_resultado = {
                "id": identificador,
                "linha": nova_linha,
                "fontes": item["fontes"],
            }
            item["resultado"] = pendencias_novas_resultado
        marcar_alterada(caminho_pendencias)

    if novos_titulos:
        caminho_indice = base / "wiki/index.md"
        if not caminho_indice.exists():
            raise ErroOperacao("wiki/index.md ausente")
        linhas_indice = carregar(caminho_indice)
        for caminho_relativo, titulo in novos_titulos:
            _adicionar_ao_indice(
                linhas_indice,
                caminho_relativo.removeprefix("wiki/"),
                titulo,
            )
        marcar_alterada(caminho_indice)

    if aplicadas or pendencias_novas:
        caminho_log = base / "wiki/log.md"
        if caminho_log.exists():
            linhas_log = carregar(caminho_log)
            _adicionar_log(
                linhas_log,
                data_documento,
                source_id or "fonte",
                len(aplicadas),
                len(novas),
                len(contradicoes_validas),
            )
            marcar_alterada(caminho_log)

    for caminho in alteradas:
        _sincronizar_fontes(paginas[caminho])
        _atualizar_frontmatter_tocado(paginas[caminho], data_documento)
        caminho.write_text("\n".join(paginas[caminho]) + "\n", encoding="utf-8")

    for alvo, texto in novas.items():
        alvo.parent.mkdir(parents=True, exist_ok=True)
        alvo.write_text(texto + "\n", encoding="utf-8")

    return {
        "aplicadas": aplicadas,
        "substituicoes": substituicoes,
        "pendencias": [
            item["resultado"] for item in pendencias_novas if "resultado" in item
        ],
        "novas_paginas": [alvo.relative_to(base).as_posix() for alvo in novas],
        "pendencias_contato": pendencias_contato,
    }


def compilar(
    fonte,
    base,
    chamar_modelo,
    *,
    source_id=None,
    nomes=None,
    max_tentativas=MAX_TENTATIVAS,
    lint=None,
    contexto=None,
    tipos=None,
):
    """Compila uma fonte local com até `max_tentativas` tentativas.

    `contexto(base) -> str` troca a wiki inteira por um recorte (a compilação em
    lote manda só as páginas relacionadas); `tipos` aceita os tipos do lote.

    Cada tentativa recebe a lista exata de erros da anterior. A proposta é
    aplicada de forma atômica, o lint roda no repositório e, se algo falhar,
    a wiki volta ao estado anterior antes da próxima tentativa. Depois de
    esgotar as tentativas, levanta `ErroCompilacao` com `motivo` (`lint`,
    `schema`, `pii` ou `compilacao`) e a lista exata de erros. Falha da API
    do Gemini encerra na hora com `motivo` `infra`, sem nova tentativa.
    """
    fonte = validar_fonte(fonte, tipos)
    base = Path(base)
    manifesto = carregar_manifesto(base)
    existentes = set(item["id"] for item in manifesto.get("fontes", []))
    if source_id is None:
        source_id = gerar_source_id(fonte["tipo"], fonte["data"], existentes, fonte["texto"])
    validos = fontes_validas_para_compilar(base, source_id)

    erros_anteriores = []
    historico_erros = []
    motivo = "compilacao"

    for tentativa in range(1, max_tentativas + 1):
        if erros_anteriores:
            historico_erros.append(list(erros_anteriores))
        prompt = montar_prompt_compilador(
            fonte,
            source_id,
            (contexto or montar_contexto_numerado)(base),
            validos,
            erros_anteriores,
        )
        try:
            bruto = chamar_modelo(prompt)
        except ErroApi as erro:
            # A chamada já repetiu erros temporários (429, 5xx, conexão) por
            # dentro. Tentar de novo aqui multiplicaria chamadas e esperas
            # sem chance real de sucesso, e o erro não é culpa da fonte.
            raise ErroCompilacao("infra", [str(erro)], tentativa) from erro

        try:
            dados = _validar_proposta(ler_json_da_resposta(bruto))
            _validar_textos_gerados(dados, nomes)
            exigir_linha_nova_nas_substituicoes(dados["operacoes"], source_id)
            snapshot = copiar_wiki(base)
            try:
                resultado = aplicar_operacoes(
                    base,
                    dados["operacoes"],
                    validos,
                    manifesto=manifesto,
                    fonte=fonte,
                    source_id=source_id,
                    data_documento=fonte["data"],
                    nomes=nomes,
                    contradicoes=dados["contradicoes"],
                )
                erros_lint = _erros_lint(base, source_id, lint)
                if erros_lint:
                    raise ErroLint(erros_lint)
            except Exception:
                restaurar_wiki(base, snapshot)
                raise
        except ErroPii as erro:
            motivo = "pii"
            erros_anteriores = [str(erro)]
            continue
        except ErroResposta as erro:
            motivo = "schema"
            erros_anteriores = [str(erro)]
            continue
        except ErroLint as erro:
            motivo = "lint"
            erros_anteriores = erro.erros
            continue
        except ErroOperacao as erro:
            motivo = "compilacao"
            erros_anteriores = [str(erro)]
            continue

        return {
            "source_id": source_id,
            "fonte": fonte,
            "fatos_novos": dados["fatos_novos"],
            "mudancas": dados["mudancas"],
            "contradicoes": dados["contradicoes"],
            "lacunas": dados["lacunas"],
            "operacoes": dados["operacoes"],
            "aplicadas": resultado["aplicadas"],
            "substituicoes": resultado["substituicoes"],
            "pendencias": resultado["pendencias"],
            "novas_paginas": resultado["novas_paginas"],
            "tentativas": tentativa,
            "erros_tentativas_anteriores": historico_erros,
        }

    raise ErroCompilacao(motivo, erros_anteriores, max_tentativas)
