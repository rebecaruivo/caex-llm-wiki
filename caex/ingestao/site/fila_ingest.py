"""Fila de ingestão: disparo do worker, lock e notificação de falhas.

Este módulo concentra a parte operacional da fila para que `app.py` (API) e
`tools/ingest_pr_fechado.py` (workflow de fechamento) usem a mesma
implementação. O banco, o relógio, o disparo e a notificação são injetáveis.
"""
import json
import os
import urllib.error
import urllib.request
from datetime import timedelta

from caex.ingestao import config as config_ingestao
from caex.banco import db as db_padrao
from caex.ingestao.site import github_ingest
from caex.ingestao.site import notificacoes
from caex.comum.tempo import agora as agora_padrao
from caex.comum.tempo import instante, iso_utc


class ErroDispatch(Exception):
    """Falha curta ao disparar o worker; nunca guarda o token."""


def disparar_worker(job_id, *, repositorio=None):
    """Dispara `ingerir.yml` via GitHub Actions. Sem token, falha curta."""
    token = os.environ.get("GITHUB_DISPATCH_TOKEN", "") or os.environ.get("GITHUB_TOKEN", "")
    if not token:
        raise ErroDispatch("token de dispatch ausente")
    corpo = json.dumps({"ref": "main", "inputs": {"job_id": str(job_id)}}).encode("utf-8")
    pedido = urllib.request.Request(
        f"https://api.github.com/repos/{repositorio or github_ingest.repositorio()}"
        "/actions/workflows/ingerir.yml/dispatches",
        data=corpo,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(pedido, timeout=10):
            return True
    except urllib.error.HTTPError as erro:
        raise ErroDispatch(f"GitHub respondeu {erro.code}") from None
    except (urllib.error.URLError, TimeoutError):
        raise ErroDispatch("sem conexão com o GitHub") from None


def liberar_job_travado(*, momento, db_mod, notificar=None):
    """Libera o lock de um job parado em `processando` além do tempo limite.

    O worker roda no GitHub Actions com limite de 15 minutos. Se o job ainda
    está `processando` depois disso, o worker morreu sem avisar. Antes, só a
    manutenção diária percebia; agora cada envio e cada consulta de andamento
    também percebem, e a fila volta a andar em minutos, não em até 24 horas.
    Devolve o `source_id` liberado, ou None.
    """
    estado = db_mod.estado_fila()
    if not estado or not estado.get("job_id"):
        return None
    job = db_mod.buscar_job_ingest(estado["job_id"])
    if not job or job.get("status") != "processando":
        return None
    ultimo = instante(job.get("atualizado_em"))
    limite = momento - timedelta(minutes=config_ingestao.TIMEOUT_PROCESSANDO_MINUTOS)
    if ultimo is not None and ultimo >= limite:
        return None

    iso_agora = iso_utc(momento)
    campos = {
        "status": "falhou",
        "motivo": "timeout",
        "etapa": None,
        "atualizado_em": iso_agora,
        "fechado_em": iso_agora,
    }
    db_mod.atualizar_job_ingest(job["id"], campos)
    if job.get("hash_conteudo"):
        db_mod.guardar_hash_ingest(job["hash_conteudo"], job["source_id"], "falhou")
    db_mod.registrar_evento_ingest(job["id"], "falhou", {"motivo": "timeout"})
    db_mod.liberar_lock_fila(job["id"])
    notificacoes.notificar_job(
        notificar if notificar is not None else notificacoes.notificar,
        "falhou",
        {**job, **campos},
        status="falhou",
    )
    return job.get("source_id")


def talvez_avancar_fila(
    *, disparar=None, agora=None, db_mod=None, notificar=None
):
    """Toma o lock e dispara o worker; após o limite, marca `falhou`/`dispatch`."""
    db_mod = db_mod or db_padrao
    if not db_mod.configurado():
        return {"disparado": False, "motivo": "banco_nao_configurado"}
    momento = agora() if callable(agora) else (agora or agora_padrao())
    try:
        liberar_job_travado(momento=momento, db_mod=db_mod, notificar=notificar)
    except db_padrao.ErroBanco as erro:
        print(f"Falha ao conferir job travado: {erro}", flush=True)
    try:
        job = db_mod.job_mais_antigo_na_fila()
    except db_padrao.ErroBanco as erro:
        print(f"Falha ao ler a fila: {erro}", flush=True)
        return {"disparado": False, "motivo": "erro_banco"}
    if not job:
        return {"disparado": False, "motivo": "fila_vazia"}

    try:
        tomou = db_mod.tomar_lock_fila(
            job["id"], config_ingestao.INTERVALO_DISPATCH_SEGUNDOS
        )
    except db_padrao.ErroBanco as erro:
        print(f"Falha ao tomar o lock: {erro}", flush=True)
        return {"disparado": False, "motivo": "erro_banco"}
    if not tomou:
        return {"disparado": False, "motivo": "lock"}

    iso_agora = iso_utc(momento)
    try:
        (disparar or disparar_worker)(job["id"])
    except Exception:  # noqa: BLE001 - qualquer falha conta para o limite
        falhas = int(job.get("falhas_dispatch") or 0) + 1
        campos = {
            "falhas_dispatch": falhas,
            "ultima_tentativa": iso_agora,
            "atualizado_em": iso_agora,
        }
        esgotou = falhas >= config_ingestao.MAX_FALHAS_DISPATCH
        if esgotou:
            campos.update({
                "status": "falhou",
                "motivo": "dispatch",
                "etapa": None,
                "fechado_em": iso_agora,
            })
        try:
            db_mod.atualizar_job_ingest(job["id"], campos)
            db_mod.registrar_evento_ingest(
                job["id"], "dispatch_falhou", {"falhas": falhas}
            )
            if esgotou:
                if job.get("hash_conteudo"):
                    db_mod.guardar_hash_ingest(
                        job["hash_conteudo"], job["source_id"], "falhou"
                    )
                db_mod.liberar_lock_fila(job["id"])
                notificacoes.notificar_job(
                    notificar if notificar is not None else notificacoes.notificar,
                    "falhou",
                    {**job, "status": "falhou", "motivo": "dispatch"},
                    status="falhou",
                )
        except db_padrao.ErroBanco as erro:
            print(f"Falha ao registrar dispatch: {erro}", flush=True)
        print(f"Falha ao disparar worker para {job.get('source_id') or 'job'}", flush=True)
        return {"disparado": False, "motivo": "dispatch", "falhas": falhas}

    try:
        db_mod.registrar_evento_ingest(job["id"], "dispatch", {})
    except db_padrao.ErroBanco as erro:
        print(f"Falha ao registrar dispatch: {erro}", flush=True)
    return {"disparado": True}
