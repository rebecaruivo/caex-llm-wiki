"""Onde o zelador guarda tarefas, ciclos e estado (arquivos locais ou Supabase) e de onde lê o que entra no ciclo.

As duas classes têm a mesma interface (Armazem): o resto do zelador não sabe qual está usando.
"""
import hashlib
import json
from datetime import datetime
from datetime import timezone
from pathlib import Path
from typing import Protocol

from caex.metricas import painel
from caex.zelador.agentes import MARCA_MEMBRO


class Armazem(Protocol):
    """O que o zelador precisa de um lugar para guardar coisas."""

    def ler_estado(self) -> dict:
        """Estado entre ciclos (hashes das páginas, quando rodou cada agente, eventos pendentes)."""

    def salvar_estado(self, estado: dict) -> None:
        """Grava o estado inteiro."""

    def listar_tarefas(self, status: str | None = None) -> list[dict]:
        """Tarefas com o status pedido ("aberta", "feita", "descartada"), ou todas."""

    def adicionar_tarefas(self, novas: list[dict]) -> None:
        """Acrescenta tarefas novas (o coordenador já tirou as repetidas)."""

    def atualizar_tarefa(self, tarefa_id: str, dados: dict) -> bool:
        """Troca os dados de uma tarefa sem mudar o status. Devolve se achou a tarefa."""

    def mudar_status(self, tarefa_id: str, status: str):
        """Muda o status (só uma pessoa faz isso). Devolve a tarefa, ou None se não existir."""

    def registrar_ciclo(self, relatorio: dict) -> None:
        """Guarda o relatório de um ciclo (o que rodou, custo, tarefas novas)."""

    def listar_ciclos(self, limite: int = 20) -> list[dict]:
        """Os ciclos mais recentes primeiro."""


class ArmazemLocal:
    """Arquivos JSON numa pasta. Bom para rodar no terminal."""

    def __init__(self, pasta):
        self.pasta = Path(pasta)
        self.pasta.mkdir(parents=True, exist_ok=True)

    def _ler(self, nome, padrao):
        arquivo = self.pasta / nome
        return json.loads(arquivo.read_text(encoding="utf-8")) if arquivo.exists() else padrao

    def _gravar(self, nome, dados):
        (self.pasta / nome).write_text(json.dumps(dados, ensure_ascii=False, indent=2), encoding="utf-8")

    def ler_estado(self):
        return self._ler("estado.json", {})

    def salvar_estado(self, estado):
        self._gravar("estado.json", estado)

    def listar_tarefas(self, status=None):
        tarefas = self._ler("tarefas.json", [])
        return [t for t in tarefas if status is None or t["status"] == status]

    def adicionar_tarefas(self, novas):
        self._gravar("tarefas.json", self.listar_tarefas() + novas)

    def atualizar_tarefa(self, tarefa_id, dados):
        tarefas = self.listar_tarefas()
        for i, t in enumerate(tarefas):
            if t["id"] == tarefa_id:
                tarefas[i] = {**dados, "status": t["status"]}  # o acompanhamento nunca muda o status
                self._gravar("tarefas.json", tarefas)
                return True
        return False

    def mudar_status(self, tarefa_id, status):
        tarefas = self.listar_tarefas()
        for t in tarefas:
            if t["id"] == tarefa_id:
                t["status"] = status
                self._gravar("tarefas.json", tarefas)
                return t
        return None

    def registrar_ciclo(self, relatorio):
        with open(self.pasta / "ciclos.jsonl", "a", encoding="utf-8") as saida:
            saida.write(json.dumps(relatorio, ensure_ascii=False) + "\n")

    def listar_ciclos(self, limite=20):
        arquivo = self.pasta / "ciclos.jsonl"
        if not arquivo.exists():
            return []
        return [json.loads(l) for l in arquivo.read_text(encoding="utf-8").splitlines() if l.strip()][-limite:][::-1]


