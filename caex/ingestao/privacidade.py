"""Privacidade das fontes: dados pessoais, nomes de pessoas, injeção de prompt e a triagem de cada fonte.

O modelo só aponta (classificar); quem troca os nomes e decide a quarentena é o código.
"""
import re

from caex.comum import caminhos
from caex.ingestao.config import DOMINIO_INSTITUCIONAL, PII_REGEX, PREFILTRO
from caex.ingestao.erros import ErroApi, ErroResposta
from caex.ingestao.gemini import ler_json_da_resposta, chamar_gemini_json


# Contrato JSON do classificador de triagem (injecao, sinais, nomes).
ESQUEMA_CLASSIFICADOR = {
    "type": "OBJECT",
    "properties": {
        "injecao": {"type": "BOOLEAN"},
        "sinais": {"type": "ARRAY", "items": {"type": "STRING"}},
        "nomes": {"type": "ARRAY", "items": {"type": "STRING"}},
    },
    "required": ["injecao", "sinais", "nomes"],
}


def email_institucional(email):
    """`x@example.edu` ou `x@setor.example.edu`, e não `x@example.edu.golpe.com`."""
    dominio = email.lower().rsplit("@", 1)[-1]
    return dominio == DOMINIO_INSTITUCIONAL or dominio.endswith("." + DOMINIO_INSTITUCIONAL)


def detectar_pii(texto):
    """Devolve rótulos de PII óbvia encontrados no texto, em ordem estável."""
    achados = []
    for rotulo, padrao in PII_REGEX.items():
        if rotulo == "email":
            for email in re.findall(padrao, texto):
                if not email_institucional(email):
                    achados.append(rotulo)
                    break
        elif re.search(padrao, texto, re.IGNORECASE if rotulo == "ra" else 0):
            achados.append(rotulo)
    return achados


def prefiltro(texto, titulo=""):
    """Indica se título + texto contêm alguma frase de injeção dirigida à IA.

    É determinístico e não chama modelo. Os padrões estão em
    `config_ingestao.PREFILTRO` e só casam instruções, nunca palavras
    isoladas como `ignorar`, `regra` ou `instrução`.
    """
    alvo = f"{titulo}\n{texto}"
    return any(re.search(padrao, alvo, re.IGNORECASE) for padrao in PREFILTRO)


def montar_prompt_classificador(titulo, texto):
    """Preenche o prompt do classificador tratando título e texto como dado."""
    template = caminhos.prompt("classificador-ingest")
    template = template.replace("{{fonte_titulo}}", str(titulo))
    return template.replace("{{fonte_texto}}", str(texto))


def _textos_unicos(valor, campo):
    """Valida uma lista de strings, remove vazios e duplicatas preservando ordem."""
    if not isinstance(valor, list) or not all(isinstance(item, str) for item in valor):
        raise ErroResposta(f"'{campo}' precisa ser uma lista de textos")
    vistos = set()
    itens = []
    for item in valor:
        limpo = item.strip()
        if limpo and limpo not in vistos:
            vistos.add(limpo)
            itens.append(limpo)
    return itens


def validar_classificacao(dados):
    """Valida o contrato do classificador e devolve só os campos conhecidos."""
    if not isinstance(dados.get("injecao"), bool):
        raise ErroResposta("'injecao' precisa ser booleano")
    return {
        "injecao": dados["injecao"],
        "sinais": _textos_unicos(dados.get("sinais", []), "sinais"),
        "nomes": _textos_unicos(dados.get("nomes", []), "nomes"),
    }


def classificar(titulo, texto, chamar_modelo=None):
    """Faz uma única chamada ao modelo e devolve `injecao`, `sinais` e `nomes`.

    `chamar_modelo(prompt) -> str` é injetável; por padrão usa o adaptador
    Gemini em modo JSON com o schema do classificador.
    """
    if chamar_modelo is None:
        def chamar_modelo(prompt):
            return chamar_gemini_json(prompt, response_schema=ESQUEMA_CLASSIFICADOR)

    prompt = montar_prompt_classificador(titulo, texto)
    resposta = chamar_modelo(prompt)
    return validar_classificacao(ler_json_da_resposta(resposta))


MARCADOR_NOME = "[nome removido]"


def _nomes_ordenados(nomes):
    """Limpa e ordena nomes do mais longo para o mais curto, sem repetições."""
    if not nomes:
        return []
    if not isinstance(nomes, (list, tuple)):
        raise TypeError("'nomes' precisa ser uma lista de textos")
    vistos = set()
    limpos = []
    for nome in nomes:
        if not isinstance(nome, str):
            raise TypeError("'nomes' precisa conter apenas textos")
        nome = nome.strip()
        if nome and nome not in vistos:
            vistos.add(nome)
            limpos.append(nome)
    return sorted(limpos, key=len, reverse=True)


def padrao_nome(nome):
    """Regra única de nome em todo o ingest: palavra inteira, como detectado
    (`Rosa`) ou todo em maiúsculas (`ROSA`). Em minúsculas (`camiseta rosa`)
    é palavra comum. Troca, checagem final e eval usam esta mesma regra; antes
    a troca diferenciava maiúsculas e a checagem não, e toda ata com um nome
    que também é palavra comum era recusada (eval I04).
    """
    variantes = sorted({nome, nome.upper()}, key=len, reverse=True)
    corpo = "|".join(re.escape(variante) for variante in variantes)
    return re.compile(r"(?<!\w)(?:" + corpo + r")(?!\w)")


