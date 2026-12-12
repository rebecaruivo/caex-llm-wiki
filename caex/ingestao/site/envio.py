"""Envio de fontes pelo site: validação, limites, duplicatas, criação do job e andamento.

Desligado enquanto INGEST_ABERTO, TURNSTILE_SITE_KEY e TURNSTILE_SECRET_KEY não estiverem
configurados. A ordem das checagens é a da especificação do ingest: cada passo só roda se o
anterior passou, e o limite global só conta jobs que chegaram a ser criados.
"""
import hashlib
import hmac
import json
import os
import urllib.parse
import urllib.request
from datetime import date, timedelta
from zoneinfo import ZoneInfo

from caex.banco import db
from caex.comum import caminhos, tempo
from caex.ingestao import config as config_ingestao
from caex.ingestao import manifesto
from caex.ingestao import privacidade
from caex.ingestao.site import fila_ingest, github_ingest, notificacoes

ROTULOS_TIPO = {"ata": "Ata", "guia": "Guia", "outro": "Relato"}
MSG_ENVIO_FECHADO = "O envio está fechado para testes."
MSG_ENVIO_NAO_CONFIGURADO = "O envio ainda não está configurado."
MSG_NAO_DISPONIVEL = "Este envio não está mais disponível."
MSG_PII = "Remova dados pessoais (CPF, RA, telefone ou e-mail pessoal) e envie de novo."
MSG_TURNSTILE = "Não foi possível verificar o navegador. Tente novamente."
MSG_LIMITE_STATUS = "Muitas consultas. Tente novamente em um minuto."
MSG_FALHA_REGISTRO = "Não foi possível registrar o envio agora."
MENSAGENS_ESTADO = {
    "aguardando_revisao": "Proposta enviada para revisão da gestão.",
    "publicado": "Publicado após revisão da gestão.",
    "fechado_sem_merge": "A gestão encerrou a revisão sem publicar.",
    "sem_mudancas": "Nenhum fato novo encontrado. Nada foi publicado.",
    "quarentena": "A fonte foi enviada para revisão da gestão. Nenhuma página foi alterada.",
    "falhou": "Não foi possível concluir. A gestão foi avisada.",
    "falhou_pii": "Remova nomes de pessoas e reenvie.",
    "expirado": "Este envio expirou. Envie a fonte novamente.",
}
ETAPAS = {
    "triagem": "triagem",
    "compilando": "compilando a proposta",
    "validando": "validando a proposta",
    "abrindo_pr": "abrindo o Pull Request",
}


class ErroEnvio(Exception):
    """Envio recusado. `status` é o código HTTP que a rota devolve; a mensagem vai para a pessoa."""

    def __init__(self, status: int, mensagem: str):
        super().__init__(mensagem)
        self.status = status
        self.mensagem = mensagem


# ---------- Relógio, IP e chaves de limite ----------

def agora():
    """Relógio UTC (troque nos testes)."""
    return tempo.agora()


def dia_local(momento):
    """Dia no fuso do CA (os limites diários viram à meia-noite de Brasília)."""
    return momento.astimezone(ZoneInfo(config_ingestao.FUSO)).date()


def expira_em(momento, dias=0, minutos=0):
    """Momento + intervalo, em ISO UTC."""
    return tempo.iso_utc(momento + timedelta(days=dias, minutes=minutos))


def hash_do_ip(ip):
    """O IP nunca é guardado: só um HMAC com INGEST_SALT."""
    sal = os.environ.get("INGEST_SALT", "")
    return hmac.new(sal.encode("utf-8"), ip.encode("utf-8"), hashlib.sha256).hexdigest()


def ip_da_requisicao(request):
    """Primeiro valor de x-forwarded-for; na Vercel ele é obrigatório."""
    cabecalho = request.headers.get("x-forwarded-for") if request is not None else None
    if cabecalho:
        return cabecalho.split(",")[0].strip()
    if os.environ.get("VERCEL"):
        raise ErroEnvio(400, "Requisição inválida.")
    if request is not None and getattr(request, "client", None):
        return request.client.host
    return "127.0.0.1"


def chave_limite_ip(ip, dia):
    """Chave do limite diário de envios de um IP."""
    return f"ip:{hash_do_ip(ip)}:{dia.isoformat()}"


def chave_limite_global(dia):
    """Chave do limite diário de envios de todo o site."""
    return f"global:{dia.isoformat()}"


def chave_limite_status(ip, momento):
    """Chave do limite de consultas de andamento por minuto de um IP."""
    local = momento.astimezone(ZoneInfo(config_ingestao.FUSO))
    return f"status:{hash_do_ip(ip)}:{local.strftime('%Y-%m-%d-%H-%M')}"


