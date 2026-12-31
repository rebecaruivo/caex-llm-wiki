"""Erros da ingestão: cada etapa levanta o seu, e quem chama decide o que fazer.
"""



class ErroApi(Exception):
    """Falha ao falar com o Gemini.

    Num 429, `cota` guarda o identificador da cota estourada que o Google manda
    no corpo (ex.: `GenerateRequestsPerDayPerProjectPerModel-FreeTier`) e
    `espera` a espera sugerida em segundos. `diaria` diz se a cota é por dia:
    nesse caso não adianta repetir até a cota renovar.
    """

    def __init__(self, mensagem, *, status=None, cota=None, espera=None, modelo=None):
        super().__init__(mensagem)
        self.status = status
        self.cota = cota
        self.espera = espera
        self.modelo = modelo

    @property
    def diaria(self):
        """True se a cota estourada é a do dia: repetir não adianta até ela renovar."""
        return bool(self.cota) and "perday" in self.cota.lower()


class ErroFonte(Exception):
    """Fonte local inválida (tipo, data, tamanho, PII)."""


class ErroResposta(Exception):
    """Resposta do modelo fora do contrato JSON."""


class ErroOperacao(Exception):
    """Operação recusada pelo código antes de tocar nos arquivos."""


class ErroPii(ErroOperacao):
    """Nome ou dado pessoal em texto gerado."""


class ErroLint(ErroOperacao):
    """Lint da wiki recusou a proposta; guarda a lista exata de erros."""

    def __init__(self, erros):
        self.erros = list(erros)
        super().__init__("lint recusou a proposta: " + "; ".join(self.erros))


class ErroCompilacao(ErroOperacao):
    """Compilação falhou depois de todas as tentativas."""

    def __init__(self, motivo, erros, tentativas):
        self.motivo = motivo
        self.erros = list(erros)
        self.tentativas = tentativas
        super().__init__(
            f"compilação falhou após {tentativas} tentativas "
            f"(motivo: {motivo}): " + "; ".join(self.erros)
        )


class ErroPublicacao(ErroOperacao):
    """Falha ao preparar arquivos ou falar com git/GitHub."""
