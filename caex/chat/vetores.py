"""Modelos de embedding da busca: transformam texto em vetor.

Padrão: multilingual-e5-small (ONNX quantizado em int8, 384 dimensões). Roda dentro do próprio
servidor, sem chave, sem cota e sem serviço de fora. Os arquivos do modelo (~135 MB) são
baixados do Hugging Face na primeira vez e ficam em cache (no seu computador em
~/.cache/caex-embeddings; na Vercel em /tmp, por instância).

Outros modelos, escolhidos por EMBEDDING_MODELO:
- "gemini-embedding-001": API do Google (precisa de chave e tem cota diária);
- "st:<nome do modelo>": qualquer modelo do sentence-transformers (ex.: "st:intfloat/multilingual-e5-base",
  "st:google/embeddinggemma-300m"). Só para indexar e avaliar no terminal: o site não tem torch.

Pergunta e seções precisam do MESMO modelo: vetores de modelos diferentes não se comparam.
Por isso o índice guarda o nome e a impressão digital do modelo, e a busca confere.
"""
import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

MODELO_PADRAO = "e5-small"
REVISAO = os.environ.get("EMBEDDING_REVISAO", "main")
BASE_URL_GEMINI = os.environ.get("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta")

MODELOS_ONNX = {
    "e5-small": {
        "repo": "Xenova/multilingual-e5-small",
        "modelo": "onnx/model_quantized.onnx",
        "tokenizer": "tokenizer.json",
        "pergunta": "query: ",
        "documento": "passage: ",
        "max_tokens": 512,
    },
}
LOTE = 16

_carregados = {}


class ErroEmbedding(Exception):
    """Falha ao gerar vetores (download, modelo, cota, rede)."""


def modelo_atual():
    """Modelo de embedding escolhido em EMBEDDING_MODELO (padrão: e5-small)."""
    return os.environ.get("EMBEDDING_MODELO", MODELO_PADRAO)


def pasta_cache():
    """Onde os arquivos do modelo ficam: EMBEDDING_CACHE, /tmp na Vercel ou ~/.cache no computador."""
    if os.environ.get("EMBEDDING_CACHE"):
        return Path(os.environ["EMBEDDING_CACHE"])
    if os.environ.get("VERCEL"):
        return Path("/tmp/caex-embeddings")
    return Path.home() / ".cache" / "caex-embeddings"


def normalizar(v):
    """Vetor de tamanho 1, em float do Python (float32 do numpy não vira JSON)."""
    v = [float(x) for x in v]
    n = sum(x * x for x in v) ** 0.5 or 1.0
    return [x / n for x in v]


def com_prefixo(textos, tarefa, config):
    """O e5 foi treinado com "query: " na pergunta e "passage: " no trecho; sem isso ele piora."""
    return [config[tarefa] + t for t in textos]


# ---------- e5 em ONNX (padrão) ----------

def _baixar(repo, caminho, destino):
    destino.parent.mkdir(parents=True, exist_ok=True)
    url = f"https://huggingface.co/{repo}/resolve/{REVISAO}/{caminho}"
    temporario = destino.with_suffix(destino.suffix + ".parcial")
    try:
        with urllib.request.urlopen(url, timeout=120) as resposta, open(temporario, "wb") as saida:
            while bloco := resposta.read(1 << 20):
                saida.write(bloco)
    except (urllib.error.URLError, TimeoutError, OSError) as erro:
        raise ErroEmbedding(f"não consegui baixar {caminho} de {repo}: {erro}") from erro
    temporario.replace(destino)


def arquivos_do_modelo(nome):
    """Caminhos do modelo e do tokenizer no cache, baixando o que faltar."""
    config = MODELOS_ONNX[nome]
    pasta = pasta_cache() / config["repo"].replace("/", "__") / REVISAO
    caminhos = {}
    for parte in ("modelo", "tokenizer"):
        arquivo = pasta / config[parte]
        if not arquivo.exists():
            _baixar(config["repo"], config[parte], arquivo)
        caminhos[parte] = arquivo
    return caminhos


def impressao_digital(arquivo):
    """Hash do arquivo do modelo: se o Hugging Face trocar o arquivo, a busca percebe."""
    h = hashlib.sha256()
    with open(arquivo, "rb") as f:
        while bloco := f.read(1 << 20):
            h.update(bloco)
    return h.hexdigest()[:16]


def media_com_mascara(estados, mascara):
    """Mean pooling: média dos vetores dos tokens reais (sem o enchimento). É o pooling do e5."""
    import numpy as np
    m = mascara[..., None].astype(estados.dtype)
    return (estados * m).sum(axis=1) / np.clip(m.sum(axis=1), 1e-9, None)


def _carregar_onnx(nome):
    if nome in _carregados:
        return _carregados[nome]
    try:
        import onnxruntime as ort
        from tokenizers import Tokenizer
    except ImportError as erro:
        raise ErroEmbedding(f"falta biblioteca ({erro}); rode pip install -r requirements.txt") from erro
    caminhos = arquivos_do_modelo(nome)
    try:
        tokenizer = Tokenizer.from_file(str(caminhos["tokenizer"]))
        tokenizer.enable_truncation(max_length=MODELOS_ONNX[nome]["max_tokens"])
        tokenizer.enable_padding()
        opcoes = ort.SessionOptions()
        opcoes.intra_op_num_threads = 1
        sessao = ort.InferenceSession(str(caminhos["modelo"]), opcoes, providers=["CPUExecutionProvider"])
    except Exception as erro:  # arquivo corrompido, versão incompatível
        raise ErroEmbedding(f"não consegui abrir o modelo {nome}: {erro}") from erro
    _carregados[nome] = (tokenizer, sessao, impressao_digital(caminhos["modelo"]))
    return _carregados[nome]