def devolver_limite_global(chave, dia):
    """Compensa o limite global quando o job não chega a ser criado (melhor esforço)."""
    try:
        db.devolver_global(chave, dia)
    except Exception as erro:  # noqa: BLE001
        print(f"Falha ao devolver limite global: {type(erro).__name__}", flush=True)


def verificar_turnstile(token, ip, secret=None):
    """Verifica o token do Turnstile na Cloudflare. Nunca expõe token, segredo ou detalhe da resposta."""
    secret = secret or os.environ.get("TURNSTILE_SECRET_KEY", "")
    if not token or not secret:
        return False
    corpo = urllib.parse.urlencode({"secret": secret, "response": token, "remoteip": ip}).encode("utf-8")
    pedido = urllib.request.Request("https://challenges.cloudflare.com/turnstile/v0/siteverify", data=corpo,
                                    headers={"Content-Type": "application/x-www-form-urlencoded"}, method="POST")
    try:
        with urllib.request.urlopen(pedido, timeout=10) as resposta:
            return bool(json.loads(resposta.read().decode("utf-8")).get("success"))
    except Exception:  # noqa: BLE001
        return False


# ---------- Fila ----------

def disparar_worker(job_id):
    """Dispara o worker de ingestão no GitHub Actions. Sem token, falha curta."""
    return fila_ingest.disparar_worker(job_id, repositorio=github_ingest.repositorio())


def talvez_avancar_fila(*, disparar=None, agora_=None, notificar=None):
    """Avança a fila usando o banco, o relógio e o disparo deste módulo."""
    return fila_ingest.talvez_avancar_fila(
        disparar=disparar or disparar_worker,
        agora=agora_ or agora,
        db_mod=db,
        notificar=notificar if notificar is not None else notificacoes.notificar,
    )


def avancar_fila_sem_falhar():
    """Avanço idempotente da fila; falha de disparo nunca desfaz um envio aceito nem uma consulta."""
    try:
        talvez_avancar_fila()
    except Exception as erro:  # noqa: BLE001
        print(f"Falha ao avançar a fila: {type(erro).__name__}", flush=True)


def posicao_na_fila(job):
    """Posição do job na fila (1 = o próximo), ou None se ele não está esperando."""
    if job.get("status") != "na_fila":
        return None
    try:
        return db.contar_jobs_na_fila_antes(job["criado_em"]) + 1
    except (db.ErroBanco, KeyError):
        return 1


# ---------- Duplicatas e identificadores ----------

def duplicata_no_manifesto(hash_):
    """ID de uma fonte enviada pelo site que já está no manifesto com o mesmo conteúdo, se houver."""
    try:
        dados = manifesto.carregar_manifesto(caminhos.CONHECIMENTO)
    except (OSError, ValueError, KeyError):
        return None
    for fonte in dados.get("fontes", []):
        if fonte.get("origem") == "envio" and fonte.get("hash") == hash_:
            return fonte.get("id")
    return None


def duplicata(hash_):
    """ID do primeiro registro com o mesmo conteúdo (jobs em andamento, hashes guardados, manifesto), ou None."""
    status = config_ingestao.STATUS_BLOQUEANTES
    try:
        job = db.buscar_job_bloqueante_por_hash(hash_, status)
        if job:
            return job.get("source_id")
        guardado = db.buscar_hash_ingest(hash_, status)
        if guardado:
            return guardado.get("source_id")
    except db.ErroBanco as erro:
        print(f"Falha ao conferir duplicata: {erro}", flush=True)
        raise
    return duplicata_no_manifesto(hash_)


def ids_do_manifesto():
    """IDs das fontes já registradas (vazio se o manifesto não puder ser lido)."""
    try:
        return manifesto.ids_manifesto(caminhos.CONHECIMENTO).keys()
    except (OSError, ValueError, KeyError):
        return ()


