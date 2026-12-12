"""Publicação do envio pelo site: fonte derivada, manifesto, lint e Pull Request para a gestão revisar.
"""
import json
import subprocess
from datetime import date
from datetime import timedelta
from pathlib import Path

from caex.comum import tempo
from caex.ingestao.compilador import erros_de_lint, normalizar_lint, restaurar_wiki, copiar_wiki, compilar
from caex.ingestao.config import AUTORIDADE_POR_TIPO, MAX_TENTATIVAS, RETENCAO_BRUTO_DIAS
from caex.ingestao.erros import ErroCompilacao, ErroPublicacao
from caex.ingestao.manifesto import ids_existentes, arquivo_fonte_derivada, carregar_manifesto, detectar_duplicata_proxima, entrada_manifesto, fonte_derivada, gerar_source_id, hash_conteudo, validar_fonte
from caex.ingestao.privacidade import texto_sem_nomes, contar_substituicoes, sanitizar_titulo


CHECKLIST_GESTAO = (
    "Conferir se o documento é autêntico.",
    "Confirmar a autoridade declarada.",
    "Conferir as citações e a data.",
    "Confirmar que não há dados pessoais.",
    "Conferir as páginas que voltaram a rascunho.",
)


def _como_datetime(agora):
    """Resolve o relógio injetável para um `datetime` UTC."""
    try:
        return tempo.como_datetime(agora() if callable(agora) else agora)
    except (TypeError, ValueError) as erro:
        raise ErroPublicacao("relógio inválido: use datetime ou texto ISO") from erro


def _iso_utc(valor):
    return tempo.iso_utc(_como_datetime(valor))