def _onnx(textos, tarefa, nome):
    import numpy as np
    tokenizer, sessao, _ = _carregar_onnx(nome)
    entradas_aceitas = {i.name for i in sessao.get_inputs()}
    saida = []
    for inicio in range(0, len(textos), LOTE):
        codificados = tokenizer.encode_batch(com_prefixo(textos[inicio:inicio + LOTE], tarefa, MODELOS_ONNX[nome]))
        ids = np.array([c.ids for c in codificados], dtype=np.int64)
        mascara = np.array([c.attention_mask for c in codificados], dtype=np.int64)
        alimentar = {"input_ids": ids, "attention_mask": mascara, "token_type_ids": np.zeros_like(ids)}
        try:
            estados = sessao.run(None, {k: v for k, v in alimentar.items() if k in entradas_aceitas})[0]
        except Exception as erro:
            raise ErroEmbedding(f"falha ao rodar o modelo {nome}: {erro}") from erro
        saida += [normalizar(v) for v in media_com_mascara(estados, mascara)]
    return saida


# ---------- sentence-transformers (só terminal) ----------

def _st(textos, tarefa, nome):
    if nome not in _carregados:
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as erro:
            raise ErroEmbedding("st:<modelo> precisa de sentence-transformers (só no terminal)") from erro
        _carregados[nome] = SentenceTransformer(nome)
    modelo = _carregados[nome]
    if "e5" in nome.lower():
        vetores = modelo.encode(com_prefixo(textos, tarefa, MODELOS_ONNX["e5-small"]), normalize_embeddings=True)
    elif hasattr(modelo, "encode_query"):  # modelos com prompt próprio, como o EmbeddingGemma
        codificar = modelo.encode_query if tarefa == "pergunta" else modelo.encode_document
        vetores = codificar(textos, normalize_embeddings=True)
    else:
        vetores = modelo.encode(textos, normalize_embeddings=True)
    return [normalizar(list(v)) for v in vetores]


# ---------- Gemini (API, com cota) ----------

def _gemini(textos, tarefa, chave, tentativas=3):
    if not chave:
        raise ErroEmbedding("gemini-embedding-001 precisa de GEMINI_API_KEY")
    url = f"{BASE_URL_GEMINI}/models/gemini-embedding-001:batchEmbedContents"
    tipo = "RETRIEVAL_QUERY" if tarefa == "pergunta" else "RETRIEVAL_DOCUMENT"
    saida = []
    for inicio in range(0, len(textos), 100):
        pedidos = [{"model": "models/gemini-embedding-001", "content": {"parts": [{"text": t}]},
                    "taskType": tipo, "outputDimensionality": 768} for t in textos[inicio:inicio + 100]]
        corpo = json.dumps({"requests": pedidos}).encode("utf-8")
        for tentativa in range(1, tentativas + 1):
            req = urllib.request.Request(url, data=corpo, method="POST", headers={
                "Content-Type": "application/json", "x-goog-api-key": chave})
            try:
                with urllib.request.urlopen(req, timeout=60) as resposta:
                    saida += [normalizar(e["values"]) for e in json.load(resposta)["embeddings"]]
                break
            except urllib.error.HTTPError as erro:
                detalhe = erro.read().decode("utf-8", "replace")[:300]
                if erro.code == 429 or erro.code not in (500, 502, 503, 504) or tentativa == tentativas:
                    raise ErroEmbedding(f"HTTP {erro.code}: {detalhe}") from erro
                time.sleep(5 * tentativa)
            except (urllib.error.URLError, TimeoutError, KeyError, json.JSONDecodeError) as erro:
                if tentativa == tentativas:
                    raise ErroEmbedding(f"falha no Gemini: {erro}") from erro
                time.sleep(3 * tentativa)
    return saida


# ---------- Entrada única ----------

def gerar(textos, tarefa, modelo=None, chave=None):
    """Vetores normalizados. tarefa: "pergunta" ou "documento"."""
    assert tarefa in ("pergunta", "documento")
    modelo = modelo or modelo_atual()
    if not textos:
        return []
    if modelo in MODELOS_ONNX:
        return _onnx(textos, tarefa, modelo)
    if modelo.startswith("st:"):
        return _st(textos, tarefa, modelo[3:])
    if modelo == "gemini-embedding-001":
        return _gemini(textos, tarefa, chave)
    raise ErroEmbedding(f"modelo de embedding desconhecido: {modelo}")


def identificador(modelo=None):
    """Nome do modelo + impressão digital do arquivo (quando há arquivo local). Vai no índice."""
    modelo = modelo or modelo_atual()
    if modelo in MODELOS_ONNX:
        return f"{modelo}@{_carregar_onnx(modelo)[2]}"
    return modelo
