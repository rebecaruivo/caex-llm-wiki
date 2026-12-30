"""Página /wiki: só páginas de wiki/ e fontes do manifesto (sem rede)."""
import unittest

from caex.comum.caminhos import CONHECIMENTO
from caex.conhecimento import navegacao  # noqa: E402


class TestNavegacao(unittest.TestCase):
    def test_le_pagina_e_indice(self):
        self.assertIn("Índice", navegacao.ler_pagina(CONHECIMENTO, None)["texto"])
        self.assertEqual(navegacao.ler_pagina(CONHECIMENTO, "/wiki/contatos.md")["caminho"], "wiki/contatos.md")

    def test_recusa_fora_da_wiki(self):
        for caminho in ("../.env", "wiki/../.env", "fontes/manifest.json", "wiki/../CLAUDE.md",
                        "wiki/nao-existe.md", "app.py", "/etc/passwd"):
            with self.assertRaises(navegacao.NaoEncontrada, msg=caminho):
                navegacao.ler_pagina(CONHECIMENTO, caminho)

    def test_fontes_so_de_uso_wiki(self):
        f = navegacao.fontes(CONHECIMENTO)
        self.assertIn("ATA-2030-03-10", f)
        self.assertNotIn("SUG-2030-04-05", f)  # quarentena
        self.assertTrue(all(v["arquivo"].startswith("fontes/") for v in f.values()))


if __name__ == "__main__":
    unittest.main()
