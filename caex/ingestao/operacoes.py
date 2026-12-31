"""Aplica na wiki as operações que o modelo propôs. O modelo propõe; este módulo confere e escreve."""

from dataclasses import dataclass
from datetime import date
from pathlib import Path

from caex.ingestao.config import AUTORIDADE_POR_TIPO
from caex.ingestao.erros import ErroOperacao, ErroPii
from caex.ingestao.esquema import TIPOS_OPERACAO
from caex.ingestao.manifesto import AUTORIDADE, carregar_manifesto
from caex.ingestao.paginas import (
    adicionar_ao_indice,
    adicionar_log,
    atualizar_frontmatter_tocado,
    caminho_da_pagina,
    caminho_novo,
    conferir_hash,
    fontes_da_operacao,
    formatar_linha,
    inserir_linha_tabela,
    inserir_na_secao,
    limpar_titulo,
    linha_pendencia,
    linhas_de_conteudo,
    normalizar_secao,
    posicao_sugerida,
    proximo_id_pendencia,
    resolver_linha,
    secao_da_linha,
    secoes_como_dict,
    sincronizar_fontes,
    substituir_secao,
    validar_citacoes,
    validar_contradicoes,
    validar_textos_gerados,
    ARQUIVOS_DO_CODIGO,
    ARQUIVOS_SO_HUMANOS,
    CITACAO,
    PASTAS_POR_TIPO_PAGINA,
    SECOES_COM_CITACAO,
    SECOES_OBRIGATORIAS,
)
from caex.ingestao.privacidade import contem_nome


@dataclass
class _Fontes:
    """O que se sabe das fontes: as do manifesto e a que está sendo compilada."""

    por_id: dict
    em_compilacao: dict | None
    source_id: str | None

    @property
    def autoridade_de_origem(self):
        tipo = (self.em_compilacao or {}).get("tipo")
        registrada = self.por_id.get(self.source_id)
        if tipo is None and registrada:
            # A regra "relato não cria página" é sobre a autoridade, não sobre o tipo.
            # O tipo `outro` tem autoridade `relato`; comparar o tipo com "relato"
            # nunca dava verdadeiro, e um relato conseguia criar página (eval I11).
            tipo = registrada.get("tipo")
        autoridade = AUTORIDADE_POR_TIPO.get(tipo, tipo)
        if not (self.em_compilacao or {}).get("tipo") and registrada:
            autoridade = registrada.get("autoridade") or autoridade
        return autoridade

    def data_do_documento(self, informada):
        data = informada or (self.em_compilacao or {}).get("data")
        if data is None and self.source_id and self.source_id in self.por_id:
            data = self.por_id[self.source_id].get("data")
        return data

    def info(self, fonte_id):
        if fonte_id in self.por_id:
            return self.por_id[fonte_id]
        if self.em_compilacao is not None and fonte_id == self.source_id:
            return {
                "id": fonte_id,
                "autoridade": AUTORIDADE_POR_TIPO.get(self.em_compilacao["tipo"]),
                "data": self.em_compilacao["data"],
            }
        return None


