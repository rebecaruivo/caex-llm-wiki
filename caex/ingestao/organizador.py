"""Organizador: transforma um compilado bagunçado em fontes individuais prontas para a triagem.

Passos:
1. extrair (extrair.py): qualquer formato vira texto; mídia é ignorada;
2. duplicatas exatas: mesmo texto normalizado aparece uma vez só;
3. dividir: o modelo barato aponta onde começa cada documento dentro de um arquivo
   (um PDF com cinco atas vira cinco fontes) e sugere título, tipo e data.
   O código confere: cada início apontado precisa existir no texto, palavra por palavra.
   Conversa de WhatsApp não passa pelo modelo (custo zero): é uma fonte só, tipo conversa;
4. duplicatas parecidas: o mesmo documento em duas versões (ou repetido dentro de um
   compilado) é marcado, e fica a versão mais completa;
5. já existe?: data e tipo batendo com uma fonte do manifesto viram um aviso;
6. gravar em entrada/organizado/ (pasta ignorada pelo git: o texto ainda tem nomes)
   e um relatório com contagens e custo por documento.

O organizador não anonimiza nem compila: isso é do moderador e do compilador, depois.
A autoridade é só sugerida; quem confirma é uma pessoa.
"""
import json
import re
import unicodedata
from datetime import date
from pathlib import Path

from caex.ingestao import extrair
from caex.comum import caminhos

TIPOS = ("ata-assembleia", "ata-reuniao", "comunicado", "oficial", "relato", "conversa", "outro")
AUTORIDADE_SUGERIDA = {"ata-assembleia": "ca-deliberativa", "ata-reuniao": "ca-deliberativa",
                       "comunicado": "ca-operacional", "oficial": "oficial", "relato": "relato",
                       "conversa": "conversa", "outro": None}
MAX_CARACTERES_CHAMADA = 40_000
DATA_BR = re.compile(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})\b")


def slug(texto, tamanho=50):
    """Texto sem acento, em minúsculas e com hífens, para nome de arquivo."""
    s = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:tamanho] or "sem-titulo"


def _data_iso(valor):
    try:
        return date.fromisoformat(str(valor)[:10]).isoformat()
    except (TypeError, ValueError):
        return None


def primeira_data(texto, ultima=False):
    """Primeira (ou última) data dd/mm/aaaa do texto em AAAA-MM-DD, ou None."""
    datas = []
    for d, m, a in DATA_BR.findall(texto):
        ano = int(a) + 2000 if len(a) == 2 else int(a)
        try:
            datas.append(date(ano, int(m), int(d)))
        except ValueError:
            continue
    if not datas:
        return None
    return (datas[-1] if ultima else datas[0]).isoformat()