def criar_job_na_fila(tipo, titulo, data_documento, texto, hash_):
    """Gera o ID da fonte, cria o job e resolve colisão de ID e corrida de hash."""
    existentes = set(ids_do_manifesto())
    try:
        existentes.update(db.listar_source_ids_ingest())
    except db.ErroBanco as erro:
        print(f"Falha ao listar source_ids: {erro}", flush=True)
        raise
    expira = tempo.iso_utc(agora() + timedelta(days=config_ingestao.RETENCAO_BRUTO_DIAS))
    for _ in range(4):
        source_id = manifesto.gerar_source_id(tipo, data_documento, existentes, texto, sufixo_sempre=True)
        corpo = {"source_id": source_id, "status": "na_fila", "tipo": tipo, "origem": "web", "titulo": titulo,
                 "data_documento": data_documento, "conteudo_bruto": texto, "hash_conteudo": hash_,
                 "expira_em": expira}
        try:
            return db.criar_job_ingest(corpo)
        except db.SourceIdEmUso:
            existentes.add(source_id)
        except db.DuplicataIngest as erro:
            try:
                duplicado = duplicata(hash_)
            except db.ErroBanco:
                duplicado = None
            raise ErroEnvio(409, f"Esta fonte já foi registrada como {duplicado or 'fonte existente'}.") from erro
    raise ErroEnvio(409, "Não foi possível gerar um identificador único.")


# ---------- Envio ----------

def envio_aberto():
    """True só com INGEST_ABERTO e as duas chaves do Turnstile configurados."""
    return bool(config_ingestao.INGEST_ABERTO and os.environ.get("TURNSTILE_SITE_KEY")
                and os.environ.get("TURNSTILE_SECRET_KEY"))


def configuracao_publica():
    """O que o formulário precisa saber: se está aberto, a chave pública do Turnstile, limites e tipos."""
    return {
        "aberto": envio_aberto(),
        "turnstile_site_key": os.environ.get("TURNSTILE_SITE_KEY", ""),
        "max_bytes": config_ingestao.MAX_BYTES,
        "tipos": [{"valor": valor, "rotulo": ROTULOS_TIPO[valor]} for valor in config_ingestao.TIPOS],
    }


def texto_do_campo(dados, campo, limpar=True):
    """Valor de texto de um campo do formulário (vazio se não for texto)."""
    valor = dados.get(campo)
    if not isinstance(valor, str):
        return ""
    return valor.strip() if limpar else valor


def validar_campos(dados):
    """Valida tamanho, tipo, título, data e texto, nesta ordem. Devolve (tipo, título, data, texto)."""
    tipo = texto_do_campo(dados, "tipo", limpar=False)
    titulo = texto_do_campo(dados, "titulo")
    data_documento = texto_do_campo(dados, "data_documento")
    texto = texto_do_campo(dados, "texto", limpar=False)
    if len(texto.encode("utf-8")) > config_ingestao.MAX_BYTES:
        raise ErroEnvio(422, f"O texto passa do limite de {config_ingestao.MAX_BYTES} bytes.")
    if tipo not in config_ingestao.TIPOS:
        raise ErroEnvio(422, "Tipo de documento inválido.")
    if not (3 <= len(titulo) <= 200):
        raise ErroEnvio(422, "O título precisa ter entre 3 e 200 caracteres.")
    try:
        date.fromisoformat(data_documento)
    except ValueError as erro:
        raise ErroEnvio(422, "Data do documento inválida. Use AAAA-MM-DD.") from erro
    if not texto.strip():
        raise ErroEnvio(422, "Envie o texto da fonte.")
    return tipo, titulo, data_documento, texto


