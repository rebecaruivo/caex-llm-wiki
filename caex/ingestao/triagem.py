"""Triagem em lote da saída do organizador: injeção, nomes e dados pessoais.

Reaproveita a triagem do site (`privacidade.triar`) fonte a fonte. O que este módulo
acrescenta para o lote:

- textos longos (regimentos, manuais) são lidos em pedaços, porque o classificador
  só vê o que cabe na chamada; os nomes de todos os pedaços valem para o texto inteiro;
- o código confere o modelo: depois da troca, nenhum nome detectado pode sobrar, e
  rótulos de fala no começo de linha ("Iris: ...") que não foram trocados viram aviso
  para revisão humana;
- nome também sai do título, da origem e do nome do arquivo;
- duas fases: o modelo só detecta (e o resultado fica em cache); a troca é do código.
  Editou a lista? Rodar de novo refaz a troca sem chamar o modelo;
- lista de nomes do lote: um nome achado em qualquer fonte é trocado em todas, junto
  com os da lista manual (entrada/nomes.txt), menos as exceções (entrada/nao-sao-nomes.txt);
- e-mail, telefone, RA e CPF viram marcadores; e-mail institucional fica, salvo se tiver nome;
- o relatório não guarda os nomes trocados. Os nomes ficam só em arquivos privados de
  entrada/ (cache e listas), que o git e a Vercel ignoram.

A saída fica em entrada/triado/ (ignorada pelo git). Nada vai para fontes/ sem revisão.
"""
import json
import re
from collections import Counter
from pathlib import Path

from caex.ingestao import config as config_ingestao

from caex.ingestao import privacidade
from caex.ingestao.organizador import slug

TAMANHO_PEDACO = 12_000
CABECALHO = re.compile(r"\A<!-- organizador\n(.*?)\n-->\n", re.S)
# "Iris: texto" ou "Iris - Eventos: texto" no começo da linha
ROTULO_FALA = re.compile(r"^\s*[-•*]?\s*([A-ZÁÉÍÓÚÂÊÔÃÕÇ][a-záéíóúâêôãõçü]{2,})(?:\s*[-–]\s*[\wÀ-ú ]{1,25})?\s*:", re.M)
NAO_SAO_NOMES = {
    "ata", "data", "local", "horário", "horario", "presentes", "pauta", "pautas", "informes", "repasses",
    "mediação", "mediacao", "encaminhamentos", "encaminhamento", "proposta", "propostas", "obs", "observação",
    "observacao", "início", "inicio", "fim", "término", "termino", "assunto", "objetivo", "resumo", "mesa",
    "ausentes", "convidados", "deliberação", "deliberacao", "votação", "votacao", "resultado", "fala", "falas",
    "artigo", "parágrafo", "paragrafo", "inciso", "capítulo", "capitulo", "seção", "secao", "título", "titulo",
    "anexo", "nota", "notas", "considerando", "resolve", "art", "item", "itens", "tema", "temas", "link", "links",
    "email", "contato", "telefone", "endereço", "endereco", "universidade", "instituto", "dce", "caex",
    "reitoria", "diretoria", "congregação", "congregacao", "conselho", "comissão", "comissao", "ponto", "pontos",
    "dúvidas", "duvidas", "aprovado", "aprovada", "contra", "abstenção", "abstencao", "favor", "total", "quórum",
    "quorum", "importante", "atenção", "atencao", "parte", "partes", "pergunta", "perguntas", "resposta",
    "respostas", "titular", "titulares", "suplente", "suplentes", "representante", "representantes",
    "membro", "membros", "coordenador", "coordenadora", "secretário", "secretaria", "presidente", "sim", "não", "nao", "segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo",
}


def ler_organizado(arquivo):
    """Cabeçalho (JSON) e texto de um arquivo de entrada/organizado/."""
    texto = Path(arquivo).read_text(encoding="utf-8")
    m = CABECALHO.match(texto)
    if not m:
        return {}, texto.strip()
    return json.loads(m.group(1)), texto[m.end():].strip()