class AplicadorDeOperacoes:
    """Aplica uma proposta do modelo em memória e só grava quando tudo foi validado.

    Cada tipo de operação tem um método, escolhido pelo dicionário `EDICOES`. Para criar um tipo novo:
    declare o formato em `esquema.py`, escreva o método e registre-o aqui.
    """

    def __init__(self, base, fontes_validas, fontes, data_documento, nomes):
        self.base = base
        self.fontes_validas = fontes_validas
        self.fontes = fontes
        self.data_documento = data_documento
        self.nomes = nomes
        self.paginas = {}            # caminho -> linhas, já com as mudanças
        self.alteradas = []
        self.novas = {}              # caminho -> texto das páginas criadas
        self.novos_titulos = []
        self.aplicadas = []
        self.substituicoes = 0
        self.pendencias = []
        self.pendencias_contato = 0
        self.paginas_com_marcar = set()

    # ---------- fluxo ----------

    def aplicar(self, operacoes, contradicoes):
        self.paginas_com_marcar = {
            Path(operacao["pagina"]).as_posix()
            for operacao in operacoes
            if isinstance(operacao, dict)
            and operacao.get("tipo") == "marcar_substituida"
            and isinstance(operacao.get("pagina"), str)
        }
        for operacao in operacoes:
            self._aplicar_uma(operacao)
        contradicoes = self._conferir_contradicoes(contradicoes)
        self._escrever_pendencias()
        self._escrever_indice()
        self._escrever_log(len(contradicoes))
        self._gravar()
        return self._resultado()

    def _aplicar_uma(self, operacao):
        if not isinstance(operacao, dict):
            raise ErroOperacao("operação precisa ser um objeto JSON")
        tipo = operacao.get("tipo")
        if tipo not in TIPOS_OPERACAO:
            raise ErroOperacao(f"operação não suportada: {tipo!r}")
        validar_textos_gerados({"operacoes": [operacao]}, self.nomes)

        if tipo == "criar_pagina":
            self._criar_pagina(operacao)
            return
        pagina = operacao.get("pagina")
        relativo = Path(pagina).as_posix() if isinstance(pagina, str) else None
        if relativo in ARQUIVOS_SO_HUMANOS:
            self._sugerir_a_uma_pessoa(operacao, relativo)
            return
        if relativo in ARQUIVOS_DO_CODIGO:
            raise ErroOperacao(f"{relativo} é escrito pelo código; o modelo não edita")
        caminho = caminho_da_pagina(self.base, pagina)
        self.EDICOES[tipo](self, operacao, caminho, self._carregar(caminho))

    def _carregar(self, caminho):
        if caminho not in self.paginas:
            self.paginas[caminho] = caminho.read_text(encoding="utf-8").splitlines()
        return self.paginas[caminho]

    def _marcar_alterada(self, caminho):
        if caminho not in self.alteradas:
            self.alteradas.append(caminho)

    def _relativo(self, caminho):
        return caminho.relative_to(self.base).as_posix()

    def _sugerir_a_uma_pessoa(self, operacao, relativo):
        self.pendencias.append(
            {
                "resumo": f"Mudança em {Path(relativo).name} sugerida pelo ingest; revisar manualmente.",
                "fontes": fontes_da_operacao(operacao, self.fontes.source_id, self.fontes_validas),
            }
        )
        self.pendencias_contato += 1

    # ---------- criar_pagina ----------

    def _criar_pagina(self, operacao):
        if self.fontes.autoridade_de_origem == "relato":
            raise ErroOperacao("fonte relato não pode criar página")
        relativo, alvo = caminho_novo(self.base, operacao.get("caminho"))
        pasta = Path(relativo).parts[1]
        tipo_pagina = PASTAS_POR_TIPO_PAGINA[pasta]
        if operacao.get("tipo_pagina") != tipo_pagina:
            raise ErroOperacao("tipo_pagina precisa bater com a pasta da página nova")
        titulo = limpar_titulo(operacao.get("titulo"), self.nomes)
        corpo = self._corpo_da_pagina(secoes_como_dict(operacao.get("secoes")), pasta)
        if not self.data_documento:
            raise ErroOperacao("criar_pagina exige a data do documento")
        citadas = sorted(set(CITACAO.findall("\n".join(corpo))))
        self.novas[alvo] = "\n".join(
            [
                "---",
                f"id: {alvo.stem}",
                f"titulo: {titulo}",
                f"tipo: {tipo_pagina}",
                "status: rascunho",
                "confianca: baixa",
                "fontes: [" + ", ".join(citadas) + "]",
                f"atualizado_em: {self.data_documento}",
                "validado_por: null",
                "validado_em: null",
                "---",
                "",
                f"# {titulo}",
                "",
                *corpo,
            ]
        )
        self.novos_titulos.append((relativo, titulo))
        self.aplicadas.append({"pagina": relativo, "texto": f"página nova: {titulo}"})

    def _corpo_da_pagina(self, secoes, pasta):
        """Linhas das seções na ordem obrigatória, com as citações conferidas."""
        conteudo = {}
        for chave, valor in secoes.items():
            secao = normalizar_secao(chave)
            if secao == "Passo a passo" and pasta != "processos":
                raise ErroOperacao("página de decisão não aceita 'Passo a passo'")
            if secao not in SECOES_OBRIGATORIAS and secao != "Passo a passo":
                raise ErroOperacao(f"seção desconhecida na página nova: {secao!r}")
            conteudo[secao] = linhas_de_conteudo(valor, formatar=secao != "Resumo")
            for linha in conteudo[secao]:
                validar_citacoes(linha, self.fontes_validas, exigir=secao in SECOES_COM_CITACAO)
        ordem = list(SECOES_OBRIGATORIAS)
        if pasta == "processos":
            ordem.insert(2, "Passo a passo")
        corpo = []
        for secao in ordem:
            corpo += [f"## {secao}", *conteudo.get(secao, []), ""]
        return corpo

    # ---------- edição de páginas existentes ----------

    def _adicionar_linha(self, operacao, caminho, linhas):
        secao = normalizar_secao(operacao.get("secao"))
        texto = str(operacao.get("texto") or "")
        nova_linha = formatar_linha(texto)
        no_glossario = self._relativo(caminho) == "wiki/glossario.md"
        # Em adicionar_linha, `linha` e `hash` só sugerem a POSIÇÃO ("logo
        # depois desta linha"); nada existente é alterado. Se a sugestão
        # não bater, a linha vai para o fim da seção pedida, em vez de a
        # proposta inteira ser recusada (eval I12: o modelo repetiu um hash
        # errado nas 3 tentativas). Em marcar_substituida a linha é o alvo
        # da mudança, e lá a divergência continua sendo recusada.
        posicao = posicao_sugerida(linhas, operacao.get("linha"), operacao.get("hash"))
        exigir_citacao = (
            secao in SECOES_COM_CITACAO
            or no_glossario
            or (posicao is not None and secao_da_linha(linhas, posicao) in SECOES_COM_CITACAO)
        )
        validar_citacoes(texto, self.fontes_validas, exigir=exigir_citacao)
        if posicao is not None:
            linhas.insert(posicao, nova_linha)
        elif no_glossario:
            linhas.append(nova_linha)
        else:
            inserir_na_secao(linhas, secao, nova_linha)
        self._marcar_alterada(caminho)
        self.aplicadas.append({"pagina": self._relativo(caminho), "texto": nova_linha})

    def _marcar_substituida(self, operacao, caminho, linhas):
        nova_fonte, data, nova_autoridade = self._fonte_que_substitui(operacao)
        numero = self._linha_alvo(operacao, linhas)
        atual = linhas[numero - 1]
        maior_rank, maior_data = self._peso_da_linha(atual)
        if AUTORIDADE[nova_autoridade] < maior_rank:
            raise ErroOperacao("fonte de autoridade menor não altera linha de autoridade maior")
        if maior_data is None or date.fromisoformat(data) <= maior_data:
            raise ErroOperacao("marcar_substituida exige data estritamente maior que a maior data citada")
        marca = f" (substituída por [fonte: {nova_fonte}] em {data})"
        if atual.rstrip().endswith(marca):
            raise ErroOperacao("linha já foi marcada como substituída")
        linhas[numero - 1] = atual.rstrip() + marca
        self.substituicoes += 1
        self._marcar_alterada(caminho)
        self.aplicadas.append(
            {
                "pagina": self._relativo(caminho),
                "texto": marca.strip(),
                "linha": numero,
                "conteudo": linhas[numero - 1],
            }
        )

    def _fonte_que_substitui(self, operacao):
        """(id, data, autoridade) da fonte nova, conferidos.

        Quem substitui é sempre a fonte em compilação, como `data`, que cai para a
        data do documento. O modelo pode omitir os dois campos.
        """
        source_id = self.fontes.source_id
        nova_fonte = operacao.get("nova_fonte") or source_id
        if not isinstance(nova_fonte, str) or not nova_fonte:
            raise ErroOperacao("marcar_substituida sem 'nova_fonte'")
        if source_id and nova_fonte != source_id:
            raise ErroOperacao(f"'nova_fonte' precisa ser a fonte nova ({source_id}), não {nova_fonte}")
        info = self.fontes.info(nova_fonte)
        if info is None:
            raise ErroOperacao(f"fonte nova desconhecida: {nova_fonte}")
        informada = operacao.get("data")
        data = str(informada or self.data_documento or info.get("data") or "")
        try:
            date.fromisoformat(data)
        except ValueError as erro:
            raise ErroOperacao(f"marcar_substituida com data inválida: {data!r}") from erro
        if informada is not None and info.get("data") and str(informada) != str(info["data"]):
            raise ErroOperacao("marcar_substituida com data diferente da data da fonte nova")
        if info.get("autoridade") not in AUTORIDADE:
            raise ErroOperacao(f"fonte {nova_fonte} não pode sustentar afirmação")
        return nova_fonte, data, info["autoridade"]

    def _linha_alvo(self, operacao, linhas):
        referencia = operacao.get("hash")
        numero = resolver_linha(linhas, operacao.get("linha"), referencia)
        if not (1 <= numero <= len(linhas)):
            raise ErroOperacao(f"linha fora da página: {numero}")
        if not isinstance(referencia, str) or not referencia:
            raise ErroOperacao("marcar_substituida precisa informar 'hash'")
        conferir_hash(linhas, numero, referencia)
        return numero

    def _peso_da_linha(self, linha):
        """(maior autoridade, maior data) entre as fontes que a linha cita."""
        citadas = CITACAO.findall(linha)
        if not citadas:
            raise ErroOperacao("linha substituída precisa citar uma fonte")
        maior_rank, maior_data = 0, None
        for citada in citadas:
            info = self.fontes.info(citada)
            if info is None:
                raise ErroOperacao(f"linha cita fonte desconhecida: {citada}")
            if info.get("autoridade") not in AUTORIDADE:
                raise ErroOperacao(f"linha cita fonte que não sustenta afirmação: {citada}")
            maior_rank = max(maior_rank, AUTORIDADE[info["autoridade"]])
            try:
                data = date.fromisoformat(str(info.get("data", "")))
            except ValueError:
                continue
            maior_data = data if maior_data is None else max(maior_data, data)
        return maior_rank, maior_data

    def _atualizar_resumo(self, operacao, caminho, linhas):
        relativo = self._relativo(caminho)
        if relativo not in self.paginas_com_marcar:
            raise ErroOperacao("atualizar_resumo exige marcar_substituida válido para a mesma página")
        texto = operacao.get("texto")
        if not isinstance(texto, str) or not texto.strip():
            raise ErroOperacao("atualizar_resumo com texto vazio")
        novas = linhas_de_conteudo(texto, formatar=False)
        for linha in novas:
            validar_citacoes(linha, self.fontes_validas, exigir=False)
        substituir_secao(linhas, "Resumo", novas)
        self._marcar_alterada(caminho)
        self.aplicadas.append({"pagina": relativo, "texto": "resumo atualizado", "conteudo": "\n".join(novas)})

    EDICOES = {
        "adicionar_linha": _adicionar_linha,
        "marcar_substituida": _marcar_substituida,
        "atualizar_resumo": _atualizar_resumo,
    }

    # ---------- arquivos que só o código escreve ----------

    def _conferir_contradicoes(self, contradicoes):
        validas = validar_contradicoes(contradicoes, self.fontes_validas)
        if any(contem_nome(c["resumo"], self.nomes) for c in validas):
            raise ErroPii("nome de pessoa em texto gerado")
        self.pendencias.extend(validas)
        return validas

    def _escrever_pendencias(self):
        if not self.pendencias:
            return
        caminho = self.base / "wiki/pendencias.md"
        if not caminho.exists():
            raise ErroOperacao("wiki/pendencias.md ausente")
        linhas = self._carregar(caminho)
        for numero, item in enumerate(self.pendencias, proximo_id_pendencia(linhas)):
            identificador = f"P-{numero:02d}"
            linha = linha_pendencia(identificador, item["resumo"], item["fontes"])
            inserir_linha_tabela(linhas, linha)
            item["resultado"] = {"id": identificador, "linha": linha, "fontes": item["fontes"]}
        self._marcar_alterada(caminho)

    def _escrever_indice(self):
        if not self.novos_titulos:
            return
        caminho = self.base / "wiki/index.md"
        if not caminho.exists():
            raise ErroOperacao("wiki/index.md ausente")
        linhas = self._carregar(caminho)
        for relativo, titulo in self.novos_titulos:
            adicionar_ao_indice(linhas, relativo.removeprefix("wiki/"), titulo)
        self._marcar_alterada(caminho)

    def _escrever_log(self, n_contradicoes):
        caminho = self.base / "wiki/log.md"
        if not (self.aplicadas or self.pendencias) or not caminho.exists():
            return
        adicionar_log(self._carregar(caminho), self.data_documento, self.fontes.source_id or "fonte",
                       len(self.aplicadas), len(self.novas), n_contradicoes)
        self._marcar_alterada(caminho)

    def _gravar(self):
        for caminho in self.alteradas:
            linhas = self.paginas[caminho]
            sincronizar_fontes(linhas)
            atualizar_frontmatter_tocado(linhas, self.data_documento)
            caminho.write_text("\n".join(linhas) + "\n", encoding="utf-8")
        for alvo, texto in self.novas.items():
            alvo.parent.mkdir(parents=True, exist_ok=True)
            alvo.write_text(texto + "\n", encoding="utf-8")

    def _resultado(self):
        return {
            "aplicadas": self.aplicadas,
            "substituicoes": self.substituicoes,
            "pendencias": [item["resultado"] for item in self.pendencias],
            "novas_paginas": [self._relativo(alvo) for alvo in self.novas],
            "pendencias_contato": self.pendencias_contato,
        }


