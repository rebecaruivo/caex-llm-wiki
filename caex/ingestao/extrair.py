"""Transforma qualquer arquivo recebido em texto para o organizador.

Formatos: .zip (recursivo), .md, .txt, .csv, .html, .docx (só biblioteca padrão),
.pdf (precisa de `pypdf`) e exportação de conversa do WhatsApp (.txt).
Imagens, áudio, vídeo e figurinhas são ignorados e contados no relatório.

Proteções:
- zip: nada é extraído para o disco (lido em memória), caminhos são só rótulos,
  limite de tamanho por arquivo e total (contra "zip bomb"), profundidade máxima 3;
- o texto nunca sai daqui: quem decide o que vai para o modelo é o organizador.
"""
import hashlib
import io
import os
import re
import unicodedata
import zipfile
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree

MAX_ARQUIVO = 20 * 1024 * 1024        # 20 MB por arquivo dentro do zip
MAX_TOTAL = 200 * 1024 * 1024         # 200 MB descompactados no total
MAX_PROFUNDIDADE = 3
IGNORADOS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".mp3", ".ogg", ".opus", ".m4a", ".wav",
             ".mp4", ".mov", ".avi", ".webm", ".vcf", ".exe", ".dll", ".so"}
# "12/05/2026 19:30 - Fulano: texto" (Android) ou "[12/05/26, 19:30:01] Fulano: texto" (iPhone)
LINHA_WHATSAPP = re.compile(r"^\[?\d{1,2}/\d{1,2}/\d{2,4},? \d{1,2}:\d{2}(?::\d{2})?\]?\s?(?:-\s)?[^:]{1,60}: ")
MIDIA_WHATSAPP = re.compile(r"<(?:Mídia oculta|Media omitted|arquivo de mídia oculto)>|\b(?:figurinha omitida|sticker omitted|imagem ocultada|áudio ocultado|GIF omitido)\b", re.I)


class ErroExtracao(Exception):
    pass


def normalizar(texto):
    """Texto comparável: sem acento, minúsculo, espaços únicos."""
    sem_acento = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"\s+", " ", sem_acento.lower()).strip()


def impressao(texto):
    """Hash curto do texto normalizado, para achar documentos repetidos."""
    return hashlib.sha256(normalizar(texto).encode("utf-8")).hexdigest()[:16]


def _decodificar(dados):
    for codificacao in ("utf-8-sig", "utf-16", "cp1252", "latin-1"):
        try:
            texto = dados.decode(codificacao)
            if codificacao == "utf-16" and "\x00" in texto:
                continue
            return texto
        except UnicodeDecodeError:
            continue
    return dados.decode("utf-8", "replace")


class _SoTexto(HTMLParser):
    def __init__(self):
        super().__init__()
        self.partes, self._ignorar = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._ignorar += 1
        if tag in ("p", "br", "div", "li", "h1", "h2", "h3", "tr"):
            self.partes.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._ignorar:
            self._ignorar -= 1

    def handle_data(self, data):
        if not self._ignorar:
            self.partes.append(data)


def texto_html(dados):
    """Texto visível de um HTML, sem scripts e estilos."""
    leitor = _SoTexto()
    leitor.feed(_decodificar(dados))
    return re.sub(r"\n\s*\n+", "\n\n", "".join(leitor.partes)).strip()


def texto_docx(dados):
    """Lê word/document.xml direto do zip do .docx, sem bibliotecas externas."""
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    try:
        with zipfile.ZipFile(io.BytesIO(dados)) as docx:
            xml = docx.read("word/document.xml")
    except (zipfile.BadZipFile, KeyError) as erro:
        raise ErroExtracao(f"docx inválido: {erro}") from erro
    base = ElementTree.fromstring(xml)
    paragrafos = []
    for p in base.iter(f"{ns}p"):
        partes = []
        for no in p.iter():
            if no.tag == f"{ns}t" and no.text:
                partes.append(no.text)
            elif no.tag == f"{ns}tab":
                partes.append("\t")
        paragrafos.append("".join(partes))
    return "\n".join(paragrafos).strip()


EXTENSAO_REAL = re.compile(r"^\.[a-z][a-z0-9]{1,4}$")


def normalizar_caminho(texto, sistema=None):
    """Aceita o caminho no formato do Windows, do WSL ou do Git Bash e devolve o do sistema atual.

    No Windows: /mnt/c/Users/x -> C:/Users/x  e  /c/Users/x -> C:/Users/x.
    No Linux (WSL): C:\\Users\\x -> /mnt/c/Users/x.
    """
    sistema = sistema or os.name
    texto = texto.strip().strip('"').strip("'")
    if sistema == "nt":
        m = re.match(r"^/mnt/([a-zA-Z])/(.*)$", texto) or re.match(r"^/([a-zA-Z])/(.*)$", texto)
        if m:
            return f"{m.group(1).upper()}:/{m.group(2)}"
        return texto
    m = re.match(r"^([a-zA-Z]):[\\/](.*)$", texto)
    if m:
        return f"/mnt/{m.group(1).lower()}/" + m.group(2).replace("\\", "/")
    return texto


def sufixo_de(nome):
    """Extensão só quando parece extensão: 'ata 09.05.23_' não tem extensão '.23_'."""
    sufixo = PurePosixPath(nome).suffix.lower()
    return sufixo if EXTENSAO_REAL.match(sufixo) else ""


def formato_pelo_conteudo(dados):
    """Para arquivos sem extensão: olha os primeiros bytes."""
    if dados[:5] == b"%PDF-":
        return ".pdf"
    if dados[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(dados)) as z:
                return ".docx" if "word/document.xml" in z.namelist() else ".zip"
        except zipfile.BadZipFile:
            return None
    if b"\x00" in dados[:4096]:
        return None
    return ""


