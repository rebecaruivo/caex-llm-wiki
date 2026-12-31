"""Compilador: transforma uma fonte em operações nas páginas da wiki e aplica com guardrails.

O modelo propõe as operações em JSON; o código valida citação, autoridade, nomes e seções,
aplica numa cópia em memória, roda o lint e só então grava. Se algo falhar, a wiki volta como estava.
"""

from pathlib import Path

from caex.comum import caminhos
from caex.ingestao.config import MAX_TENTATIVAS
from caex.ingestao.erros import ErroApi, ErroCompilacao, ErroLint, ErroOperacao, ErroPii, ErroResposta
from caex.ingestao.esquema import TIPOS_OPERACAO
from caex.ingestao.gemini import ler_json_da_resposta
from caex.ingestao.manifesto import (
    carregar_manifesto,
    fontes_validas_para_compilar,
    gerar_source_id,
    validar_fonte,
)
from caex.ingestao.operacoes import aplicar_operacoes, exigir_linha_nova_nas_substituicoes
from caex.ingestao.paginas import validar_textos_gerados, hash_linha

FONTES_VALIDAS_PLACEHOLDER = "{{fontes_validas}}"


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
            validar_textos_gerados(dados, nomes)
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
