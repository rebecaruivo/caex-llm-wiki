import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from caex.chat import busca_hibrida as bh  # noqa: E402

PAGINA = """---
id: reingresso
titulo: Reingresso
fontes: [OFI-1]
---
# Reingresso
## Resumo
Normas para reingresso de graduados em nova habilitação.
## O que as fontes dizem
### Regra antiga
- Vale a Resolução 27. [fonte: OFI-1]
## Quem procurar
Conselho de Curso.
## Páginas relacionadas
- [Matrícula](matricula.md)
"""


def wiki_falsa(raiz):
    (raiz / "wiki/processos").mkdir(parents=True)
    (raiz / "wiki/index.md").write_text("# Índice\n- [Reingresso](processos/reingresso.md)\n", encoding="utf-8")
    (raiz / "wiki/log.md").write_text("# Log\nreingresso reingresso\n", encoding="utf-8")
    (raiz / "wiki/processos/reingresso.md").write_text(PAGINA, encoding="utf-8")
    (raiz / "wiki/processos/matricula.md").write_text(
        "---\ntitulo: Regime de matrícula\n---\n# Regime de matrícula\n## Resumo\nTrancamento de disciplina "
        "até a metade do semestre.\n", encoding="utf-8")
    (raiz / "wiki/gestao.md").write_text(
        "# Gestão atual do CA\nQuem ocupa hoje cada cargo da diretoria.\n", encoding="utf-8")


class TestSecoes(unittest.TestCase):
    def test_trilha_de_titulos_e_secoes_repetidas_fora(self):
        secoes = bh.secoes_da_pagina("wiki/processos/reingresso.md", PAGINA)
        trilhas = [s.trilha for s in secoes]
        self.assertEqual(trilhas, ["Reingresso > Resumo", "Reingresso > O que as fontes dizem > Regra antiga"])
        self.assertNotIn("Conselho de Curso", " ".join(s.texto for s in secoes))

    def test_secao_longa_e_dividida_sem_cortar_linha(self):
        linhas = "\n".join(f"- item {i} " + "x" * 90 for i in range(40))
        secoes = bh.secoes_da_pagina("wiki/g.md", f"# Glossário\n{linhas}\n")
        self.assertGreater(len(secoes), 1)
        self.assertTrue(all(len(s.texto) <= bh.MAX_CARACTERES for s in secoes))
        self.assertEqual(sum(s.texto.count("- item") for s in secoes), 40)

    def test_id_muda_quando_o_texto_muda(self):
        a = bh.Secao("wiki/a.md", "A", "um")
        self.assertNotEqual(a.id, bh.Secao("wiki/a.md", "A", "dois").id)
        self.assertEqual(a.id, bh.Secao("wiki/a.md", "A", "um").id)

    def test_index_e_log_ficam_fora(self):
        with tempfile.TemporaryDirectory() as d:
            wiki_falsa(Path(d))
            paginas = {s.pagina for s in bh.carregar_secoes(d)}
        self.assertNotIn("wiki/index.md", paginas)
        self.assertNotIn("wiki/log.md", paginas)


class TestPalavras(unittest.TestCase):
    def test_radical_junta_plural_e_derivadas(self):
        self.assertEqual(bh.termos("diretores")[0], bh.termos("diretoria")[0])
        self.assertEqual(bh.termos("revalidação")[0], bh.termos("revalidar")[0])
        self.assertIn("ru", bh.termos("o RU do campus"))

    def test_bm25_prefere_a_secao_certa(self):
        with tempfile.TemporaryDirectory() as d:
            wiki_falsa(Path(d))
            secoes = bh.carregar_secoes(d)
            ordem = bh.ranking_bm25("até quando posso trancar uma disciplina?", secoes)
        self.assertEqual(secoes[ordem[0]].pagina, "wiki/processos/matricula.md")

    def test_rrf_junta_duas_listas(self):
        self.assertEqual(bh.rrf([1, 2, 3], [3, 1])[0], 1)
        self.assertEqual(set(bh.rrf([1], [2])), {1, 2})


class TestBuscar(unittest.TestCase):
    def test_sem_vetores_cai_para_palavras_com_aviso(self):
        with tempfile.TemporaryDirectory() as d:
            wiki_falsa(Path(d))
            r = bh.buscar("reingresso de graduados", d, chave="x")
        self.assertEqual(r["modo"], "palavras")
        self.assertIn("indexar", r["aviso"])
        self.assertEqual(r["paginas"][0], "wiki/processos/reingresso.md")

    def test_pergunta_de_cargo_sempre_traz_gestao(self):
        with tempfile.TemporaryDirectory() as d:
            wiki_falsa(Path(d))
            r = bh.buscar("quem é o presidente?", d, modo="palavras")
        self.assertIn("wiki/gestao.md", r["paginas"])

    def test_vetores_acham_sem_palavra_em_comum(self):
        with tempfile.TemporaryDirectory() as d:
            wiki_falsa(Path(d))
            secoes = bh.carregar_secoes(d)
            # Vetor 1 só para a seção de matrícula; a pergunta aponta para ele.
            vetores = {s.id: ([1.0, 0.0] if "matricula" in s.pagina else [0.0, 1.0]) for s in secoes}
            r = bh.buscar("pausar o curso", d, modo="hibrida", vetores=vetores, vetor_pergunta=[1.0, 0.0])
        self.assertEqual(r["modo"], "hibrida")
        self.assertEqual(r["paginas"][0], "wiki/processos/matricula.md")


