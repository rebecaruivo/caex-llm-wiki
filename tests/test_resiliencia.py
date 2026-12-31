"""Chat sem quebrar por limite de uso: cache, modelos reserva e modo sem modelo (sem rede)."""
import unittest

from caex.comum.caminhos import CONHECIMENTO
from caex.conhecimento import palavras  # noqa: E402
from caex.chat import resiliencia  # noqa: E402


class ErroApi(Exception):
    pass


class TestResiliencia(unittest.TestCase):
    def test_lista_de_modelos(self):
        self.assertEqual(resiliencia.modelos_do_chat("lite", {}), ["lite", resiliencia.RESERVA_PADRAO])
        self.assertEqual(resiliencia.modelos_do_chat("lite", {"GEMINI_MODELOS_RESERVA": "a, lite ,b"}), ["lite", "a", "b"])
        self.assertEqual(resiliencia.modelos_do_chat("lite", {"GEMINI_MODELOS_RESERVA": ""}), ["lite"])

    def test_cache_de_qualquer_modelo(self):
        guardado = {"chave-flash": {"resposta": "ok"}}
        achada, modelo = resiliencia.buscar_no_cache(guardado.get, lambda m: f"chave-{m}", ["lite", "flash"])
        self.assertEqual((achada, modelo), ({"resposta": "ok"}, "flash"))
        self.assertEqual(resiliencia.buscar_no_cache({}.get, lambda m: m, ["lite"]), (None, None))

    def test_reserva_quando_o_principal_esgota(self):
        chamados = []

        def responder(modelo):
            chamados.append(modelo)
            if modelo == "lite":
                raise ErroApi("HTTP 429: GenerateRequestsPerDayPerProjectPerModel-FreeTier")
            return {"resposta": f"de {modelo}"}
        resultado, usado, erros = resiliencia.responder_com_reserva(responder, ["lite", "flash"], ErroApi)
        self.assertEqual((resultado["resposta"], usado, chamados), ("de flash", "flash", ["lite", "flash"]))
        self.assertEqual(len(erros), 1)

    def test_sem_nenhum_modelo(self):
        def responder(modelo):
            raise ErroApi("HTTP 429: ...PerDay...")
        with self.assertRaises(resiliencia.SemModelo) as ctx:
            resiliencia.responder_com_reserva(responder, ["lite", "flash"], ErroApi)
        self.assertTrue(ctx.exception.cota_diaria)
        self.assertEqual(len(ctx.exception.erros), 2)

    def test_outro_erro_nao_e_engolido(self):
        def responder(modelo):
            raise KeyError("bug no código")
        with self.assertRaises(KeyError):
            resiliencia.responder_com_reserva(responder, ["lite"], ErroApi)

    def test_resposta_sem_modelo_indica_paginas_reais(self):
        r = resiliencia.resposta_sem_modelo("Como funciona a assembleia do CA?", CONHECIMENTO, cota_diaria=True)
        self.assertIn("5h", r["resposta"])
        caminhos = [p["caminho"] for p in r["paginas_sugeridas"]]
        self.assertIn("wiki/processos/assembleia.md", caminhos)
        self.assertEqual((r["fontes"], r["citacoes_invalidas"]), ([], []))
        self.assertNotIn("wiki/index.md", caminhos)

    def test_resposta_sem_modelo_sem_pagina(self):
        r = resiliencia.resposta_sem_modelo("xyzzy plugh", CONHECIMENTO)
        self.assertEqual(r["paginas_sugeridas"], [])
        self.assertIn("alguns minutos", r["resposta"])

    def test_titulo_vale_mais(self):
        self.assertEqual(palavras.titulo_da_pagina("---\ntitulo: Semana de Integração\n---", "x"), "Semana de Integração")


if __name__ == "__main__":
    unittest.main()