def preparar_publicacao(
    base,
    fonte,
    source_id,
    submetido_em,
    *,
    nomes=None,
    texto_derivado=None,
    hash_=None,
    manifesto=None,
):
    """Grava a fonte derivada e acrescenta a entrada ao manifesto.

    A fonte derivada é escrita sem acrescentar ou remover bytes além da
    substituição exata dos nomes. O manifesto só recebe fontes aprovadas;
    quarentena nunca chega aqui.
    """
    base = Path(base)
    tipo = fonte["tipo"]
    derivado = (
        texto_derivado
        if texto_derivado is not None
        else fonte_derivada(fonte["texto"], nomes)
    )
    arquivo = arquivo_fonte_derivada(source_id, tipo)
    destino = base / arquivo
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(derivado.encode("utf-8"))

    if manifesto is None:
        manifesto = carregar_manifesto(base)
    fontes = manifesto.setdefault("fontes", [])
    if any(item.get("id") == source_id for item in fontes):
        raise ErroPublicacao(f"source_id já existe no manifesto: {source_id}")
    entrada = entrada_manifesto(
        fonte,
        source_id,
        hash_ if hash_ is not None else hash_conteudo(fonte["texto"]),
        submetido_em,
        nomes=nomes,
        arquivo=arquivo,
    )
    fontes.append(entrada)
    if isinstance(submetido_em, str) and len(submetido_em) >= 10:
        manifesto["atualizado_em"] = submetido_em[:10]
    (base / "fontes/manifest.json").write_text(
        json.dumps(manifesto, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return {
        "source_id": source_id,
        "arquivo": arquivo,
        "entrada": entrada,
        "texto_derivado": derivado,
        "substituicoes": contar_substituicoes(fonte["texto"], nomes or []),
    }


def _itens_texto(itens, nomes=None):
    linhas = []
    for item in itens or []:
        if isinstance(item, dict):
            texto = (
                item.get("texto")
                or item.get("resumo")
                or item.get("titulo")
                or ""
            )
            fontes = item.get("fontes") or ([item["fonte"]] if item.get("fonte") else [])
            texto = texto_sem_nomes(texto, nomes)
            if fontes:
                citacoes = " ".join(
                    f"[fonte: {texto_sem_nomes(fonte, nomes)}]" for fonte in fontes
                )
                texto = f"{texto} {citacoes}".strip()
        else:
            texto = texto_sem_nomes(item, nomes)
        if texto:
            linhas.append(texto)
    return linhas


def _resumo_lint(lint=None):
    if lint is None:
        return "não executado"
    if isinstance(lint, dict):
        erros = lint.get("erros", []) or []
        avisos = lint.get("avisos", []) or []
        if not erros:
            return f"0 erros, {len(avisos)} aviso(s)."
        mensagens = []
        for erro in erros:
            if isinstance(erro, dict):
                mensagens.append(
                    str(erro.get("mensagem") or erro.get("detalhe") or erro.get("problema"))
                )
            else:
                mensagens.append(str(erro))
        return f"{len(erros)} erro(s): " + "; ".join(mensagens)
    return str(lint)


def _data_exclusao(submetido_em, exclusao_em=None):
    if exclusao_em:
        return str(exclusao_em)
    try:
        inicio = date.fromisoformat(str(submetido_em)[:10])
    except ValueError:
        return "desconhecida"
    return (inicio + timedelta(days=RETENCAO_BRUTO_DIAS)).isoformat()


def montar_corpo_pr(
    *,
    source_id,
    titulo,
    tipo=None,
    autoridade=None,
    data=None,
    arquivo=None,
    hash_=None,
    submetido_em=None,
    exclusao_em=None,
    nomes_removidos=0,
    classificacao=None,
    lint=None,
    fatos_novos=None,
    mudancas=None,
    contradicoes=None,
    lacunas=None,
    checklist=None,
    possivel_duplicata=False,
    nomes=None,
    fonte=None,
):
    """Monta o corpo público do PR sem UUID, texto bruto ou nomes."""
    if fonte:
        tipo = tipo or fonte.get("tipo")
        data = data or fonte.get("data")
        titulo = titulo or fonte.get("titulo")
    titulo = sanitizar_titulo(titulo, nomes)
    autoridade = autoridade or AUTORIDADE_POR_TIPO.get(tipo, "desconhecida")
    linhas = [
        "## Metadados da fonte",
        "",
        f"- **source_id:** {texto_sem_nomes(source_id, nomes)}",
        f"- **Título:** {titulo}",
        f"- **Tipo:** {texto_sem_nomes(tipo or 'desconhecido', nomes)}",
        f"- **Autoridade:** {texto_sem_nomes(autoridade, nomes)}",
        f"- **Data do documento:** {texto_sem_nomes(data or 'desconhecida', nomes)}",
        f"- **Arquivo:** {texto_sem_nomes(arquivo or '', nomes)}",
        f"- **Hash (sha256):** {texto_sem_nomes(hash_ or '', nomes)}",
        f"- **Submetido em:** {texto_sem_nomes(submetido_em or 'desconhecido', nomes)}",
        f"- **Exclusão do original:** {_data_exclusao(submetido_em, exclusao_em)} "
        f"(TTL de {RETENCAO_BRUTO_DIAS} dias)",
        "",
        "> **Envio anônimo.** O UUID do job, o texto bruto da fonte e nomes de "
        "pessoas não aparecem neste PR. A gestão revisa antes de publicar.",
        "",
        "## Fatos novos",
        "",
    ]
    fatos = _itens_texto(fatos_novos, nomes)
    linhas.extend([f"- {item}" for item in fatos] or ["- Nenhum fato novo."])
    linhas.extend(["", "## Mudanças", ""])
    mudancas_txt = _itens_texto(mudancas, nomes)
    linhas.extend([f"- {item}" for item in mudancas_txt] or ["- Nenhuma mudança."])
    linhas.extend(["", "## Contradições", ""])
    contras = _itens_texto(contradicoes, nomes)
    linhas.extend([f"- {item}" for item in contras] or ["- Nenhuma contradição."])
    linhas.extend(["", "## Lacunas", ""])
    lacunas_txt = _itens_texto(lacunas, nomes)
    linhas.extend([f"- {item}" for item in lacunas_txt] or ["- Nenhuma lacuna nova."])

    linhas.extend(["", "## Lint", "", f"- {_resumo_lint(lint)}"])

    linhas.extend(["", "## Classificação", ""])
    if isinstance(classificacao, dict):
        injecao = "sim" if classificacao.get("injecao") else "não"
        sinais = classificacao.get("sinais") or []
        linhas.append(
            f"- **Resultado:** {texto_sem_nomes(classificacao.get('resultado') or 'ok', nomes)}"
        )
        linhas.append(f"- **Injeção detectada:** {injecao}")
        linhas.append(f"- **Sinais:** {len(sinais)}")
    else:
        linhas.append("- Classificação não informada.")

    linhas.extend(
        [
            "",
            "## Nomes removidos",
            "",
            f"- Substituições exatas: {int(nomes_removidos)}",
            "",
            "## Checklist da gestão",
            "",
        ]
    )
    itens_checklist = list(checklist or CHECKLIST_GESTAO)
    if possivel_duplicata:
        itens_checklist.append(
            "Conferir possível duplicata (mesmo tipo, data e título)."
        )
    linhas.extend(f"- [ ] {item}" for item in itens_checklist)
    return "\n".join(linhas).rstrip() + "\n"


def _rodar_comando(comando, base):
    processo = subprocess.run(
        comando, cwd=str(base), capture_output=True, text=True, check=False
    )
    if processo.returncode != 0:
        detalhe = (processo.stderr or processo.stdout or "").strip()
        raise ErroPublicacao(
            f"{comando[0]} falhou com código {processo.returncode}: {detalhe}"
        )
    return processo.stdout


def _git_padrao(argumentos, base):
    return _rodar_comando(["git", *argumentos], base)


def _gh_padrao(argumentos, base):
    return _rodar_comando(["gh", *argumentos], base)


def abrir_pr(
    base,
    source_id,
    titulo,
    corpo,
    *,
    labels=None,
    nomes=None,
    git=None,
    gh=None,
):
    """Cria branch, um único commit e abre o PR com efeitos injetáveis."""
    base = Path(base)
    git = git or _git_padrao
    gh = gh or _gh_padrao
    branch = f"ingest/{source_id}"
    mensagem = f"Ingest {source_id}"
    titulo_fonte = sanitizar_titulo(titulo, nomes)
    titulo_pr = f"Ingest {source_id}: {titulo_fonte}"
    rotulos = list(labels or ["ingest", "precisa-verificacao"])

    trocou_branch = commit_feito = False
    try:
        git(["checkout", "-B", branch], base)
        trocou_branch = True
        git(["add", "--all"], base)
        git(["commit", "-m", mensagem], base)
        commit_feito = True
        git(["push", "-u", "origin", branch], base)
        argumentos_gh = [
            "pr",
            "create",
            "--title",
            titulo_pr,
            "--body",
            corpo,
            "--base",
            "main",
            "--head",
            branch,
        ]
        for rotulo in rotulos:
            argumentos_gh.extend(["--label", rotulo])
        saida = gh(argumentos_gh, base)
    except Exception:
        # Best-effort: desfaz o commit local e volta ao branch anterior para
        # que uma falha de push/PR não deixe o repositório sujo.
        if commit_feito:
            try:
                git(["reset", "--hard", "HEAD~1"], base)
            except Exception:  # noqa: BLE001 - preserva o erro original
                pass
        if trocou_branch:
            try:
                git(["checkout", "-"], base)
            except Exception:  # noqa: BLE001 - preserva o erro original
                pass
        raise
    url = next(
        (linha.strip() for linha in str(saida).splitlines() if linha.strip().startswith("http")),
        str(saida).strip(),
    )
    return {
        "branch": branch,
        "commit": mensagem,
        "titulo": titulo_pr,
        "corpo": corpo,
        "labels": rotulos,
        "url": url,
    }


def _emitir_resultado(
    status,
    motivo,
    source_id,
    *,
    atualizar_status=None,
    notificar=None,
    pr_url=None,
    evento=None,
):
    if atualizar_status is not None:
        atualizar_status(status, motivo)
    if notificar is not None:
        payload = {
            "evento": evento or ("pr_aberto" if status == "aguardando_revisao" else status),
            "source_id": source_id,
            "status": status,
            "motivo": motivo,
        }
        if pr_url:
            payload["pr_url"] = pr_url
        notificar(payload)


def _restaurar_publicacao(base, snapshot_wiki, manifesto_original, derivado):
    restaurar_wiki(base, snapshot_wiki)
    (Path(base) / "fontes/manifest.json").write_text(
        manifesto_original, encoding="utf-8"
    )
    caminho = Path(base) / derivado
    if caminho.exists():
        caminho.unlink()


def publicar(
    fonte,
    base,
    chamar_modelo,
    *,
    resultado_triagem=None,
    nomes=None,
    texto_derivado=None,
    source_id=None,
    existentes=None,
    submetido_em=None,
    agora=None,
    lint=None,
    git=None,
    gh=None,
    atualizar_status=None,
    notificar=None,
    max_tentativas=MAX_TENTATIVAS,
    possivel_duplicata=None,
    jobs=None,
):
    """Compila, grava a fonte derivada, roda o lint e abre o PR.

    A triagem é opcional: quando `resultado_triagem` chega em `quarentena` ou
    `falhou`, nada é publicado. `sem_mudancas` não grava fonte derivada, não
    entra no manifesto e não abre PR. Todos os efeitos externos são
    injetáveis (`lint`, `git`, `gh`, relógio e notificação).
    """
    base = Path(base)
    resultado_triagem = resultado_triagem or {}
    nomes = list(nomes if nomes is not None else resultado_triagem.get("nomes") or [])
    if isinstance(existentes, dict):
        existentes = list(existentes.values())
    submetido_em = submetido_em or _iso_utc(agora)

    status_triagem = resultado_triagem.get("resultado")
    if status_triagem in ("quarentena", "falhou"):
        motivo = resultado_triagem.get("motivo") or status_triagem
        _emitir_resultado(
            status_triagem,
            motivo,
            resultado_triagem.get("source_id"),
            atualizar_status=atualizar_status,
            notificar=notificar,
            evento=status_triagem,
        )
        return {
            "status": status_triagem,
            "resultado": status_triagem,
            "motivo": motivo,
            "source_id": resultado_triagem.get("source_id"),
            "pr": None,
        }

    fonte = validar_fonte(fonte)
    ids = ids_existentes(base, existentes)
    if source_id is None:
        source_id = gerar_source_id(
            fonte["tipo"], fonte["data"], ids, fonte["texto"], sufixo_sempre=True
        )
    original_derivado = (
        texto_derivado
        if texto_derivado is not None
        else resultado_triagem.get("texto_derivado")
        or fonte_derivada(fonte["texto"], nomes)
    )
    hash_ = hash_conteudo(fonte["texto"])
    if possivel_duplicata is None:
        try:
            manifesto_atual = carregar_manifesto(base)
        except (OSError, ValueError, KeyError):
            manifesto_atual = None
        possivel_duplicata = detectar_duplicata_proxima(
            fonte,
            source_id=source_id,
            manifesto=manifesto_atual,
            jobs=jobs,
        )
    snapshot_wiki = copiar_wiki(base)
    manifesto_original = (base / "fontes/manifest.json").read_text(encoding="utf-8")

    try:
        compilacao = compilar(
            fonte,
            base,
            chamar_modelo,
            source_id=source_id,
            nomes=nomes,
            max_tentativas=max_tentativas,
            lint=lint,
        )
    except ErroCompilacao as erro:
        _emitir_resultado(
            "falhou",
            erro.motivo,
            source_id,
            atualizar_status=atualizar_status,
            notificar=notificar,
            evento="falhou",
        )
        return {
            "status": "falhou",
            "resultado": "falhou",
            "motivo": erro.motivo,
            "source_id": source_id,
            "erros": list(erro.erros),
            "pr": None,
        }

    if not compilacao["operacoes"] and not compilacao["contradicoes"]:
        _emitir_resultado(
            "sem_mudancas",
            None,
            source_id,
            atualizar_status=atualizar_status,
            notificar=notificar,
            evento="sem_mudancas",
        )
        return {
            "status": "sem_mudancas",
            "resultado": "sem_mudancas",
            "motivo": None,
            "source_id": source_id,
            "pr": None,
            "compilacao": compilacao,
        }

    publicacao = preparar_publicacao(
        base,
        fonte,
        source_id,
        submetido_em,
        nomes=nomes,
        texto_derivado=original_derivado,
        hash_=hash_,
    )
    if lint is None:
        from caex.conhecimento.lint import revisar

        lint = revisar
    resultado_lint = normalizar_lint(lint(base))
    erros_lint = erros_de_lint(resultado_lint, source_id)
    if erros_lint:
        _restaurar_publicacao(
            base, snapshot_wiki, manifesto_original, publicacao["arquivo"]
        )
        _emitir_resultado(
            "falhou",
            "lint",
            source_id,
            atualizar_status=atualizar_status,
            notificar=notificar,
            evento="falhou",
        )
        return {
            "status": "falhou",
            "resultado": "falhou",
            "motivo": "lint",
            "source_id": source_id,
            "erros": erros_lint,
            "pr": None,
        }

    nomes_removidos = contar_substituicoes(fonte["texto"], nomes)
    corpo = montar_corpo_pr(
        source_id=source_id,
        titulo=fonte["titulo"],
        tipo=fonte["tipo"],
        autoridade=AUTORIDADE_POR_TIPO[fonte["tipo"]],
        data=fonte["data"],
        arquivo=publicacao["arquivo"],
        hash_=hash_,
        submetido_em=submetido_em,
        nomes_removidos=nomes_removidos,
        classificacao=resultado_triagem,
        lint=resultado_lint,
        fatos_novos=compilacao["fatos_novos"],
        mudancas=compilacao["mudancas"],
        contradicoes=compilacao["contradicoes"],
        lacunas=compilacao["lacunas"],
        possivel_duplicata=possivel_duplicata,
        nomes=nomes,
    )
    rotulos = ["ingest", "precisa-verificacao"]
    if possivel_duplicata:
        rotulos.append("possivel-duplicata")
    try:
        pr = abrir_pr(
            base,
            source_id,
            fonte["titulo"],
            corpo,
            labels=rotulos,
            nomes=nomes,
            git=git,
            gh=gh,
        )
    except ErroPublicacao as erro:
        _restaurar_publicacao(
            base, snapshot_wiki, manifesto_original, publicacao["arquivo"]
        )
        _emitir_resultado(
            "falhou",
            "infra",
            source_id,
            atualizar_status=atualizar_status,
            notificar=notificar,
            evento="falhou",
        )
        return {
            "status": "falhou",
            "resultado": "falhou",
            "motivo": "infra",
            "source_id": source_id,
            "erros": [str(erro)],
            "pr": None,
        }
    except Exception:
        _restaurar_publicacao(
            base, snapshot_wiki, manifesto_original, publicacao["arquivo"]
        )
        raise

    _emitir_resultado(
        "aguardando_revisao",
        None,
        source_id,
        atualizar_status=atualizar_status,
        notificar=notificar,
        pr_url=pr.get("url"),
        evento="pr_aberto",
    )
    return {
        "status": "aguardando_revisao",
        "resultado": "aguardando_revisao",
        "motivo": None,
        "source_id": source_id,
        "pr": pr,
        "publicacao": publicacao,
        "compilacao": compilacao,
        "nomes_removidos": nomes_removidos,
        "lint": resultado_lint,
    }