def receber_envio(dados, request):
    """Recebe uma fonte e cria o job em `na_fila`, na ordem obrigatória da especificação."""
    dados = dados if isinstance(dados, dict) else {}
    # 1. Abertura e chaves.
    if not envio_aberto():
        raise ErroEnvio(503, MSG_ENVIO_FECHADO)
    # 2. Tamanho, tipo, título, data e texto.
    tipo, titulo, data_documento, texto = validar_campos(dados)
    if not db.configurado():
        raise ErroEnvio(503, MSG_ENVIO_NAO_CONFIGURADO)
    ip = ip_da_requisicao(request)
    momento = agora()
    dia = dia_local(momento)

    # 3. Limite por IP (consumido mesmo que o resto rejeite).
    try:
        restante_ip = db.consumir_ip(chave_limite_ip(ip, dia), dia, config_ingestao.INGEST_MAX_POR_IP,
                                     expira_em(momento, dias=1))
    except db.ErroBanco as erro:
        print(f"Falha ao consumir limite de IP: {erro}", flush=True)
        raise ErroEnvio(503, MSG_FALHA_REGISTRO) from erro
    if restante_ip is None:
        raise ErroEnvio(429, f"Limite de {config_ingestao.INGEST_MAX_POR_IP} envios por dia. Tente novamente amanhã.")

    # 4. Turnstile.
    if not verificar_turnstile(texto_do_campo(dados, "turnstile_token", limpar=False), ip):
        raise ErroEnvio(403, MSG_TURNSTILE)
    # 5. Dados pessoais óbvios no título e no texto.
    if privacidade.detectar_pii(f"{titulo}\n{texto}"):
        raise ErroEnvio(422, MSG_PII)
    hash_ = manifesto.hash_conteudo(texto)

    # 6. Duplicata (jobs, hashes e manifesto).
    try:
        duplicado = duplicata(hash_)
    except db.ErroBanco as erro:
        raise ErroEnvio(503, "Não foi possível conferir o envio agora.") from erro
    if duplicado:
        raise ErroEnvio(409, f"Esta fonte já foi registrada como {duplicado}.")

    # 7. Limite global (só chega aqui quem passou por todas as rejeições).
    chave_global = chave_limite_global(dia)
    try:
        restante_global = db.consumir_global(chave_global, dia, config_ingestao.INGEST_MAX_DIA,
                                             expira_em(momento, dias=1))
    except db.ErroBanco as erro:
        print(f"Falha ao consumir limite global: {erro}", flush=True)
        raise ErroEnvio(503, MSG_FALHA_REGISTRO) from erro
    if restante_global is None:
        raise ErroEnvio(429, "A fila de envios está cheia hoje. Tente novamente amanhã.")

    # 8. Criação do job. Se falhar, o limite global volta.
    try:
        job = criar_job_na_fila(tipo, titulo, data_documento, texto, hash_)
    except ErroEnvio:
        devolver_limite_global(chave_global, dia)
        raise
    except db.ErroBanco as erro:
        devolver_limite_global(chave_global, dia)
        print(f"Falha ao criar job de ingestão: {erro}", flush=True)
        raise ErroEnvio(503, MSG_FALHA_REGISTRO) from erro
    if not job:
        devolver_limite_global(chave_global, dia)
        raise ErroEnvio(503, MSG_FALHA_REGISTRO)

    posicao = posicao_na_fila(job)
    # 9. Avanço da fila.
    avancar_fila_sem_falhar()
    return {"id": str(job["id"]), "source_id": job["source_id"], "status_url": f"/enviar/{job['id']}",
            "posicao_fila": posicao}


# ---------- Andamento ----------

def mensagem_do_estado(job, posicao):
    """Frase para a pessoa que enviou, conforme o status do job."""
    status = job.get("status")
    if status == "na_fila":
        return f"Na fila. Posição {posicao}. A espera depende da revisão da gestão."
    if status == "processando":
        return f"Processando: {ETAPAS.get(job.get('etapa'), job.get('etapa') or 'processando')}."
    if status == "falhou" and job.get("motivo") == "pii":
        return MENSAGENS_ESTADO["falhou_pii"]
    return MENSAGENS_ESTADO.get(status, "Acompanhe a revisão da gestão.")


def job_publico(job, posicao):
    """Só campos de uma lista fixa: nunca texto bruto, hash, nome ou título."""
    return {
        "id": str(job["id"]),
        "source_id": job.get("source_id"),
        "status": job.get("status"),
        "motivo": job.get("motivo"),
        "etapa": job.get("etapa"),
        "posicao_fila": posicao,
        "pr_url": job.get("pr_url"),
        "mensagem": mensagem_do_estado(job, posicao),
        "criado_em": job.get("criado_em"),
        "atualizado_em": job.get("atualizado_em"),
    }


def consultar_andamento(job_id, request):
    """Andamento público de um envio, com limite de consultas por IP."""
    if not db.configurado():
        raise ErroEnvio(503, MSG_ENVIO_NAO_CONFIGURADO)
    ip = ip_da_requisicao(request)
    momento = agora()
    try:
        permitido = db.consumir_status(chave_limite_status(ip, momento), dia_local(momento),
                                       config_ingestao.STATUS_RATE_LIMIT_POR_MINUTO, expira_em(momento, minutos=1))
    except db.ErroBanco as erro:
        print(f"Falha ao consumir limite de status: {erro}", flush=True)
        raise ErroEnvio(503, "Não foi possível consultar o envio agora.") from erro
    if permitido is None:
        raise ErroEnvio(429, MSG_LIMITE_STATUS)
    try:
        job = db.buscar_job_ingest(job_id)
    except db.ErroBanco as erro:
        print(f"Falha ao buscar job de ingestão: {erro}", flush=True)
        raise ErroEnvio(503, "Não foi possível consultar o envio agora.") from erro
    if not job:
        raise ErroEnvio(404, MSG_NAO_DISPONIVEL)
    resposta = job_publico(job, posicao_na_fila(job))
    avancar_fila_sem_falhar()
    return resposta
