#!/usr/bin/env python3
"""Servidor MCP da wiki do CAEX (stdio, sem dependências).

Expõe a wiki como ferramentas para o Claude Desktop, o Claude Code ou qualquer
cliente MCP. Só leitura: nenhuma ferramenta altera a wiki.

Ferramentas:
  buscar_wiki(termo)          páginas e linhas que contêm o termo
  ler_pagina(caminho)         uma página da wiki (wiki/...)
  ler_fonte(id)               o texto anonimizado de uma fonte do manifesto
  listar_pendencias()         contradições registradas e documentos faltando
  tarefas_do_zelador(status)  o que o zelador propôs (aberta, feita, descartada)

Protocolo: JSON-RPC 2.0, uma mensagem por linha em stdin/stdout.
"""
import json
import sys
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from caex.comum.caminhos import CONHECIMENTO, ESTADO_ZELADOR  # noqa: E402
from caex.conhecimento import leitura  # noqa: E402
VERSAO_PROTOCOLO = "2025-06-18"

FERRAMENTAS = [
    {"name": "buscar_wiki", "description": "Busca um termo nas páginas da wiki do CAEX e devolve as linhas que o contêm, com a página de origem.",
     "inputSchema": {"type": "object", "properties": {"termo": {"type": "string", "description": "Palavra ou trecho a buscar"}}, "required": ["termo"]}},
    {"name": "ler_pagina", "description": "Lê uma página da wiki do CAEX. Use o caminho devolvido por buscar_wiki, como wiki/decisoes/semana-de-integracao.md, ou wiki/index.md para ver o índice.",
     "inputSchema": {"type": "object", "properties": {"caminho": {"type": "string"}}, "required": ["caminho"]}},
    {"name": "ler_fonte", "description": "Lê o texto anonimizado de uma fonte citada como [fonte: ID] nas páginas.",
     "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}},
    {"name": "listar_pendencias", "description": "Lista as contradições registradas e os documentos que faltam na wiki do CAEX.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "tarefas_do_zelador", "description": "Lista as tarefas que o agente zelador propôs para a gestão do CAEX.",
     "inputSchema": {"type": "object", "properties": {"status": {"type": "string", "enum": ["aberta", "feita", "descartada"]}}}},
]


def _sem_acento(texto):
    return unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii").lower()


def buscar_wiki(termo):
    alvo = _sem_acento(termo.strip())
    if len(alvo) < 2:
        return "Use um termo com pelo menos 2 letras."
    achados = []
    for pagina in sorted((CONHECIMENTO / "wiki").rglob("*.md")):
        linhas = [l.strip() for l in pagina.read_text(encoding="utf-8").splitlines() if alvo in _sem_acento(l)]
        if linhas:
            achados.append(f"## {pagina.relative_to(CONHECIMENTO).as_posix()}\n" + "\n".join(linhas[:8]))
    return "\n\n".join(achados[:12]) or f"Nada encontrado para \"{termo}\". Leia wiki/index.md para ver o que a wiki cobre."


def ler_pagina(caminho):
    arquivo = (CONHECIMENTO / caminho).resolve()
    wiki = (CONHECIMENTO / "wiki").resolve()
    if wiki not in arquivo.parents or arquivo.suffix != ".md" or not arquivo.exists():
        return "Página não encontrada. Use um caminho dentro de wiki/, como wiki/index.md."
    return arquivo.read_text(encoding="utf-8")


def ler_fonte(fonte_id):
    manifesto = leitura.ler_manifesto(CONHECIMENTO)
    for fonte in manifesto["fontes"]:
        if fonte["id"] == fonte_id and fonte.get("uso") == "wiki":
            texto = (CONHECIMENTO / fonte["arquivo"]).read_text(encoding="utf-8")
            return f"Fonte {fonte_id} · autoridade: {fonte['autoridade']}\n\n{texto}"
    return f"Fonte {fonte_id} não está no manifesto (ou está em quarentena)."


def listar_pendencias():
    return (CONHECIMENTO / "wiki/pendencias.md").read_text(encoding="utf-8")


def tarefas_do_zelador(status="aberta"):
    from caex import zelador
    try:
        from caex.banco import db
        armazem = zelador.ArmazemSupabase(db) if db.configurado() else zelador.ArmazemLocal(ESTADO_ZELADOR)
        tarefas = armazem.listar_tarefas(status=status or "aberta")
    except Exception as erro:
        return f"Não foi possível ler as tarefas: {erro}"
    if not tarefas:
        return "Nenhuma tarefa nessa situação."
    return "\n\n".join(
        f"[{t['id']}] ({t['prioridade']}) {t['titulo']}\n{t['detalhe']}\nAção: {t['acao_sugerida']}" for t in tarefas
    )


def chamar(nome, args):
    if nome == "buscar_wiki":
        return buscar_wiki(str(args.get("termo", "")))
    if nome == "ler_pagina":
        return ler_pagina(str(args.get("caminho", "")))
    if nome == "ler_fonte":
        return ler_fonte(str(args.get("id", "")))
    if nome == "listar_pendencias":
        return listar_pendencias()
    if nome == "tarefas_do_zelador":
        return tarefas_do_zelador(args.get("status"))
    raise KeyError(nome)


def responder(mensagem):
    """Trata uma mensagem JSON-RPC. Notificações (sem id) não têm resposta."""
    metodo, ident = mensagem.get("method"), mensagem.get("id")
    if ident is None:
        return None
    if metodo == "initialize":
        resultado = {"protocolVersion": VERSAO_PROTOCOLO, "capabilities": {"tools": {}},
                     "serverInfo": {"name": "wiki-caex", "version": "0.1.0"},
                     "instructions": "Wiki do CAEX (dados fictícios). Cite as fontes [fonte: ID] ao responder."}
    elif metodo == "ping":
        resultado = {}
    elif metodo == "tools/list":
        resultado = {"tools": FERRAMENTAS}
    elif metodo == "tools/call":
        params = mensagem.get("params", {})
        try:
            texto = chamar(params.get("name"), params.get("arguments") or {})
            resultado = {"content": [{"type": "text", "text": texto}], "isError": False}
        except KeyError:
            return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32602, "message": "Ferramenta desconhecida."}}
    else:
        return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": f"Método não suportado: {metodo}"}}
    return {"jsonrpc": "2.0", "id": ident, "result": resultado}


def main():
    for linha in sys.stdin:
        if not linha.strip():
            continue
        try:
            resposta = responder(json.loads(linha))
        except json.JSONDecodeError:
            resposta = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "JSON inválido."}}
        if resposta is not None:
            sys.stdout.write(json.dumps(resposta, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
