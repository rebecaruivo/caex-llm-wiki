"""Páginas HTML do site (pasta web/)."""
from fastapi import APIRouter
from fastapi.responses import FileResponse

from caex.comum import caminhos

router = APIRouter(include_in_schema=False)


def pagina(nome: str, cache: bool = False) -> FileResponse:
    """Entrega web/<nome>. Sem cache por padrão, para uma página nova chegar logo depois do deploy."""
    cabecalhos = None if cache else {"Cache-Control": "no-cache"}
    return FileResponse(caminhos.WEB / nome, headers=cabecalhos)


@router.get("/")
def chat():
    """Página do chat, no mesmo domínio da API."""
    return pagina("index.html")


@router.get("/wiki")
def wiki():
    """Leitura da wiki inteira e das fontes, sem passar pelo chat."""
    return pagina("wiki.html")


@router.get("/revisar")
def revisar():
    """Resultado do lint da wiki."""
    return pagina("revisar.html")


@router.get("/painel")
def painel():
    """Painel de uso semana a semana."""
    return pagina("painel.html", cache=True)


@router.get("/zelador")
def zelador():
    """Tarefas e ciclos do zelador."""
    return pagina("zelador.html")


@router.get("/enviar")
def enviar():
    """Formulário público de envio de fontes."""
    return pagina("enviar.html")


@router.get("/enviar/{job_id}")
def andamento_do_envio(job_id: str):
    """Mesma página do envio; o navegador lê o id do job no caminho."""
    return pagina("enviar.html")
