"""Compilação em lote: das fontes triadas para as páginas da wiki.

Duas etapas, com revisão humana no meio:

1. plano (sem modelo, custo zero): agrupa as fontes triadas por assunto e ano, sugere
   tipo e autoridade, corta as grandes em partes e estima o custo. Grava
   entrada/compilacao/plano.json, que você pode editar (autoridade, incluir).
2. rodar (modelo forte): fonte por fonte, em ordem de data, registra a fonte em
   fontes/ e no manifesto e chama o compilador do site (compilador.compilar), que
   valida as operações, roda o lint, tenta de novo com os erros e desfaz tudo se falhar.

O que muda em relação ao site:
- contexto: em vez da wiki inteira, vão o índice e as páginas mais parecidas com a fonte;
- fonte grande vai em partes de até 40 mil caracteres, todas com o mesmo ID;
- fonte sem data fica fora por padrão: sem data, a regra de substituição (a fonte mais
  nova vence) não funciona, e inventar data seria pior;
- a cota diária da API para o lote; rodar de novo continua de onde parou.
"""
import json
import re
from collections import Counter
from datetime import date
from pathlib import Path

from caex.conhecimento import palavras
from caex.ingestao import compilador
from caex.ingestao import paginas
from caex.ingestao import config as config_ingestao
from caex.ingestao import erros
from caex.ingestao import manifesto
from caex.comum import caminhos

TAMANHO_PARTE = 40_000
PAGINAS_NO_CONTEXTO = 6
CABECALHO = re.compile(r"\A<!-- triagem\n(.*?)\n-->\n", re.S)
NORMA = re.compile(r"\b(regimento|estatuto|resolu[cç][aã]o|portaria|manual|pdi|edital|instru[cç][aã]o normativa|"
                   r"comunicado|deliberação|lei)\b", re.I)
OFICIO = re.compile(r"^\s*(of[ií]cio|carta|abaixo[- ]assinado|nota)\b", re.I)
# ---------- leitura e plano ----------

def ler_triada(arquivo):
    """Cabeçalho (JSON) e texto de um arquivo de entrada/triado/."""
    texto = Path(arquivo).read_text(encoding="utf-8")
    m = CABECALHO.match(texto)
    if not m:
        return None, None
    return json.loads(m.group(1)), texto[m.end():].strip()


def tipo_e_autoridade(cab):
    """Tipo do lote e autoridade sugeridos a partir do que o organizador achou."""
    tipo, titulo, origem = cab.get("tipo") or "outro", cab.get("titulo") or "", cab.get("origem") or ""
    if tipo in ("ata-assembleia", "ata-reuniao"):
        return "ata", "ca-deliberativa"
    # O organizador chama de "oficial" também o ofício que o próprio CA escreveu.
    if OFICIO.search(titulo):
        return "comunicado", "ca-operacional"
    # Norma da universidade: pela pasta "Normas" ou pelo título (regimento, estatuto, portaria...),
    # mesmo quando o organizador não acertou o tipo.
    nome_arquivo = origem.rsplit("/", 1)[-1]
    if "/Normas/" in origem or (NORMA.search(titulo) or NORMA.search(nome_arquivo.replace("_", " "))) \
            and (tipo == "oficial" or re.search(r"universidade|reitoria", f"{titulo} {origem}", re.I)):
        return "oficial", "oficial"
    if tipo in ("oficial", "comunicado"):
        return "comunicado", "ca-operacional"
    return "outro", "relato"


def grupo_de(cab, tipo):
    """Grupo do plano: normas e documentos oficiais, representações discentes, ano do documento ou sem-data."""
    origem = cab.get("origem") or ""
    if tipo == "oficial" or "/Normas/" in origem:
        return "normas-e-documentos"
    if "Representa" in origem:
        return "representacoes-discentes"
    data = cab.get("data") or ""
    return data[:4] if re.match(r"\d{4}-\d{2}-\d{2}$", data) else "sem-data"