def texto_pdf(dados):
    """Texto de um PDF (pypdf). PDF de imagem volta vazio."""
    try:
        from pypdf import PdfReader
    except ImportError as erro:
        raise ErroExtracao("para ler PDF, instale: pip install pypdf") from erro
    leitor = PdfReader(io.BytesIO(dados))
    paginas = [(p.extract_text() or "") for p in leitor.pages]
    texto = "\n\n".join(paginas).strip()
    if not texto:
        raise ErroExtracao("PDF sem texto (provavelmente escaneado: precisa de OCR)")
    return texto


def eh_whatsapp(texto):
    """True se o texto parece uma exportação de conversa do WhatsApp."""
    linhas = [l for l in texto.splitlines()[:40] if l.strip()]
    return len(linhas) >= 3 and sum(bool(LINHA_WHATSAPP.match(l)) for l in linhas) >= len(linhas) * 0.6


def limpar_whatsapp(texto):
    """Tira linhas de mídia omitida (figurinhas, áudios, imagens), como pedem as regras do projeto."""
    return "\n".join(l for l in texto.splitlines() if not MIDIA_WHATSAPP.search(l)).strip()


def extrair_bytes(nome, dados, profundidade=0, total=None):
    """Devolve (documentos, ignorados). Cada documento: origem, formato, texto, impressao, bytes."""
    total = total if total is not None else [0]
    sufixo = sufixo_de(nome)
    if sufixo in IGNORADOS:
        return [], [{"origem": nome, "motivo": "mídia ou binário"}]
    if not sufixo:
        sufixo = formato_pelo_conteudo(dados)
        if sufixo is None:
            return [], [{"origem": nome, "motivo": "binário sem extensão"}]
    try:
        if sufixo == ".zip":
            if profundidade >= MAX_PROFUNDIDADE:
                return [], [{"origem": nome, "motivo": "zip dentro de zip demais"}]
            return _extrair_zip(nome, dados, profundidade, total)
        if sufixo == ".docx":
            texto, formato = texto_docx(dados), "docx"
        elif sufixo == ".pdf":
            texto, formato = texto_pdf(dados), "pdf"
        elif sufixo in (".html", ".htm"):
            texto, formato = texto_html(dados), "html"
        elif sufixo in (".md", ".txt", ".csv", ""):
            texto, formato = _decodificar(dados), sufixo.lstrip(".") or "txt"
        else:
            return [], [{"origem": nome, "motivo": f"formato não suportado ({sufixo})"}]
    except ErroExtracao as erro:
        return [], [{"origem": nome, "motivo": str(erro)}]
    if formato in ("txt", "md") and eh_whatsapp(texto):
        texto, formato = limpar_whatsapp(texto), "whatsapp"
    texto = texto.replace("\r\n", "\n").strip()
    if len(normalizar(texto)) < 40:
        return [], [{"origem": nome, "motivo": "vazio ou curto demais"}]
    return [{"origem": nome, "formato": formato, "texto": texto, "impressao": impressao(texto), "bytes": len(dados)}], []


def _extrair_zip(nome, dados, profundidade, total):
    documentos, ignorados = [], []
    try:
        arquivo = zipfile.ZipFile(io.BytesIO(dados))
    except zipfile.BadZipFile:
        return [], [{"origem": nome, "motivo": "zip corrompido"}]
    with arquivo:
        for info in arquivo.infolist():
            if info.is_dir() or "__MACOSX" in info.filename or PurePosixPath(info.filename).name.startswith("."):
                continue
            rotulo = f"{nome}/{info.filename}"
            if info.file_size > MAX_ARQUIVO:
                ignorados.append({"origem": rotulo, "motivo": f"maior que {MAX_ARQUIVO // 1024 // 1024} MB"})
                continue
            total[0] += info.file_size
            if total[0] > MAX_TOTAL:
                ignorados.append({"origem": rotulo, "motivo": "limite total descompactado atingido"})
                break
            d, i = extrair_bytes(rotulo, arquivo.read(info), profundidade + 1, total)
            documentos.extend(d)
            ignorados.extend(i)
    return documentos, ignorados


def extrair_caminho(caminho):
    """Arquivo, zip ou pasta (recursiva) no disco."""
    caminho = Path(caminho)
    if caminho.is_dir():
        documentos, ignorados, total = [], [], [0]
        for arquivo in sorted(p for p in caminho.rglob("*") if p.is_file()):
            d, i = extrair_bytes(arquivo.relative_to(caminho.parent).as_posix(), arquivo.read_bytes(), 0, total)
            documentos.extend(d)
            ignorados.extend(i)
        return documentos, ignorados
    return extrair_bytes(caminho.name, caminho.read_bytes())


# ---------- Duplicatas ----------

def _shingles(texto, k=5):
    palavras = normalizar(texto).split()
    return {" ".join(palavras[i:i + k]) for i in range(max(1, len(palavras) - k + 1))}


def similaridade(a, b):
    """Jaccard de sequências de 5 palavras: 1,0 = mesmo texto; ~0 = textos diferentes."""
    sa, sb = _shingles(a), _shingles(b)
    return len(sa & sb) / len(sa | sb) if sa and sb else 0.0


def contido(menor, maior):
    """Fração do texto menor que aparece dentro do maior (pega trecho repetido num compilado)."""
    sa, sb = _shingles(menor), _shingles(maior)
    return len(sa & sb) / len(sa) if sa else 0.0
