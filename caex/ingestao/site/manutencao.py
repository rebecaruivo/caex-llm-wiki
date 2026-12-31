"""Manutenção diária da fila de envios pelo site: sete passos idempotentes.

Chamada por GET /api/ingest/manutencao com o CRON_SECRET. Falha do GitHub no passo 6
não interrompe os outros: fica registrada para a próxima execução tentar de novo.
"""
from datetime import timedelta

from caex.banco import db
from caex.comum import tempo
from caex.ingestao import config as config_ingestao
from caex.ingestao.site import envio, github_ingest, notificacoes, reconciliacao

PASSOS = ("expirados", "limites", "jobs_removidos", "timeouts", "locks_orfaos", "locks_antigos", "reconciliados")
_GITHUB_INDISPONIVEL = object()


def mais_antigo_que(valor, momento, *, dias=0, minutos=0):
    """True se `valor` (data ISO ou datetime) é anterior a `momento` menos o intervalo, ou se não há data."""
    instante = tempo.instante(valor)
    if instante is None:
        return True
    return instante < momento - timedelta(days=dias, minutes=minutos)


def falhar_job(job, motivo, agora_iso, notificar):
    """Fecha o job como falho, guarda o hash, registra o evento, solta a fila e avisa."""
    db.atualizar_job_ingest(job["id"], {"status": "falhou", "motivo": motivo, "etapa": None,
                                        "atualizado_em": agora_iso, "fechado_em": agora_iso})
    if job.get("hash_conteudo"):
        db.guardar_hash_ingest(job["hash_conteudo"], job["source_id"], "falhou")
    db.registrar_evento_ingest(job["id"], "falhou", {"motivo": motivo})
    db.liberar_lock_fila(job["id"])
    notificacoes.notificar_job(notificar, "falhou", {**job, "status": "falhou", "motivo": motivo}, status="falhou")


def expirar_conteudo(agora_iso, relatorio):
    """Passo 1: apaga o texto original e os nomes dos jobs vencidos; job ainda aberto vira "expirado"."""
    for job in db.listar_jobs_expirados(agora_iso):
        if job.get("status") in ("na_fila", "processando"):
            db.atualizar_job_ingest(job["id"], {"status": "expirado", "motivo": None, "etapa": None,
                                                "conteudo_bruto": None, "nomes_detectados": None,
                                                "atualizado_em": agora_iso, "fechado_em": agora_iso})
            db.registrar_evento_ingest(job["id"], "expirado", {})
            if job.get("hash_conteudo"):
                db.guardar_hash_ingest(job["hash_conteudo"], job["source_id"], "expirado")
            db.liberar_lock_fila(job["id"])
            relatorio["expirados"] += 1
        elif job.get("conteudo_bruto") or job.get("nomes_detectados"):
            db.limpar_conteudo_job(job["id"])
            relatorio["expirados"] += 1


def soltar_lock_orfao(momento, agora_iso, relatorio, notificar):
    """Passo 5: lock de job que já terminou, ou preso em `na_fila` há mais de LOCK_DIAS."""
    estado = db.estado_fila()
    if not (estado and estado.get("job_id")):
        return
    job = db.buscar_job_ingest(estado["job_id"])
    if job is None or job.get("status") in config_ingestao.STATUS_TERMINAIS:
        db.liberar_lock_fila(estado["job_id"])
        relatorio["locks_orfaos"] += 1
    elif job.get("status") == "na_fila" and mais_antigo_que(
            estado.get("ultima_tentativa") or job.get("ultima_tentativa") or job.get("criado_em"),
            momento, dias=config_ingestao.LOCK_DIAS):
        falhar_job(job, "dispatch", agora_iso, notificar)
        relatorio["locks_orfaos"] += 1


