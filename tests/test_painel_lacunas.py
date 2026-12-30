"""Painel conta lacuna pela mesma regra do zelador (sem rede)."""
import unittest
from datetime import date

from caex.metricas import painel  # noqa: E402

HOJE = date(2026, 12, 4)


def msg(pergunta, fontes, resposta="Resposta.", avaliacao=None):
    return {"pergunta": pergunta, "fontes": fontes, "resposta": resposta, "avaliacao": avaliacao,
            "do_cache": False, "criado_em": "2026-12-04T03:00:00+00:00"}


class TestLacunas(unittest.TestCase):
    def test_regra_unica(self):
        self.assertTrue(painel.eh_lacuna(msg("a", [])))
        self.assertTrue(painel.eh_lacuna(msg("b", ["ATA-1"], "Não encontrei isso na wiki. Veja [fonte: ATA-1]")))
        self.assertTrue(painel.eh_lacuna(msg("c", ["ATA-1"], avaliacao="lacuna")))
        self.assertFalse(painel.eh_lacuna(msg("d", ["ATA-1"])))

    def test_painel_conta_lacuna_marcada(self):
        mensagens = [msg("Quando é a assembleia?", ["ATA-1"]),
                     msg("Tem armário no CA?", ["ATA-1"], "Não encontrei isso na wiki.", "lacuna"),
                     msg("Quem cuida do site?", [])]
        r = painel.montar_painel(mensagens, [], HOJE)
        t = r["totais"]
        self.assertEqual((t["com_fonte"], t["sem_fonte"], t["lacunas_marcadas"]), (1, 2, 1))
        textos = [l["pergunta"] if isinstance(l, dict) else l for l in r["lacunas_frequentes"]]
        self.assertTrue(any("armário" in str(x) for x in textos))


if __name__ == "__main__":
    unittest.main()