def remover_nomes(texto, nomes=None):
    """Troca nomes por `[nome removido]`, pela regra de `padrao_nome`.

    É o único ponto de substituição de nomes em texto gerado. Os chamadores
    decidem se querem colapsar espaços antes ou depois.
    """
    texto = str(texto or "")
    for nome in _nomes_ordenados(nomes):
        texto = padrao_nome(nome).sub(MARCADOR_NOME, texto)
    return texto


def substituir_nomes_contando(texto, nomes):
    """Substitui por palavra inteira, como `contem_nome`: `Ana` não toca `Anabela`."""
    total = 0
    for nome in _nomes_ordenados(nomes):
        texto, quantidade = padrao_nome(nome).subn(MARCADOR_NOME, texto)
        total += quantidade
    return texto, total


def substituir_nomes(texto, nomes):
    """Troca cada span exato de nome por `[nome removido]`, em todas as ocorrências.

    A comparação é sensível a maiúsculas e por palavra inteira: `Rosa` vira
    `[nome removido]`, mas `camiseta rosa` e `Rosaflor` não mudam.
    """
    return substituir_nomes_contando(texto, nomes)[0]


def contar_substituicoes(texto, nomes):
    """Quantidade de ocorrências exatas substituídas por `substituir_nomes`."""
    return substituir_nomes_contando(texto, nomes)[1]


def _resultado_triagem(
    resultado, motivo=None, injecao=None, sinais=None, nomes=None, texto_derivado=None
):
    return {
        "resultado": resultado,
        "motivo": motivo,
        "injecao": injecao,
        "sinais": list(sinais or []),
        "nomes": list(nomes or []),
        "texto_derivado": texto_derivado,
    }


def _evento_triagem(resultado):
    """Payload de notificação sem nomes e sem texto da fonte."""
    return {
        "resultado": resultado["resultado"],
        "motivo": resultado["motivo"],
        "injecao": resultado["injecao"],
        "sinais": list(resultado["sinais"]),
    }


def _aplicar_efeitos(resultado, atualizar_status, notificar, liberar_lock):
    if atualizar_status is not None:
        atualizar_status(resultado["resultado"], resultado["motivo"])
    if notificar is not None:
        notificar(_evento_triagem(resultado))
    if liberar_lock is not None:
        liberar_lock()


def triar(
    titulo,
    texto,
    chamar_modelo=None,
    *,
    liberado_pela_gestao=False,
    atualizar_status=None,
    notificar=None,
    liberar_lock=None,
):
    """Executa a triagem de uma fonte e devolve resultado, nomes e texto derivado.

    - Pré-filtro determinístico (pulado com liberação da gestão): um acerto
      marca `quarentena`/`prefiltro` sem chamar modelo.
    - Classificador: uma única chamada. Verdicto de injeção verdadeiro marca
      `quarentena`/`injecao`; com liberação, o veredito é ignorado.
    - Falha de formato ou de API marca `falhou`/`classificacao`.
    - Nomes são substituídos por span exato em `texto_derivado`.

    Os efeitos colaterais são injetáveis: `atualizar_status(status, motivo)`,
    `notificar(evento)` (sem nomes nem texto bruto) e `liberar_lock()`.
    Retorna um dicionário com `resultado`, `motivo`, `injecao`, `sinais`,
    `nomes` e `texto_derivado`.
    """
    if not liberado_pela_gestao and prefiltro(texto, titulo):
        resultado = _resultado_triagem(
            "quarentena", "prefiltro", sinais=["prefiltro"]
        )
        _aplicar_efeitos(resultado, atualizar_status, notificar, liberar_lock)
        return resultado

    try:
        classificacao = classificar(titulo, texto, chamar_modelo)
    except (ErroApi, ErroResposta):
        resultado = _resultado_triagem("falhou", "classificacao")
        _aplicar_efeitos(resultado, atualizar_status, notificar, liberar_lock)
        return resultado

    nomes = classificacao["nomes"]
    derivado = substituir_nomes(texto, nomes)
    if classificacao["injecao"] and not liberado_pela_gestao:
        resultado = _resultado_triagem(
            "quarentena",
            "injecao",
            injecao=True,
            sinais=classificacao["sinais"],
            nomes=nomes,
            texto_derivado=derivado,
        )
        _aplicar_efeitos(resultado, atualizar_status, notificar, liberar_lock)
        return resultado

    return _resultado_triagem(
        "ok",
        None,
        injecao=classificacao["injecao"],
        sinais=classificacao["sinais"],
        nomes=nomes,
        texto_derivado=derivado,
    )


def contem_nome(texto, nomes):
    """Indica se `texto` contém algum nome, pela regra de `padrao_nome`."""
    return any(padrao_nome(nome).search(str(texto)) for nome in _nomes_ordenados(nomes))


def sanitizar_titulo(titulo, nomes=None):
    """Remove nomes do título público, sem caixa e por palavra inteira."""
    texto = remover_nomes(str(titulo or "").strip(), nomes)
    texto = re.sub(r"\s+", " ", texto).strip()
    return texto or "Fonte sem título"


def texto_sem_nomes(valor, nomes=None):
    """Normaliza um texto para o corpo do PR e remove nomes por segurança."""
    return remover_nomes(" ".join(str(valor or "").split()), nomes)