def aplicar_operacoes(
    base,
    operacoes,
    fontes_validas,
    *,
    manifesto=None,
    fonte=None,
    source_id=None,
    data_documento=None,
    nomes=None,
    contradicoes=None,
):
    """Aplica a proposta inteira de forma atômica: valida tudo antes de gravar.

    Aceita `adicionar_linha`, `marcar_substituida`, `atualizar_resumo` e
    `criar_pagina`, além das contradições que viram linhas `P-xx`. O código
    escreve `index.md`, `log.md` e `pendencias.md`; o modelo nunca os edita.
    """
    if not isinstance(operacoes, list):
        raise ErroOperacao("'operacoes' precisa ser uma lista")
    base = Path(base).resolve()
    if manifesto is None:
        manifesto = carregar_manifesto(base)
    fontes = _Fontes({item["id"]: item for item in manifesto.get("fontes", [])}, fonte, source_id)
    aplicador = AplicadorDeOperacoes(base, fontes_validas, fontes, fontes.data_do_documento(data_documento),
                                     list(nomes or []))
    return aplicador.aplicar(operacoes, contradicoes)


def exigir_linha_nova_nas_substituicoes(operacoes, source_id):
    """Toda página com `marcar_substituida` recebe também a linha que substitui.

    Sem isto o modelo marcava uma linha como "substituída por [fonte: X]" e
    não escrevia o que X trouxe: a data nova ficava só no resumo, sem
    citação (eval I14). A linha nova precisa citar a fonte em compilação.
    """
    if not source_id:
        return
    citacao = f"[fonte: {source_id}]"
    com_linha_nova = {
        Path(str(operacao.get("pagina"))).as_posix()
        for operacao in operacoes
        if isinstance(operacao, dict)
        and operacao.get("tipo") == "adicionar_linha"
        and citacao in str(operacao.get("texto", ""))
    }
    for operacao in operacoes:
        if isinstance(operacao, dict) and operacao.get("tipo") == "marcar_substituida":
            pagina = Path(str(operacao.get("pagina"))).as_posix()
            if pagina not in com_linha_nova:
                raise ErroOperacao(
                    f"marcar_substituida em {pagina} sem a linha nova: adicione com "
                    f"adicionar_linha, em 'O que as fontes dizem' da mesma página, "
                    f"o que a fonte nova diz, citando {citacao}"
                )