def _blocos(texto, limite=MAX_CARACTERES_CHAMADA):
    """Corta textos longos em blocos no fim de um parágrafo, para caber numa chamada."""
    blocos, inicio = [], 0
    while inicio < len(texto):
        fim = min(len(texto), inicio + limite)
        if fim < len(texto):
            quebra = texto.rfind("\n\n", inicio + limite // 2, fim)
            fim = quebra if quebra != -1 else fim
        blocos.append((inicio, texto[inicio:fim]))
        inicio = fim
    return blocos


def localizar(texto, inicio):
    """Posição de `inicio` no texto, tolerando diferença de espaços e quebras de linha."""
    inicio = inicio.strip()
    if len(inicio) < 15:
        return None
    pos = texto.find(inicio)
    if pos != -1:
        return pos
    palavras = inicio.split()
    if len(palavras) < 3:
        return None
    achado = re.search(r"\s+".join(re.escape(p) for p in palavras), texto)
    return achado.start() if achado else None


def dividir(doc, llm, modelo, prompt):
    """Pede ao modelo os inícios de cada documento e corta o texto no código."""
    texto = doc["texto"]
    cortes, invalidos = [], 0
    for deslocamento, bloco in _blocos(texto):
        resposta = llm(prompt.replace("{{origem}}", doc["origem"]).replace("{{texto}}", bloco), modelo, "organizador")
        for seg in resposta.get("documentos", [])[:50]:
            pos = localizar(bloco, str(seg.get("inicio", "")))
            if pos is None:
                invalidos += 1
                continue
            tipo = seg.get("tipo") if seg.get("tipo") in TIPOS else "outro"
            cortes.append({"pos": deslocamento + pos, "titulo": str(seg.get("titulo", ""))[:120], "tipo": tipo,
                           "data": _data_iso(seg.get("data")), "resumo": str(seg.get("resumo", ""))[:300]})
    cortes = sorted({c["pos"]: c for c in cortes}.values(), key=lambda c: c["pos"])
    if not cortes:
        return [_segmento_inteiro(doc, "não foi possível dividir: tratado como um documento só")], invalidos
    segmentos = []
    if cortes[0]["pos"] > 300:  # texto antes do primeiro documento apontado
        segmentos.append({**_base(doc), "titulo": "Trecho inicial sem título", "tipo": "outro",
                          "data": primeira_data(texto[:cortes[0]["pos"]]), "resumo": "",
                          "texto": texto[:cortes[0]["pos"]].strip(), "aviso": "trecho antes do primeiro documento"})
    for i, c in enumerate(cortes):
        fim = cortes[i + 1]["pos"] if i + 1 < len(cortes) else len(texto)
        trecho = texto[c["pos"]:fim].strip()
        if len(extrair.normalizar(trecho)) < 40:
            continue
        segmentos.append({**_base(doc), "titulo": c["titulo"] or doc["origem"], "tipo": c["tipo"],
                          "data": c["data"] or primeira_data(trecho), "resumo": c["resumo"], "texto": trecho})
    return segmentos, invalidos


def _base(doc):
    return {"origem": doc["origem"], "formato": doc["formato"]}


def _segmento_inteiro(doc, aviso=None):
    nome = Path(doc["origem"]).stem
    if doc["formato"] == "whatsapp":
        tipo, data_ = "conversa", primeira_data(doc["texto"], ultima=True)
    else:
        tipo = "ata-reuniao" if re.search(r"\batas?\b", nome, re.I) and re.search(r"reuni", nome, re.I) else (
            "ata-assembleia" if re.search(r"\batas?\b", nome, re.I) else "outro")
        data_ = primeira_data(nome) or primeira_data(doc["texto"][:2000])
    seg = {**_base(doc), "titulo": nome, "tipo": tipo, "data": data_, "resumo": "", "texto": doc["texto"]}
    if aviso:
        seg["aviso"] = aviso
    return seg


def marcar_duplicatas(segmentos, limite_sim=0.8, limite_contido=0.9):
    """Marca o menos completo de cada par parecido (guarda o índice do que fica em "_dup").

    A versão que fica herda tipo, título e data das cópias quando ela mesma não os tem:
    a mais completa nem sempre é a mais bem rotulada.
    """
    marcados = 0
    ordem = sorted(range(len(segmentos)), key=lambda i: -len(segmentos[i]["texto"]))
    for posicao, i in enumerate(ordem):
        if "_dup" in segmentos[i]:
            continue
        for j in ordem[posicao + 1:]:
            if "_dup" in segmentos[j]:
                continue
            a, b = segmentos[i]["texto"], segmentos[j]["texto"]
            mesma_coisa = extrair.similaridade(a, b) >= limite_sim
            if mesma_coisa or extrair.contido(b, a) >= limite_contido:
                segmentos[j]["_dup"] = i
                fica, copia = segmentos[i], segmentos[j]
                if not mesma_coisa:
                    marcados += 1
                    continue  # a cópia é só um trecho de um compilado maior: o compilado não herda a identidade dela
                if fica["tipo"] == "outro" and copia["tipo"] != "outro":
                    fica["tipo"], fica["titulo"] = copia["tipo"], copia["titulo"]
                if not fica.get("data") and copia.get("data"):
                    fica["data"] = copia["data"]
                marcados += 1
    return marcados


def marcar_existentes(segmentos, manifesto):
    """Mesma data e mesma família de tipo que uma fonte já registrada: provável repetição."""
    familia = {"ata-assembleia": "ata", "ata-reuniao": "ata", "comunicado": "comunicado", "conversa": "conversa"}
    por_data = {}
    for f in manifesto.get("fontes", []):
        tipo_f = "ata" if f.get("tipo", "").startswith("ata") else f.get("tipo")
        por_data.setdefault((f.get("data"), tipo_f), []).append(f["id"])
    avisos = 0
    for s in segmentos:
        if s.get("duplicata_de"):
            continue
        ids = por_data.get((s.get("data"), familia.get(s["tipo"], s["tipo"])))
        if ids and s["tipo"] != "conversa":
            s["possivelmente_ja_existe"] = ids
            avisos += 1
    return avisos


def organizar(documentos, llm=None, modelo=None, base=None, manifesto=None):
    """Recebe a saída do extrair e devolve (segmentos, estatísticas). Não grava nada."""
    vistos, unicos, exatas = set(), [], 0
    for doc in documentos:
        if doc["impressao"] in vistos:
            exatas += 1
            continue
        vistos.add(doc["impressao"])
        unicos.append(doc)

    prompt = caminhos.prompt("organizador") if llm else None
    segmentos, invalidos, falhas = [], 0, []
    for doc in unicos:
        if llm is None or doc["formato"] == "whatsapp":
            segmentos.append(_segmento_inteiro(doc))
            continue
        try:
            partes, inv = dividir(doc, llm, modelo, prompt)
            segmentos.extend(partes)
            invalidos += inv
        except Exception as erro:  # um documento ruim não derruba o lote
            falhas.append({"origem": doc["origem"], "erro": str(erro)[:200]})
            segmentos.append(_segmento_inteiro(doc, "o modelo falhou: tratado como um documento só"))

    parecidas = marcar_duplicatas(segmentos)
    usados = set()
    for s in segmentos:
        nome = f"{s['data'] or 'sem-data'}_{s['tipo']}_{slug(s['titulo'])}"
        candidato, n = nome, 2
        while candidato in usados:
            candidato, n = f"{nome}-{n}", n + 1
        usados.add(candidato)
        s["arquivo"] = candidato + ".md"
        s["autoridade_sugerida"] = AUTORIDADE_SUGERIDA[s["tipo"]]
        s["impressao"] = extrair.impressao(s["texto"])

    for s in segmentos:
        if "_dup" in s:
            s["duplicata_de"] = segmentos[s.pop("_dup")]["arquivo"]
    existentes = marcar_existentes(segmentos, manifesto or {})
    por_tipo = {}
    for s in segmentos:
        if not s.get("duplicata_de"):
            por_tipo[s["tipo"]] = por_tipo.get(s["tipo"], 0) + 1
    return segmentos, {
        "arquivos_lidos": len(documentos),
        "duplicatas_exatas": exatas,
        "segmentos": len(segmentos),
        "duplicatas_parecidas": parecidas,
        "possivelmente_ja_existem": existentes,
        "uteis": sum(1 for s in segmentos if not s.get("duplicata_de")),
        "sem_data": sum(1 for s in segmentos if not s.get("data") and not s.get("duplicata_de")),
        "por_tipo": por_tipo,
        "inicios_invalidos_descartados": invalidos,
        "falhas_do_modelo": falhas,
    }


def limpar_saida(pasta):
    """Apaga a saída de uma rodada anterior (só os .md que o próprio organizador gravou).

    Sem isso, rodadas seguidas com nomes de arquivo diferentes se misturam na mesma pasta.
    """
    pasta = Path(pasta)
    apagados = 0
    for arquivo in list(pasta.glob("*.md")) + list((pasta / "duplicatas").glob("*.md")):
        with arquivo.open(encoding="utf-8", errors="ignore") as f:
            if f.read(20).startswith("<!-- organizador"):
                arquivo.unlink()
                apagados += 1
    return apagados


def gravar(segmentos, pasta):
    """Grava cada fonte útil num .md com cabeçalho. Duplicatas vão para a subpasta duplicatas/."""
    pasta = Path(pasta)
    (pasta / "duplicatas").mkdir(parents=True, exist_ok=True)
    for s in segmentos:
        destino = pasta / "duplicatas" / s["arquivo"] if s.get("duplicata_de") else pasta / s["arquivo"]
        cabecalho = {k: s.get(k) for k in ("titulo", "tipo", "data", "autoridade_sugerida", "origem", "formato",
                                          "resumo", "aviso", "duplicata_de", "possivelmente_ja_existe", "impressao")
                     if s.get(k)}
        linhas = ["<!-- organizador", json.dumps(cabecalho, ensure_ascii=False, indent=1), "-->", "", s["texto"], ""]
        destino.write_text("\n".join(linhas), encoding="utf-8")
