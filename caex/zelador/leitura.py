"""Leitura da wiki e das fontes para os agentes, e o formato de uma tarefa.
"""
import hashlib
import json
import re
from datetime import date
from pathlib import Path

from caex.comum import caminhos
from caex.conhecimento.leitura import ler_frontmatter




SECAO_FATOS = re.compile(r"## O que as fontes dizem(.*?)## O que ainda não sabemos", re.S)


DATA = re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{4}))?\b")


MARCA_FUTURO = re.compile(
    r"\b(será|serão|prazo|até|previst[oa]s?|marcad[oa]s?|agendad[oa]s?|próxim[oa]|encerra(?:m|vam)?|vai|vão|começar(?:á|ão)|acontecer(?:á|ão))\b",
    re.I,
)


EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.\w+")


TELEFONE = re.compile(r"\(?\d{2}\)?\s?9?\d{4}-?\d{4}")


def ler_paginas(base=caminhos.CONHECIMENTO):
    """Páginas da wiki com metadados e as linhas da seção de fatos."""
    paginas = []
    for arquivo in sorted((base / "wiki").rglob("*.md")):
        if arquivo.name in ("index.md", "log.md"):
            continue
        texto = arquivo.read_text(encoding="utf-8")
        meta = ler_frontmatter(texto)
        achado = SECAO_FATOS.search(texto)
        fatos = [l.strip() for l in achado.group(1).splitlines() if re.match(r"^\s*(- |\d+\. )", l)] if achado else []
        paginas.append({
            "caminho": arquivo.relative_to(base).as_posix(),
            "titulo": meta.get("titulo") or arquivo.stem,
            "status": meta.get("status"),
            "atualizado_em": meta.get("atualizado_em"),
            "validado_em": meta.get("validado_em"),
            "fontes": meta.get("fontes") if isinstance(meta.get("fontes"), list) else [],
            "texto": texto,
            "fatos": fatos,
        })
    return paginas


def ler_fontes(base=caminhos.CONHECIMENTO):
    """Manifesto como id -> registro. Sem manifesto: vazio (o auditor só não olha normas)."""
    arquivo = Path(base) / "fontes" / "manifest.json"
    if not arquivo.exists():
        return {}
    return {f["id"]: f for f in json.loads(arquivo.read_text(encoding="utf-8")).get("fontes", [])}


def hash_wiki(paginas):
    """Hash da wiki inteira, para saber se algo mudou."""
    return hashlib.sha256("".join(p["texto"] for p in paginas).encode("utf-8")).hexdigest()[:16]


def ler_data(valor):
    """Data AAAA-MM-DD do começo do valor, ou None."""
    try:
        return date.fromisoformat(str(valor)[:10])
    except (TypeError, ValueError):
        return None


def normalizar_texto(texto):
    """Texto em minúsculas com espaços simples, para comparar trechos."""
    return re.sub(r"\s+", " ", texto).strip().lower()


def nova_tarefa(tipo, agente, titulo, detalhe, acao, evidencias=None, quem_procurar=None,
                rascunho=None, prioridade="media", chave=None):
    """Monta uma tarefa. A impressão digital evita reabrir a mesma tarefa."""
    impressao = hashlib.sha256(f"{tipo}|{chave or titulo}".encode("utf-8")).hexdigest()[:12]
    return {
        "id": impressao,
        "tipo": tipo,
        "agente": agente,
        "titulo": limpar(titulo),
        "detalhe": limpar(detalhe),
        "acao_sugerida": limpar(acao),
        "evidencias": [{k: limpar(v) for k, v in e.items()} for e in (evidencias or [])],
        "quem_procurar": limpar(quem_procurar) if quem_procurar else None,
        "rascunho_mensagem": limpar(rascunho) if rascunho else None,
        "prioridade": prioridade,
        "status": "aberta",
    }


def limpar(texto):
    """Tira e-mails e telefones de qualquer texto que o zelador vá gravar."""
    texto = EMAIL.sub("[e-mail removido]", str(texto or ""))
    return TELEFONE.sub("[telefone removido]", texto)