def partes(texto, tamanho=TAMANHO_PARTE):
    """Corta em partes de até `tamanho` caracteres, preferindo fim de parágrafo e de linha."""
    resultado, inicio = [], 0
    while inicio < len(texto):
        fim = min(inicio + tamanho, len(texto))
        if fim < len(texto):
            quebra = texto.rfind("\n\n", inicio + tamanho // 2, fim)
            if quebra <= 0:
                quebra = texto.rfind("\n", inicio + tamanho // 2, fim)
            fim = quebra + 1 if quebra > 0 else fim
        resultado.append(texto[inicio:fim].strip())
        inicio = fim
    return [p for p in resultado if p] or [texto]


def data_valida(valor):
    """True se o valor é uma data AAAA-MM-DD."""
    try:
        date.fromisoformat(str(valor))
        return True
    except ValueError:
        return False


def montar_plano(pasta_triada, estimar=None, plano_antigo=None):
    """Lista o que será compilado. `estimar(chars_entrada, partes) -> US$` é opcional.

    Edições suas no plano antigo (autoridade, tipo, incluir, data) são mantidas.
    """
    antigos = {i["arquivo"]: i for i in (plano_antigo or {}).get("fontes", [])}
    itens = []
    for arquivo in sorted(Path(pasta_triada).glob("*.md")):
        cab, texto = ler_triada(arquivo)
        if cab is None:
            continue
        tipo, autoridade = tipo_e_autoridade(cab)
        data = cab.get("data") if data_valida(cab.get("data")) else None
        item = {"arquivo": arquivo.name, "titulo": cab.get("titulo") or arquivo.stem, "grupo": grupo_de(cab, tipo),
                "tipo": tipo, "autoridade": autoridade, "data": data, "caracteres": len(texto),
                "partes": len(partes(texto)), "incluir": bool(data),
                "motivo_fora": None if data else "sem data: ponha a data aqui (AAAA-MM-DD) e incluir: true",
                "origem": cab.get("origem"), "status": "pendente", "id": None, "erros": []}
        antigo = antigos.get(arquivo.name)
        if antigo:
            for campo in ("tipo", "autoridade", "incluir", "data", "status", "id", "erros", "motivo_fora"):
                item[campo] = antigo.get(campo, item[campo])
            item["grupo"] = grupo_de({**cab, "data": item["data"]}, item["tipo"])
        itens.append(item)
    ordem = {"normas-e-documentos": "0", "representacoes-discentes": "z1", "sem-data": "z2"}
    itens.sort(key=lambda i: (ordem.get(i["grupo"], i["grupo"]), i["data"] or "9999", i["arquivo"]))
    plano = {"fontes": itens}
    if estimar:
        incluidos = [i for i in itens if i["incluir"] and i["status"] != "compilado"]
        plano["estimativa_usd"] = round(sum(estimar(i["caracteres"], i["partes"]) for i in incluidos), 2)
    return plano


def resumo_plano(plano):
    """Tabela em Markdown do plano por grupo: fontes, incluídas, tamanho e partes."""
    linhas = ["| Grupo | Fontes | Incluídas | Caracteres | Partes |", "|---|---|---|---|---|"]
    por_grupo = {}
    for i in plano["fontes"]:
        g = por_grupo.setdefault(i["grupo"], [0, 0, 0, 0])
        g[0] += 1
        g[1] += i["incluir"]
        g[2] += i["caracteres"] if i["incluir"] else 0
        g[3] += i["partes"] if i["incluir"] else 0
    for nome, (n, inc, chars, pts) in por_grupo.items():
        linhas.append(f"| {nome} | {n} | {inc} | {chars:,} | {pts} |".replace(",", "."))
    autoridades = Counter(i["autoridade"] for i in plano["fontes"] if i["incluir"])
    linhas += ["", "Autoridade das incluídas: " + ", ".join(f"{a} {n}" for a, n in autoridades.most_common())]
    return "\n".join(linhas)


# ---------- contexto: só as páginas relacionadas ----------

def paginas_relacionadas(base, texto, k=PAGINAS_NO_CONTEXTO):
    """As k páginas com mais palavras em comum com a fonte (sem contar index, log, pendências)."""
    return palavras.paginas_relacionadas(base, texto, k, fora=set(paginas.ARQUIVOS_DO_CODIGO))


def contexto_recortado(texto):
    """Devolve `contexto(base)` para compilador.compilar: índice + páginas relacionadas, no formato numerado."""
    def contexto(base):
        base = Path(base)
        escolhidas = ["wiki/index.md"] + paginas_relacionadas(base, texto)
        blocos = []
        for rel in escolhidas:
            caminho = base / rel
            if not caminho.exists():
                continue
            blocos.append(f'<pagina caminho="{rel}">')
            for numero, linha in enumerate(caminho.read_text(encoding="utf-8").splitlines(), 1):
                blocos.append(f"L{numero} [hash={compilador.hash_linha(linha)}] {linha}")
            blocos.append("</pagina>")
        blocos.append("<!-- Outras páginas existem: veja o índice. Para acrescentar numa página que não "
                      "aparece aqui, use adicionar_linha só com pagina e secao, sem linha nem hash. -->")
        return "\n".join(blocos)
    return contexto


# ---------- execução ----------

def registrar_fonte(base, item, texto, existentes):
    """Grava a fonte anonimizada em fontes/ e no manifesto. Devolve o ID."""
    base = Path(base)
    dados = manifesto.carregar_manifesto(base)
    sid = manifesto.gerar_source_id(item["tipo"], item["data"], existentes, texto)
    arquivo = manifesto.arquivo_fonte_derivada(sid, item["tipo"])
    destino = base / arquivo
    destino.parent.mkdir(parents=True, exist_ok=True)
    cabeca = (f"# {item['titulo']}\n\nFonte anonimizada pela triagem em lote (nomes de pessoas trocados por "
              f"[nome removido]; e-mail, telefone e RA por marcadores). Original: {item.get('origem') or 'compilado'}.\n\n")
    destino.write_text(cabeca + texto + "\n", encoding="utf-8")
    dados["fontes"].append({
        "id": sid, "titulo": item["titulo"], "tipo": item["tipo"], "autoridade": item["autoridade"],
        "data": item["data"], "arquivo": arquivo, "uso": "wiki",
        "origem": f"Compilado / {item.get('origem') or ''}".rstrip(" /"),
        "hash": manifesto.hash_conteudo(texto),
    })
    dados["atualizado_em"] = date.today().isoformat()
    (base / "fontes/manifest.json").write_text(json.dumps(dados, ensure_ascii=False, indent=2) + "\n",
                                                 encoding="utf-8")
    existentes.add(sid)
    return sid


def compilar_item(base, item, texto, chamar_modelo, existentes, lint=None):
    """Registra (se preciso) e compila todas as partes. Devolve (resumo, erro_ou_None)."""
    if not item.get("id"):
        item["id"] = registrar_fonte(base, item, texto, existentes)
    resumo = Counter()
    for n, parte in enumerate(partes(texto), 1):
        if n <= item.get("partes_feitas", 0):
            continue  # retomada: esta parte já foi compilada numa rodada anterior
        fonte = {"tipo": item["tipo"], "titulo": f"{item['titulo']}" + (f" (parte {n})" if item["partes"] > 1 else ""),
                 "data": item["data"], "texto": parte}
        try:
            r = compilador.compilar(fonte, base, chamar_modelo, source_id=item["id"], contexto=contexto_recortado(parte),
                                 tipos=config_ingestao.TIPOS_LOTE, lint=lint)
        except erros.ErroCompilacao as erro:
            return resumo, f"parte {n}: {erro.motivo}: {'; '.join(str(e) for e in erro.erros)[:300]}"
        except erros.ErroFonte as erro:
            return resumo, f"parte {n}: fonte recusada: {erro}"
        item["partes_feitas"] = n
        resumo["operacoes"] += len(r["aplicadas"])
        resumo["paginas_novas"] += len(r["novas_paginas"])
        resumo["pendencias"] += len(r["pendencias"])
        resumo["tentativas"] += r["tentativas"]
    return resumo, None


def rodar(base, plano, chamar_modelo, grupo=None, limite=None, ao_avancar=None, lint=None, pasta_triada=None):
    """Compila as fontes incluídas e pendentes. Para no fim da cota diária. Altera `plano` no lugar."""
    base = Path(base)
    pasta_triada = Path(pasta_triada or caminhos.ENTRADA / "triado")
    existentes = set(manifesto.ids_manifesto(base))
    feitos = Counter()
    fila = [i for i in plano["fontes"] if i["incluir"] and i["status"] != "compilado" and (not grupo or i["grupo"] == grupo)]
    for n, item in enumerate(fila[:limite] if limite else fila, 1):
        _, texto = ler_triada(pasta_triada / item["arquivo"])
        if not item.get("data") or not data_valida(item["data"]):
            item.update(status="falhou", erros=["sem data válida"])
            continue
        resumo, erro = compilar_item(base, item, texto, chamar_modelo, existentes, lint)
        item["status"] = "falhou" if erro else "compilado"
        item["erros"] = [erro] if erro else []
        item["resultado"] = dict(resumo)
        feitos[item["status"]] += 1
        for chave, valor in resumo.items():
            feitos[chave] += valor
        if ao_avancar:
            ao_avancar(n, len(fila), item)
        if erro and "cota diária" in erro:
            feitos["parou_na_cota"] = 1
            break
    return feitos
