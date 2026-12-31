"""Compilação em lote, de ponta a ponta numa cópia da wiki, com modelo falso (sem rede)."""
import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from caex.comum.caminhos import CONHECIMENTO, RAIZ
from caex.ingestao import compilacao  # noqa: E402
from caex.ingestao import compilador
from caex.ingestao import erros
from caex.ingestao import manifesto
PAGINA = "wiki/processos/assembleia.md"


def triada(pasta, nome, cab, texto):
    (pasta / nome).write_text("<!-- triagem\n" + json.dumps(cab, ensure_ascii=False) + "\n-->\n\n" + texto, encoding="utf-8")


def modelo_bom(prompt):
    sid = re.search(r"Identificador: (\S+)", prompt).group(1)
    return json.dumps({"fatos_novos": [], "mudancas": [], "contradicoes": [], "lacunas": [], "operacoes": [
        {"tipo": "adicionar_linha", "pagina": PAGINA, "secao": "O que as fontes dizem",
         "texto": f"A assembleia de teste aprovou o calendário. [fonte: {sid}]"}]})


class TestCompilacao(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "evals").mkdir()
        shutil.copy(RAIZ / "evals" / "perguntas.json", self.tmp / "evals" / "perguntas.json")
        for pasta in ("wiki", "fontes"):
            shutil.copytree(CONHECIMENTO / pasta, self.tmp / pasta)
        self.triado = self.tmp / "entrada" / "triado"
        self.triado.mkdir(parents=True)
        triada(self.triado, "2030-08-18_ata-assembleia_ata.md",
               {"titulo": "Ata do CAEX 18-08-2030", "tipo": "ata-assembleia", "data": "2030-08-18",
                "origem": "compilado/2030/Agosto/ata.docx"},
               "Ata do CAEX. A assembleia aprovou o calendário de oficinas do semestre e a Feira de Projetos.")
        triada(self.triado, "2028-11-27_outro_regimento.md",
               {"titulo": "Regimento_Geral", "tipo": "outro", "data": "2028-11-27",
                "origem": "compilado/Normas/Regimento_Geral.pdf"},
               ("Artigo. O conselho universitário delibera sobre o regimento e a graduação.\n\n" * 1200))
        triada(self.triado, "sem-data_outro_lista.md", {"titulo": "Lista", "tipo": "outro", "data": None},
               "Lista de comissões do instituto, com representantes discentes e suplentes.")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_plano_sugere_autoridade_e_deixa_sem_data_fora(self):
        plano = compilacao.montar_plano(self.triado)
        por = {i["arquivo"]: i for i in plano["fontes"]}
        regimento = por["2028-11-27_outro_regimento.md"]
        self.assertEqual((regimento["tipo"], regimento["autoridade"]), ("oficial", "oficial"))
        self.assertGreater(regimento["partes"], 1)
        self.assertFalse(por["sem-data_outro_lista.md"]["incluir"])
        self.assertEqual(plano["fontes"][0]["grupo"], "normas-e-documentos")

    def test_rodar_registra_compila_e_e_retomavel(self):
        plano = compilacao.montar_plano(self.triado)
        feitos = compilacao.rodar(self.tmp, plano, modelo_bom, pasta_triada=self.triado)
        self.assertEqual(feitos["compilado"], 2)
        registrados = manifesto.ids_manifesto(self.tmp)
        ids = [i["id"] for i in plano["fontes"] if i["status"] == "compilado"]
        for sid in ids:
            self.assertIn(sid, registrados)
            self.assertTrue((self.tmp / registrados[sid]["arquivo"]).exists())
        oficial = [registrados[s] for s in ids if s.startswith("OFI-")][0]
        self.assertEqual(oficial["autoridade"], "oficial")
        pagina = (self.tmp / PAGINA).read_text(encoding="utf-8")
        for sid in ids:
            self.assertIn(f"[fonte: {sid}]", pagina)
        # rodar de novo não chama o modelo nem registra outra vez
        n_fontes = len(manifesto.ids_manifesto(self.tmp))
        compilacao.rodar(self.tmp, plano, lambda p: self.fail("não devia chamar"), pasta_triada=self.triado)
        self.assertEqual(len(manifesto.ids_manifesto(self.tmp)), n_fontes)

    def test_proposta_invalida_desfaz_e_marca_falha(self):
        antes = (self.tmp / PAGINA).read_text(encoding="utf-8")
        plano = compilacao.montar_plano(self.triado)

        def ruim(prompt):  # cita uma fonte que não existe: o código recusa nas 3 tentativas
            return json.dumps({"operacoes": [{"tipo": "adicionar_linha", "pagina": PAGINA, "secao": "O que as fontes dizem",
                                              "texto": "Fato inventado. [fonte: ATA-1999-01-01]"}]})
        feitos = compilacao.rodar(self.tmp, plano, ruim, limite=1, pasta_triada=self.triado)
        self.assertEqual(feitos["falhou"], 1)
        self.assertEqual((self.tmp / PAGINA).read_text(encoding="utf-8"), antes)
        self.assertTrue(plano["fontes"][0]["erros"])

    def test_cota_diaria_para_o_lote(self):
        plano = compilacao.montar_plano(self.triado)
        chamadas = []

        def sem_cota(prompt):
            chamadas.append(1)
            raise erros.ErroApi("cota diária esgotada em m (X-PerDay): tente amanhã")
        feitos = compilacao.rodar(self.tmp, plano, sem_cota, pasta_triada=self.triado)
        self.assertEqual(len(chamadas), 1)
        self.assertEqual(feitos.get("parou_na_cota"), 1)

    def test_contexto_recortado_tem_indice_e_paginas_relacionadas(self):
        ctx = compilacao.contexto_recortado("assembleia mesa votação")(self.tmp)
        self.assertIn('caminho="wiki/index.md"', ctx)
        self.assertLess(len(ctx), len(compilador.montar_contexto_numerado(self.tmp)))


if __name__ == "__main__":
    unittest.main()
