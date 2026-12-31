"""Chamada ao Gemini pelo zelador, com medição de tokens e custo por agente.
"""
import json
import os
import re
import time
import urllib.request



BASE_URL = os.environ.get("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta")


class Medidor:
    """Registra tokens e US$ de cada chamada, por agente e por modelo."""

    def __init__(self, precos):
        self.precos = precos
        self.chamadas = []

    def registrar(self, agente, modelo, entrada, saida, raciocinio=0):
        """`saida` inclui o raciocínio (é cobrado como saída); `raciocinio` mostra quanto dela foi pensamento."""
        preco = self.precos.get(modelo)
        usd = None if preco is None else (entrada * preco[0] + saida * preco[1]) / 1_000_000
        self.chamadas.append({"agente": agente, "modelo": modelo, "tokens_entrada": entrada,
                              "tokens_saida": saida, "tokens_raciocinio": raciocinio, "usd": usd})

    def total_usd(self):
        """Custo estimado de todas as chamadas, em dólares."""
        return round(sum(c["usd"] or 0 for c in self.chamadas), 6)

    def resumo(self):
        """Chamadas, tokens e custo por agente."""
        por_agente = {}
        for c in self.chamadas:
            a = por_agente.setdefault(c["agente"], {"chamadas": 0, "tokens_entrada": 0, "tokens_saida": 0,
                                                    "tokens_raciocinio": 0, "usd": 0.0})
            a["chamadas"] += 1
            a["tokens_entrada"] += c["tokens_entrada"]
            a["tokens_saida"] += c["tokens_saida"]
            a["tokens_raciocinio"] += c.get("tokens_raciocinio", 0)
            a["usd"] = round(a["usd"] + (c["usd"] or 0), 6)
        sem_preco = sorted({c["modelo"] for c in self.chamadas if c["usd"] is None})
        return {"total_usd": self.total_usd(), "por_agente": por_agente, "modelos_sem_preco": sem_preco}

    def estimar(self, modelo, entrada, saida):
        """Custo estimado de uma chamada (0 para modelo sem preço conhecido)."""
        preco = self.precos.get(modelo)
        return 0.0 if preco is None else (entrada * preco[0] + saida * preco[1]) / 1_000_000


class ErroModelo(Exception):
    pass


def ler_json(texto):
    """Aceita JSON puro ou cercado por bloco Markdown."""
    limpo = texto.strip()
    if limpo.startswith("```"):
        limpo = re.sub(r"^```(?:json)?\s*|\s*```$", "", limpo)
    inicio, fim = limpo.find("{"), limpo.rfind("}")
    if inicio == -1 or fim < inicio:
        raise ErroModelo("resposta sem objeto JSON")
    try:
        return json.loads(limpo[inicio:fim + 1])
    except json.JSONDecodeError as erro:
        raise ErroModelo(f"JSON inválido: {erro}") from erro


TENTATIVAS = 6


def _chamar_com_espera(pedido, modelo, abrir=None, dormir=None):
    """Chama a API e, em 429 (limite por minuto) ou 5xx, espera e tenta de novo.

    Espera o tempo que a API sugere (RetryInfo ou Retry-After); senão 2, 4, 8, 16, 32 s.
    Cota diária esgotada sobe na hora, porque esperar segundos não adianta. Outros erros também.
    """
    abrir = abrir or urllib.request.urlopen
    dormir = dormir or time.sleep
    for tentativa in range(TENTATIVAS):
        try:
            with abrir(pedido, timeout=120) as resposta:
                return json.load(resposta)
        except urllib.error.HTTPError as erro:
            cota, espera = (None, None)
            if erro.code == 429:
                from caex.ingestao import gemini
                cota, espera = gemini.detalhes_do_limite(erro)
                if cota and "perday" in cota.lower():
                    raise ErroModelo(f"cota diária esgotada em {modelo} ({cota}): tente amanhã") from erro
            if erro.code not in (429, 500, 502, 503, 504) or tentativa == TENTATIVAS - 1:
                detalhe = f" ({cota})" if cota else ""
                raise ErroModelo(f"falha ao chamar {modelo}: {erro}{detalhe}") from erro
            dormir(espera if espera else 2 ** (tentativa + 1))
        except (urllib.error.URLError, TimeoutError) as erro:
            raise ErroModelo(f"falha ao chamar {modelo}: {erro}") from erro


NIVEIS_RACIOCINIO = ("minimal", "low", "medium", "high")


# Padrão por agente: vazio, ou seja, todos no nível padrão do modelo.
# Medido em 28–29/11 (evals/contradicao): o detector pegou 5 de 5 contradições plantadas no padrão
# e 0 de 5 em "low", com quase nenhum raciocínio. Os outros agentes não foram medidos, então não
# economizamos neles no escuro. Para testar um nível: ZELADOR_RACIOCINIO="agente=nivel".
RACIOCINIO_PADRAO = {}


def ler_raciocinio(texto, padrao=None):
    """ZELADOR_RACIOCINIO="detector_contradicao=low,compilador=medium" → dict. Nível inválido é ignorado."""
    niveis = dict(RACIOCINIO_PADRAO if padrao is None else padrao)
    for par in (texto or "").split(","):
        if "=" in par:
            agente, nivel = (x.strip() for x in par.split("=", 1))
            if nivel in NIVEIS_RACIOCINIO:
                niveis[agente] = nivel
            elif nivel in ("", "padrao", "padrão"):
                niveis.pop(agente, None)
    return niveis


def criar_llm(chave, medidor, raciocinio=None):
    """Devolve llm(prompt, modelo, agente) -> dict, que mede tokens e US$.

    `raciocinio` (agente -> nível) manda `thinkingConfig.thinkingLevel`. Se o modelo recusar o
    parâmetro (HTTP 400), repete sem ele e não manda mais para aquele modelo.
    """
    niveis = ler_raciocinio(os.environ.get("ZELADOR_RACIOCINIO")) if raciocinio is None else raciocinio
    sem_nivel = set()

    def pedir(prompt, modelo, nivel):
        config_geracao = {"responseMimeType": "application/json"}
        if nivel:
            config_geracao["thinkingConfig"] = {"thinkingLevel": nivel}
        corpo = json.dumps({"contents": [{"parts": [{"text": prompt}]}], "generationConfig": config_geracao})
        return urllib.request.Request(
            f"{BASE_URL}/models/{modelo}:generateContent", data=corpo.encode("utf-8"), method="POST",
            headers={"Content-Type": "application/json", "x-goog-api-key": chave},
        )

    def llm(prompt, modelo, agente):
        nivel = None if modelo in sem_nivel else niveis.get(agente)
        try:
            dados = _chamar_com_espera(pedir(prompt, modelo, nivel), modelo)
        except ErroModelo as erro:
            if not nivel or "400" not in str(erro):
                raise
            sem_nivel.add(modelo)  # o modelo não aceita thinkingLevel: segue sem
            dados = _chamar_com_espera(pedir(prompt, modelo, None), modelo)
        uso = dados.get("usageMetadata", {})
        raciocinio_tokens = uso.get("thoughtsTokenCount", 0)
        saida = uso.get("candidatesTokenCount", 0) + raciocinio_tokens
        medidor.registrar(agente, modelo, uso.get("promptTokenCount", 0), saida, raciocinio_tokens)
        try:
            partes = dados["candidates"][0]["content"]["parts"]
        except (KeyError, IndexError) as erro:
            raise ErroModelo("resposta sem conteúdo") from erro
        return ler_json("".join(p.get("text", "") for p in partes if not p.get("thought")))
    return llm