def pedacos(texto, tamanho=TAMANHO_PEDACO):
    """Corta em pedaços de até `tamanho` caracteres, preferindo fim de linha."""
    partes, inicio = [], 0
    while inicio < len(texto):
        fim = min(inicio + tamanho, len(texto))
        if fim < len(texto):
            quebra = texto.rfind("\n", inicio + tamanho // 2, fim)
            fim = quebra + 1 if quebra > 0 else fim
        partes.append(texto[inicio:fim])
        inicio = fim
    return partes or [""]


def palavras_em_minuscula(textos):
    """Palavras que aparecem em minúscula em algum lugar do lote ("curso", "geral", "tarde")."""
    return {p for t in textos for p in re.findall(r"(?<!\w)[a-záéíóúâêôãõçü]+(?!\w)", t)}


def rotulos_suspeitos(texto, minusculas=frozenset()):
    """Rótulos de fala que parecem nome e continuam no texto depois da troca.

    Palavra que aparece em minúscula em algum lugar do lote é palavra comum
    ("Cronograma:", "Geografia:"); nome de pessoa quase nunca aparece assim.
    """
    achados = {m.group(1) for m in ROTULO_FALA.finditer(texto)}
    return sorted(a for a in achados if a.lower() not in NAO_SAO_NOMES and a.lower() not in minusculas)


def tirar_nome_do_arquivo(arquivo, nomes):
    """Nome de arquivo sem nenhum nome de pessoa da lista."""
    for nome in sorted(nomes, key=len, reverse=True):
        s = slug(nome, 200)
        if len(s) >= 3:
            arquivo = re.sub(rf"(?<![a-z0-9]){re.escape(s)}(?![a-z0-9])", "nome-removido", arquivo)
    return arquivo


# ---------- lista de nomes ----------

def ler_lista(caminho):
    """Um nome por linha; linhas vazias e começadas por # são ignoradas."""
    caminho = Path(caminho)
    if not caminho.exists():
        return set()
    return {l.strip() for l in caminho.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")}


def lista_global(cache, manual=(), excecoes=()):
    """Nomes que o modelo achou em qualquer fonte + os da lista manual, menos as exceções.

    Nome com menos de 3 letras não entra: troca "Bi" ou "Lu" em todo o lote daria
    falso positivo demais. Exceção compara sem caixa ("primavera" tira "Primavera" e "PRIMAVERA").
    """
    fora = {e.lower() for e in excecoes}
    nomes = set(manual)
    for item in cache.values():
        if item.get("status") == "ok":
            nomes.update(item.get("nomes") or [])
    return sorted(n for n in nomes if len(n) >= 3 and n.lower() not in fora)


# ---------- e-mail, telefone, RA, CPF ----------

def remover_pii(texto, nomes=()):
    """Troca dado pessoal por marcador. E-mail institucional fica, salvo se tiver nome de pessoa."""
    total = 0
    slugs = [slug(n, 200).replace("-", "") for n in nomes if len(n) >= 3]

    def trocar_email(m):
        nonlocal total
        email = m.group(0)
        usuario = slug(email.split("@")[0], 200).replace("-", "")
        if privacidade.email_institucional(email) and not any(s and s in usuario for s in slugs):
            return email
        total += 1
        return "[e-mail removido]"

    texto = re.sub(config_ingestao.PII_REGEX["email"], trocar_email, texto)
    for rotulo, marcador in (("cpf", "[CPF removido]"), ("telefone", "[telefone removido]"), ("ra", "RA [removido]")):
        texto, n = re.subn(config_ingestao.PII_REGEX[rotulo], marcador, texto, flags=re.IGNORECASE if rotulo == "ra" else 0)
        total += n
    return texto, total


# ---------- as duas fases ----------

def detectar(cabecalho, corpo, chamar_modelo):
    """Fase 1 (modelo): injeção e nomes, pedaço por pedaço. Devolve (status, motivo, nomes)."""
    titulo = cabecalho.get("titulo", "")
    nomes = set()
    ultimo_erro = []

    def chamar_e_guardar_erro(prompt):
        try:
            resposta = chamar_modelo(prompt)
            ultimo_erro.append(f"resposta fora do formato: {str(resposta)[:150]}")  # apagado se der certo
            return resposta
        except Exception as erro:  # privacidade.triar engole o erro; guardamos a mensagem para o relatório
            ultimo_erro.append(f"{type(erro).__name__}: {str(erro)[:200]}")
            raise

    for parte in pedacos(corpo):
        ultimo_erro.clear()
        r = privacidade.triar(titulo, parte, chamar_e_guardar_erro)
        if r["resultado"] != "ok":
            motivo = r["motivo"] + (f" ({ultimo_erro[-1]})" if ultimo_erro else "")
            return r["resultado"], motivo, []
        nomes.update(r["nomes"] or [])
    return "ok", None, sorted(nomes)


def _proteger(texto, frases):
    """Esconde frases que contêm um nome mas não são pessoa ("Auditório Iris Modelo", nome de um prédio)."""
    guardadas = []
    for frase in sorted(frases, key=len, reverse=True):
        if len(frase) > 3 and frase in texto:
            guardadas.append(frase)
            texto = texto.replace(frase, f"\x00{len(guardadas) - 1}\x00")
    return texto, guardadas


def _devolver(texto, guardadas):
    for i, frase in enumerate(guardadas):
        texto = texto.replace(f"\x00{i}\x00", frase)
    return texto


def anonimizar(cabecalho, corpo, nomes, minusculas=frozenset(), protegidas=()):
    """Fase 2 (só código): troca nomes e dado pessoal e confere o que sobrou.

    `protegidas` (as exceções) ficam intactas mesmo que contenham um nome da lista.
    """
    corpo, guardadas = _proteger(corpo, protegidas)
    # Filtro barato antes das regex: a regra de nome só casa a forma exata ou em maiúsculas.
    alvo = f"{corpo}\n{cabecalho.get('titulo', '')}\n{cabecalho.get('origem', '')}\n{cabecalho.get('resumo', '')}"
    todos = nomes  # e-mail institucional com nome sai mesmo que o nome não apareça escrito no texto
    nomes = [n for n in nomes if n in alvo or n.upper() in alvo]
    texto, trocas = privacidade.substituir_nomes_contando(corpo, nomes)
    texto, trocas_pii = remover_pii(texto, todos)
    if privacidade.contem_nome(texto, nomes):  # não deveria acontecer: a troca usa a mesma regra
        raise RuntimeError("nome sobrou depois da troca")
    texto = _devolver(texto, guardadas)
    avisos = []
    suspeitos = rotulos_suspeitos(texto, minusculas)
    if suspeitos:
        avisos.append(f"{len(suspeitos)} rótulo(s) de fala que parecem nome e não foram trocados")
    pii = privacidade.detectar_pii(texto)
    if pii:
        avisos.append(f"dado pessoal que sobrou: {', '.join(pii)}")
    novo = dict(cabecalho)
    novo["titulo"] = privacidade.sanitizar_titulo(cabecalho.get("titulo", ""), nomes)
    for campo in ("origem", "resumo"):
        if novo.get(campo):
            novo[campo] = remover_pii(privacidade.remover_nomes(novo[campo], nomes), todos)[0]
    novo["triagem"] = {"trocas_de_nome": trocas, "trocas_de_dado_pessoal": trocas_pii, "avisos": avisos}
    return texto, novo, avisos, trocas, trocas_pii, suspeitos


def triar_pasta(pasta, saida, chamar_modelo, cache=None, manual=(), excecoes=(), ao_avancar=None, so_aplicar=False):
    """Fase 1 em cada fonte que ainda não está no cache; depois fase 2 em todas, com a lista global.

    `cache` (chave -> status, motivo, nomes) é privado: fica em entrada/, fora do git.
    Rodar de novo depois de editar a lista manual refaz só a fase 2, sem chamar o modelo.
    Se a cota diária da API acabar, a fase 1 para e o resto fica "pendente".
    """
    pasta, saida = Path(pasta), Path(saida)
    saida.mkdir(parents=True, exist_ok=True)
    cache = dict(cache or {})
    arquivos = sorted(a for a in pasta.glob("*.md") if not a.name.startswith("relatorio"))
    fontes, parar = [], so_aplicar
    for i, arquivo in enumerate(arquivos, 1):
        cab, corpo = ler_organizado(arquivo)
        chave = cab.get("impressao") or arquivo.name
        fontes.append((arquivo, cab, corpo, chave))
        if cache.get(chave, {}).get("status") in ("ok", "quarentena") or parar:
            continue
        status, motivo, nomes = detectar(cab, corpo, chamar_modelo)
        cache[chave] = {"status": status, "motivo": motivo, "nomes": nomes}
        if ao_avancar:
            ao_avancar(i, len(arquivos), status, motivo, len(nomes))
        if motivo and "cota diária" in motivo:
            parar = True

    for antigo in saida.glob("*.md"):
        if not antigo.name.startswith("relatorio"):
            antigo.unlink()
    nomes = lista_global(cache, manual, excecoes)
    minusculas = palavras_em_minuscula(corpo for _, _, corpo, _ in fontes)
    minusculas |= {e.lower() for e in excecoes}  # o que você disse que não é nome não volta como aviso
    linhas, contagem = [], Counter()
    for arquivo, cab, corpo, chave in fontes:
        item = cache.get(chave) or {"status": "pendente", "motivo": "cota diária: rode de novo amanhã", "nomes": []}
        linha = {"chave": chave, "status": item["status"], "motivo": item.get("motivo"), "tipo": cab.get("tipo"),
                 "data": cab.get("data"), "nomes": len(item.get("nomes") or []), "trocas": 0, "trocas_pii": 0,
                 "avisos": [], "arquivo": arquivo.name}
        if item["status"] == "ok":
            texto, novo, avisos, trocas, trocas_pii, suspeitos = anonimizar(cab, corpo, nomes, minusculas, excecoes)
            nome_arquivo = tirar_nome_do_arquivo(arquivo.name, nomes)
            linha.update(arquivo=nome_arquivo, trocas=trocas, trocas_pii=trocas_pii, avisos=avisos, suspeitos=suspeitos)
            conteudo = ["<!-- triagem", json.dumps(novo, ensure_ascii=False, indent=1), "-->", "", texto, ""]
            (saida / nome_arquivo).write_text("\n".join(conteudo), encoding="utf-8")
        linhas.append(linha)
        contagem[linha["status"]] += 1
    return linhas, contagem, cache, len(nomes)


def relatorio_md(linhas, contagem, custo, quando, tamanho_lista):
    """Relatório da triagem para revisão humana (sem os nomes trocados)."""
    md = [f"# Relatório da triagem · {quando}", "",
          "Nomes trocados por `[nome removido]`; e-mail, telefone, RA e CPF por marcadores. "
          "Este relatório não guarda os nomes trocados.",
          "A coluna \"Rótulos a conferir\" mostra palavras no começo de fala que podem ser nomes que escaparam: "
          "se forem, ponha em `entrada/nomes.txt`; se não forem, em `entrada/nao-sao-nomes.txt`, e rode de novo.", "",
          "| | |", "|---|---|",
          f"| Fontes prontas para revisão | {contagem['ok']} |",
          f"| Em quarentena (possível injeção) | {contagem['quarentena']} |",
          f"| Falharam (refazer) | {contagem['falhou']} |",
          f"| Pendentes (cota diária da API) | {contagem['pendente']} |",
          f"| Nomes na lista do lote | {tamanho_lista} |",
          f"| Nomes trocados (ocorrências) | {sum(l['trocas'] for l in linhas)} |",
          f"| Dados pessoais trocados | {sum(l['trocas_pii'] for l in linhas)} |",
          f"| Prontas sem aviso | {sum(1 for l in linhas if l['status'] == 'ok' and not l['avisos'])} |",
          f"| Custo desta rodada | US$ {custo['total_usd']:.4f} |", ""]
    revisar = [l for l in linhas if l["status"] != "ok" or l["avisos"]]
    if revisar:
        md += ["## Para revisar primeiro", "", "| Arquivo | Situação | Avisos | Rótulos a conferir |", "|---|---|---|---|"]
        for l in revisar:
            situacao = l["status"] + (f" ({l['motivo']})" if l.get("motivo") else "")
            md.append(f"| {l['arquivo']} | {situacao} | {'; '.join(l['avisos'])} | {', '.join(l.get('suspeitos') or [])} |")
        md.append("")
    md += ["## Todas as prontas", "", "| Arquivo | Tipo | Data | Nomes achados pelo modelo | Trocas de nome | Dados pessoais |",
           "|---|---|---|---|---|---|"]
    for l in linhas:
        if l["status"] == "ok":
            md.append(f"| {l['arquivo']} | {l['tipo']} | {l.get('data') or '—'} | {l['nomes']} | {l['trocas']} | {l['trocas_pii']} |")
    return "\n".join(md) + "\n"