class TestIndexar(unittest.TestCase):
    def test_gera_so_o_que_falta_e_apaga_o_que_sumiu(self):
        chamadas = []

        def gerar(textos):
            chamadas.append(len(textos))
            return [[1.0, 0.0] for _ in textos]

        with tempfile.TemporaryDirectory() as d:
            raiz = Path(d)
            wiki_falsa(raiz)
            primeira = bh.indexar(raiz, gerar=gerar, identificador="falso@1")
            segunda = bh.indexar(raiz, gerar=gerar, identificador="falso@1")
            (raiz / "wiki/processos/matricula.md").unlink()
            terceira = bh.indexar(raiz, gerar=gerar, identificador="falso@1")
            salvo = json.loads((raiz / bh.ARQUIVO_VETORES).read_text(encoding="utf-8"))
            outro_modelo = bh.indexar(raiz, gerar=gerar, identificador="falso@2")
        self.assertEqual(primeira["novas"], primeira["total"])
        self.assertEqual(segunda["novas"], 0)
        self.assertEqual(terceira["removidas"], 1)
        self.assertEqual(len(chamadas), 2)
        self.assertEqual(len(salvo["vetores"]), terceira["total"])
        self.assertEqual(salvo["modelo"], "falso@1")
        self.assertEqual(outro_modelo["novas"], outro_modelo["total"])  # modelo novo: tudo de novo

    def test_indice_de_outro_modelo_cai_para_palavras(self):
        original = bh.emb.identificador
        bh.emb.identificador = lambda modelo=None: "e5-small@novo"
        try:
            with tempfile.TemporaryDirectory() as d:
                raiz = Path(d)
                wiki_falsa(raiz)
                bh.indexar(raiz, gerar=lambda t: [[1.0, 0.0] for _ in t], identificador="e5-small@velho")
                r = bh.buscar("reingresso", raiz)
        finally:
            bh.emb.identificador = original
        self.assertEqual(r["modo"], "palavras")
        self.assertIn("e5-small@velho", r["aviso"])

    def test_contexto_comeca_pelo_indice(self):
        with tempfile.TemporaryDirectory() as d:
            wiki_falsa(Path(d))
            contexto = bh.montar_contexto(["wiki/processos/reingresso.md"], d)
        self.assertTrue(contexto.startswith('<pagina caminho="wiki/index.md">'))
        self.assertIn("wiki/processos/reingresso.md", contexto)
        self.assertNotIn("id: reingresso", contexto)
        self.assertNotIn("matricula.md\">", contexto)


class TestVetores(unittest.TestCase):
    def test_prefixos_do_e5(self):
        config = bh.emb.MODELOS_ONNX["e5-small"]
        self.assertEqual(bh.emb.com_prefixo(["oi"], "pergunta", config), ["query: oi"])
        self.assertEqual(bh.emb.com_prefixo(["oi"], "documento", config), ["passage: oi"])

    def test_media_ignora_o_enchimento(self):
        import numpy as np
        estados = np.array([[[1.0, 0.0], [3.0, 2.0], [100.0, 100.0]]])
        mascara = np.array([[1, 1, 0]])
        self.assertEqual(bh.emb.media_com_mascara(estados, mascara).tolist(), [[2.0, 1.0]])

    def test_normalizar(self):
        self.assertAlmostEqual(sum(x * x for x in bh.emb.normalizar([3, 4])), 1.0)

    def test_normalizar_float32_do_numpy_vira_json(self):
        import json
        import numpy as np
        v = bh.emb.normalizar(np.array([3, 4], dtype=np.float32))
        self.assertEqual(json.loads(json.dumps([round(x, 5) for x in v])), [0.6, 0.8])

    def test_modelo_desconhecido_vira_erro_de_embedding(self):
        with self.assertRaises(bh.ErroEmbedding):
            bh.emb.gerar(["x"], "pergunta", modelo="nao-existe")

    def test_cache_na_vercel_vai_para_tmp(self):
        import os
        antes = dict(os.environ)
        try:
            os.environ.pop("EMBEDDING_CACHE", None)
            os.environ["VERCEL"] = "1"
            self.assertEqual(str(bh.emb.pasta_cache()), "/tmp/caex-embeddings")
        finally:
            os.environ.clear()
            os.environ.update(antes)


if __name__ == "__main__":
    unittest.main()
