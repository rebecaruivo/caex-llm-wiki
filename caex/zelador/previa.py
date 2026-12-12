"""Zelador da wiki (prévia de demonstração).

Vigia a wiki que já existe e propõe tarefas para a gestão. Nunca escreve na wiki.

Esta prévia roda só as regras que não usam modelo, no terminal, e grava as tarefas num arquivo
(zelador/tarefas.json). A versão real, usada pelo CA que inspirou esta demonstração, tem um
coordenador (modelo barato) que escolhe os agentes a cada ciclo, agentes com modelo (detector de
contradição, caçador de lacunas a partir das perguntas do chat), orçamento por ciclo, tarefas no
Supabase, ronda diária pelo cron da Vercel e despertar por eventos do banco. O README explica.

Agentes da prévia (todos grátis, sem modelo):
- validade: rascunho parado há muito tempo; prazo que já passou sem desfecho registrado;
- lacunas: o que cada página diz que "ainda não sabemos";
- fontes: fonte registrada no manifesto que nenhuma página cita.
"""
import json
import re
from datetime import date
from pathlib import Path

from caex.conhecimento.leitura import fontes_citaveis, ler_frontmatter
from caex.comum import caminhos

ROOT = caminhos.CONHECIMENTO
ARQUIVO_TAREFAS = "zelador/tarefas.json"
DIAS_RASCUNHO = 30
FORA = {"wiki/index.md", "wiki/log.md", "wiki/pendencias.md"}
DATA = re.compile(r"\b(\d{2})/(\d{2})/(\d{4})\b")
FUTURO = re.compile(r"\b(até|prazo|previst[oa]s?|será|serão|começará|acontecerá|marcad[oa])\b", re.I)
SEM_LACUNA = re.compile(r"nada pendente", re.I)
CITACAO = re.compile(r"\[fonte: ([A-Z0-9-]+)\]")


def ler_paginas(base=ROOT):
    """{caminho: {"meta": frontmatter, "texto": página inteira}} das páginas da wiki."""
    base = Path(base)
    paginas = {}
    for arquivo in sorted((base / "wiki").rglob("*.md")):
        rel = arquivo.relative_to(base).as_posix()
        if rel not in FORA:
            texto = arquivo.read_text(encoding="utf-8")
            paginas[rel] = {"meta": ler_frontmatter(texto), "texto": texto}
    return paginas


def secao(texto, titulo):
    """Linhas de uma seção ## até a próxima ##."""
    m = re.search(rf"^## {re.escape(titulo)}\s*$(.*?)(?=^## |\Z)", texto, re.M | re.S)
    return [l.strip() for l in m.group(1).splitlines() if l.strip()] if m else []


def _data(texto):
    try:
        return date.fromisoformat(str(texto))
    except (TypeError, ValueError):
        return None


def tarefa(agente, pagina, titulo, detalhe, prioridade="media"):
    """Uma tarefa da prévia do zelador, no formato que vai para o JSON."""
    return {"agente": agente, "pagina": pagina, "titulo": titulo, "detalhe": detalhe, "prioridade": prioridade}


# ---------- Agentes ----------

def validade(paginas, hoje, dias=DIAS_RASCUNHO):
    """Rascunho sem revisão há mais de `dias` e frase de futuro com data que já passou."""
    tarefas = []
    for caminho, p in paginas.items():
        meta = p["meta"]
        atualizado = _data(meta.get("atualizado_em"))
        if meta.get("status") == "rascunho" and atualizado and (hoje - atualizado).days > dias:
            tarefas.append(tarefa("validade", caminho, "Rascunho parado",
                                  f"Em rascunho desde {atualizado:%d/%m/%Y}; a gestão precisa revisar e validar.",
                                  "baixa"))
        for linha in secao(p["texto"], "O que as fontes dizem"):
            if not FUTURO.search(linha):
                continue
            for d, m, a in DATA.findall(linha):
                quando = _data(f"{a}-{m}-{d}")
                if quando and quando < hoje and (not atualizado or atualizado <= quando):
                    trecho = CITACAO.sub("", linha).lstrip("- ").strip()
                    tarefas.append(tarefa("validade", caminho, "Prazo passou sem desfecho",
                                          f"\"{trecho[:140]}\" ({quando:%d/%m/%Y}). Aconteceu? Falta a fonte do resultado.",
                                          "alta"))
                    break
    return tarefas


def lacunas(paginas):
    """Uma tarefa por página com itens em "O que ainda não sabemos"."""
    tarefas = []
    for caminho, p in paginas.items():
        itens = [l.lstrip("- ").strip().rstrip(".") for l in secao(p["texto"], "O que ainda não sabemos")
                 if l.startswith("-") and not SEM_LACUNA.search(l)]
        if itens:
            tarefas.append(tarefa("lacunas", caminho, f"{len(itens)} lacuna(s) registrada(s)",
                                  "Procurar fonte para: " + "; ".join(itens)))
    return tarefas


def fontes(paginas, base=ROOT):
    """Fonte com uso "wiki" no manifesto que nenhuma página cita."""
    citadas = {c for p in paginas.values() for c in CITACAO.findall(p["texto"])}
    return [tarefa("fontes", f["arquivo"], "Fonte sem página", f"{f['id']} ({f['titulo']}) não é citada por nenhuma página.")
            for f in fontes_citaveis(base) if f["id"] not in citadas]


AGENTES = ("validade", "lacunas", "fontes")


def ciclo(base=ROOT, hoje=None, dias=DIAS_RASCUNHO):
    """Roda os agentes e devolve as tarefas, das mais urgentes para as menos."""
    hoje = hoje or date.today()
    paginas = ler_paginas(base)
    tarefas = validade(paginas, hoje, dias) + lacunas(paginas) + fontes(paginas, base)
    ordem = {"alta": 0, "media": 1, "baixa": 2}
    return sorted(tarefas, key=lambda t: (ordem[t["prioridade"]], t["agente"], t["pagina"]))


def salvar(tarefas, base=ROOT, hoje=None):
    """Grava as tarefas em zelador/tarefas.json e devolve o caminho do arquivo."""
    arquivo = Path(base) / ARQUIVO_TAREFAS
    arquivo.parent.mkdir(parents=True, exist_ok=True)
    dados = {"gerado_em": (hoje or date.today()).isoformat(), "tarefas": tarefas}
    arquivo.write_text(json.dumps(dados, ensure_ascii=False, indent=1), encoding="utf-8")
    return arquivo
