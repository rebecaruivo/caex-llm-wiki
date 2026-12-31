"""Contrato com o modelo: os tipos de operação e o formato JSON que ele precisa devolver.

Não importa nada do projeto, então o cliente do Gemini e o compilador podem usá-lo sem ciclo.
"""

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
