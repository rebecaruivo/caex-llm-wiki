"""Chat que não quebra por limite de uso do modelo.

A cota diária do Gemini é por projeto e por modelo. Quando ela acaba (ou o Google
fica instável), o chat não devolve erro:

1. procura a resposta no cache de todos os modelos da lista;
2. tenta o modelo principal e, se falhar, os modelos reserva, um por vez
   (cada modelo tem a própria cota diária);
3. sem nenhum modelo, responde sem IA: indica as páginas da wiki com mais palavras
   em comum com a pergunta e diz quando o chat volta.

O modo sem modelo nunca inventa resposta: só aponta onde ler.
"""
import os
from pathlib import Path

from caex.conhecimento import palavras
from caex.chat import busca

RESERVA_PADRAO = "gemini-3.5-flash"
SINAIS_COTA_DIARIA = ("perday", "per day", "cota diária")


class SemModelo(Exception):
    """Nenhum modelo da lista respondeu."""

    def __init__(self, erros):
        super().__init__("; ".join(erros))
        self.erros = erros

    @property
    def cota_diaria(self):
        """True se algum modelo falhou por cota do dia (o chat avisa que volta no dia seguinte)."""
        return any(s in e.lower() for e in self.erros for s in SINAIS_COTA_DIARIA)


def modelos_do_chat(principal, env=None):
    """Principal primeiro, depois os de GEMINI_MODELOS_RESERVA (separados por vírgula), sem repetir.

    GEMINI_MODELOS_RESERVA vazio desliga a reserva.
    """
    env = os.environ if env is None else env
    reserva = env.get("GEMINI_MODELOS_RESERVA", RESERVA_PADRAO)
    lista = [principal] + [m.strip() for m in reserva.split(",") if m.strip()]
    return list(dict.fromkeys(lista))


def buscar_no_cache(buscar, chave_para, modelos):
    """Primeira resposta guardada para qualquer modelo da lista. Devolve (guardada, modelo) ou (None, None)."""
    for modelo in modelos:
        guardada = buscar(chave_para(modelo))
        if guardada:
            return guardada, modelo
    return None, None


def responder_com_reserva(responder, modelos, erro_api=Exception):
    """Tenta cada modelo em ordem. Devolve (resultado, modelo_usado, erros_dos_anteriores).

    `responder(modelo)` faz a chamada; só `erro_api` passa para o próximo modelo.
    """
    erros = []
    for modelo in modelos:
        try:
            return responder(modelo), modelo, erros
        except erro_api as erro:
            erros.append(f"{modelo}: {str(erro)[:200]}")
    raise SemModelo(erros)


def resposta_sem_modelo(pergunta, base, cota_diaria=False, k=4):
    """Resposta sem IA: páginas relacionadas e quando o chat volta. Mesmo formato do oráculo."""
    base = Path(base)
    caminhos = busca.buscar(pergunta, base, modo="palavras", k=k)["paginas"]
    paginas = []
    for rel in caminhos:
        texto = (base / rel).read_text(encoding="utf-8")
        paginas.append({"caminho": rel, "titulo": palavras.titulo_da_pagina(texto, Path(rel).stem)})
    quando = ("O limite de uso do dia acabou; ele volta sozinho até as 5h (horário de Brasília)."
              if cota_diaria else "O serviço do modelo não respondeu; tente de novo em alguns minutos.")
    linhas = [f"O chat está sem modelo de IA agora. {quando}", ""]
    if paginas:
        linhas.append("Enquanto isso, estas páginas da wiki parecem tratar da sua pergunta:")
        linhas += [f"- **{p['titulo']}** (em /wiki#{p['caminho']})" for p in paginas]
    else:
        linhas.append("Não achei página da wiki com palavras da sua pergunta. Tente de novo mais tarde "
                      "ou fale com a gestão do CAEX.")
    return {"resposta": "\n".join(linhas), "fontes": [], "citacoes_invalidas": [], "paginas_sugeridas": paginas}