class ArmazemSupabase:
    """Tabelas zelador_* do Supabase (caex/banco/sql/zelador.sql). Usado no site."""

    def __init__(self, db):
        self.db = db

    def ler_estado(self):
        linhas = self.db.pedir("GET", "zelador_estado", {"chave": "eq.estado", "select": "valor"}) or []
        return linhas[0]["valor"] if linhas else {}

    def salvar_estado(self, estado):
        self.db.pedir("POST", "zelador_estado", corpo={"chave": "estado", "valor": estado},
                       prefer="resolution=merge-duplicates")

    def listar_tarefas(self, status=None):
        filtros = {"select": "id,status,dados,criada_em", "order": "criada_em.desc", "limit": "500"}
        if status:
            filtros["status"] = f"eq.{status}"
        return [{**l["dados"], "id": l["id"], "status": l["status"]} for l in self.db.pedir("GET", "zelador_tarefas", filtros) or []]

    def adicionar_tarefas(self, novas):
        if novas:
            self.db.pedir("POST", "zelador_tarefas", corpo=[
                {"id": t["id"], "status": t["status"], "dados": t, "criada_em": t.get("criada_em")} for t in novas
            ], prefer="resolution=ignore-duplicates")

    def atualizar_tarefa(self, tarefa_id, dados):
        dados = {k: v for k, v in dados.items() if k != "status"}  # o acompanhamento nunca muda o status
        self.db.pedir("PATCH", "zelador_tarefas", {"id": f"eq.{tarefa_id}"},
                       corpo={"dados": dados, "atualizada_em": datetime.now(timezone.utc).isoformat()})
        return True

    def mudar_status(self, tarefa_id, status):
        linhas = self.db.pedir("PATCH", "zelador_tarefas", {"id": f"eq.{tarefa_id}"},
                                corpo={"status": status, "atualizada_em": datetime.now(timezone.utc).isoformat()}, devolver=True)
        return linhas[0] if linhas else None

    def registrar_ciclo(self, relatorio):
        self.db.pedir("POST", "zelador_ciclos", corpo={"relatorio": relatorio})

    def listar_ciclos(self, limite=20):
        linhas = self.db.pedir("GET", "zelador_ciclos", {"select": "relatorio", "order": "id.desc", "limit": str(limite)}) or []
        return [l["relatorio"] for l in linhas]


def perguntas_sem_resposta_db(db, desde_iso):
    """Perguntas do chat sem fonte, com "Não encontrei" ou marcadas como lacuna."""
    filtros = {"select": "pergunta,pergunta_interpretada,resposta,fontes,avaliacao", "order": "criado_em.asc", "limit": "500"}
    if desde_iso:
        filtros["criado_em"] = f"gt.{desde_iso}"
    perguntas = []
    for m in db.pedir("GET", "mensagens", filtros) or []:
        if painel.eh_lacuna(m):  # mesma regra do painel e do relatório
            texto = m.get("pergunta_interpretada") or m["pergunta"]
            perguntas.append((MARCA_MEMBRO + texto) if m.get("avaliacao") == "lacuna" else texto)
    return perguntas


def perguntas_sem_resposta_arquivo(arquivo):
    """Sem banco: uma pergunta por linha em JSONL ({"pergunta": ...}) ou texto puro."""
    arquivo = Path(arquivo)
    if not arquivo.exists():
        return []
    perguntas = []
    for linha in arquivo.read_text(encoding="utf-8").splitlines():
        linha = linha.strip()
        if linha:
            perguntas.append(json.loads(linha)["pergunta"] if linha.startswith("{") else linha)
    return perguntas


ARQUIVOS_DA_INGESTAO = {"nomes.txt", "nao-sao-nomes.txt"}


def ler_entrada(pasta, processados):
    """Arquivos soltos (.md ou .txt) direto em entrada/ que ainda não passaram pelo moderador.

    Só a base da pasta: as subpastas (organizado/, triado/, compilacao/) são da ingestão em lote,
    que já faz a triagem; e nomes.txt / nao-sao-nomes.txt são listas privadas, não fontes.
    """
    pasta = Path(pasta)
    arquivos = []
    for arquivo in sorted(pasta.iterdir()) if pasta.exists() else []:
        if (not arquivo.is_file() or arquivo.suffix.lower() not in (".md", ".txt")
                or arquivo.name in ARQUIVOS_DA_INGESTAO or arquivo.name.startswith("relatorio")):
            continue
        texto = arquivo.read_text(encoding="utf-8")
        h = hashlib.sha256(texto.encode("utf-8")).hexdigest()[:16]
        if h not in processados:
            arquivos.append({"nome": arquivo.name, "texto": texto[:20000], "hash": h})
    return arquivos