def conferir_pr_aberto(estado, job, momento, agora_iso, relatorio, notificar, buscar_pr):
    """Passo 6, PR já registrado: confere se fechou; lembra a gestão se passou de LOCK_DIAS."""
    antigo = mais_antigo_que(estado["aberto_em"], momento, dias=config_ingestao.LOCK_DIAS)
    try:
        pr = buscar_pr(estado.get("pr_numero") or job.get("pr_numero"))
    except github_ingest.ErroGitHub:
        pr = _GITHUB_INDISPONIVEL
    if pr is _GITHUB_INDISPONIVEL:
        relatorio["github_falhou"] = True
    elif pr and pr.get("state") == "open":
        if antigo:
            db.atualizar_estado_fila({"aberto_em": agora_iso})
            notificacoes.notificar_job(notificar, "lock_antigo", job, pr_url=pr.get("url") or job.get("pr_url"))
            relatorio["locks_antigos"] += 1
    elif pr is not None:
        # Fechado ou mesclado sem que o workflow de PR fechado tenha reconciliado.
        reconciliacao.fechar_job(db, job, mesclado=bool(pr.get("merged")), agora=agora_iso)
        relatorio["reconciliados"] += 1
    elif antigo:
        falhar_job(job, "infra", agora_iso, notificar)
        relatorio["locks_antigos"] += 1


def recuperar_pr_perdido(job, agora_iso, relatorio, notificar, buscar_pr_branch):
    """Passo 6, job aguardando revisão sem PR registrado: procura o PR pelo branch."""
    branch = f"ingest/{job['source_id']}"
    try:
        pr = buscar_pr_branch(branch)
    except github_ingest.ErroGitHub:
        pr = _GITHUB_INDISPONIVEL
    if pr is _GITHUB_INDISPONIVEL:
        relatorio["github_falhou"] = True
    elif pr:
        numero, url = pr.get("numero"), pr.get("url") or job.get("pr_url")
        db.atualizar_job_ingest(job["id"], {"pr_numero": numero, "pr_url": url, "branch": branch,
                                            "atualizado_em": agora_iso})
        db.atualizar_estado_fila({"pr_numero": numero, "pr_url": url, "aberto_em": agora_iso})
        notificacoes.notificar_job(notificar, "lock_antigo", job, pr_url=url)
        relatorio["locks_antigos"] += 1
    else:
        falhar_job(job, "infra", agora_iso, notificar)
        relatorio["locks_antigos"] += 1


def executar_manutencao(*, agora=None, buscar_pr=None, buscar_pr_branch=None, notificar=None, avancar=None):
    """Executa os sete passos e devolve um relatório curto (quantos itens cada passo tratou)."""
    momento = agora() if callable(agora) else (agora or envio.agora())
    momento = tempo.instante(momento) or envio.agora()
    agora_iso = tempo.iso_utc(momento)
    relatorio = {passo: 0 for passo in PASSOS}
    relatorio["github_falhou"] = False
    notificar = notificar or notificacoes.notificar

    expirar_conteudo(agora_iso, relatorio)                        # 1. TTL do original e dos nomes
    db.limpar_limites_expirados(agora_iso)                        # 2. limites vencidos
    limite_job = tempo.iso_utc(momento - timedelta(days=config_ingestao.RETENCAO_JOB_DIAS))
    for job in db.listar_jobs_terminais_antigos(limite_job, config_ingestao.STATUS_TERMINAIS):
        db.apagar_job_ingest(job["id"])                           # 3. retenção dos jobs terminais
        relatorio["jobs_removidos"] += 1
    limite_processando = tempo.iso_utc(momento - timedelta(minutes=config_ingestao.TIMEOUT_PROCESSANDO_MINUTOS))
    for job in db.listar_processando_parados(limite_processando):
        falhar_job(job, "timeout", agora_iso, notificar)          # 4. processando parado
        relatorio["timeouts"] += 1
    soltar_lock_orfao(momento, agora_iso, relatorio, notificar)   # 5. lock órfão

    estado = db.estado_fila()                                     # 6. PR do job que segura a fila
    if estado and estado.get("job_id"):
        job = db.buscar_job_ingest(estado["job_id"])
        if job and job.get("status") not in config_ingestao.STATUS_TERMINAIS:
            if estado.get("aberto_em"):
                conferir_pr_aberto(estado, job, momento, agora_iso, relatorio, notificar,
                                   buscar_pr or github_ingest.buscar_pr)
            elif job.get("status") == "aguardando_revisao":
                recuperar_pr_perdido(job, agora_iso, relatorio, notificar,
                                     buscar_pr_branch or github_ingest.buscar_pr_aberto_por_branch)

    relatorio["avanco"] = (avancar or envio.talvez_avancar_fila)()  # 7. avanço da fila, uma vez só
    return relatorio
