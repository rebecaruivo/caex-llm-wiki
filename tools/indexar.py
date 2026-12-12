"""Atualiza o índice de vetores da wiki (indice/vetores.json).

Rode depois de compilar, antes do commit:
    python3 tools/indexar.py

Só gera vetor para seção nova ou mudada; o resto é reaproveitado. O modelo padrão (e5-small)
roda no seu computador: sem chave e sem cota. Na primeira vez ele baixa ~135 MB do Hugging Face.
Trocar de modelo (EMBEDDING_MODELO) gera o índice todo de novo, e o site precisa usar o mesmo.
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from caex.chat import busca_hibrida  # noqa: E402
from caex.chat import vetores  # noqa: E402
from caex.chat.oraculo import carregar_env  # noqa: E402


def main():
    carregar_env()
    chave = os.environ.get("GEMINI_API_KEY_INGEST") or os.environ.get("GEMINI_API_KEY")
    print(f"Modelo de embedding: {vetores.modelo_atual()} (cache em {vetores.pasta_cache()})")
    try:
        r = busca_hibrida.indexar(busca_hibrida.ROOT, chave)
    except vetores.ErroEmbedding as erro:
        sys.exit(f"Não consegui gerar os vetores: {erro}")
    print(f"{r['total']} seções na wiki: {r['novas']} vetor(es) novo(s), {r['removidas']} removido(s).")
    print(f"Modelo no índice: {r['modelo']}")
    print(f"Arquivo: {busca_hibrida.ARQUIVO_VETORES} (entra no commit junto com a wiki).")


if __name__ == "__main__":
    main()
