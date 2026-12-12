import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from caex.zelador import previa as zelador  # noqa: E402

PAGINA = """---
id: festa
titulo: Festa
tipo: decisao
status: rascunho
fontes: [ATA-2030-01-10]
atualizado_em: 2030-01-10
---
# Festa
## Resumo
Festa do CA.
## O que as fontes dizem
- A festa será em 20/02/2030. [fonte: ATA-2030-01-10]
- O tema é livre. [fonte: ATA-2030-01-10]
## O que ainda não sabemos
- O local.
- O orçamento.
## Quem procurar
Secretaria.
"""


def wiki_falsa(raiz, pagina=PAGINA):
    (raiz / "wiki/decisoes").mkdir(parents=True)
    (raiz / "fontes").mkdir()
    (raiz / "wiki/index.md").write_text("# Índice\n- será em 01/01/2000\n", encoding="utf-8")
    (raiz / "wiki/decisoes/festa.md").write_text(pagina, encoding="utf-8")
    (raiz / "fontes/manifest.json").write_text(json.dumps({"fontes": [
        {"id": "ATA-2030-01-10", "titulo": "Ata", "arquivo": "fontes/atas/a.md", "uso": "wiki"},
        {"id": "ATA-2030-01-20", "titulo": "Ata esquecida", "arquivo": "fontes/atas/b.md", "uso": "wiki"},
        {"id": "X-1", "titulo": "Quarentena", "arquivo": "fontes/x.md", "uso": "quarentena"}]}), encoding="utf-8")


class TestZeladorPrevia(unittest.TestCase):
    def ciclo(self, hoje, pagina=PAGINA):
        with tempfile.TemporaryDirectory() as d:
            wiki_falsa(Path(d), pagina)
            return zelador.ciclo(d, hoje)

    def de(self, tarefas, titulo):
        return [t for t in tarefas if t["titulo"].startswith(titulo)]

    def test_prazo_que_passou_vira_tarefa_alta(self):
        tarefas = self.ciclo(date(2030, 3, 1))
        prazo = self.de(tarefas, "Prazo passou")
        self.assertEqual(len(prazo), 1)
        self.assertEqual(prazo[0]["prioridade"], "alta")
        self.assertEqual(tarefas[0], prazo[0])  # alta vem primeiro
        self.assertNotIn("[fonte:", prazo[0]["detalhe"])

    def test_prazo_futuro_nao_vira_tarefa(self):
        self.assertEqual(self.de(self.ciclo(date(2030, 2, 1)), "Prazo passou"), [])

    def test_pagina_atualizada_depois_do_prazo_nao_cobra(self):
        pagina = PAGINA.replace("atualizado_em: 2030-01-10", "atualizado_em: 2030-02-25")
        self.assertEqual(self.de(self.ciclo(date(2030, 3, 1), pagina), "Prazo passou"), [])

    def test_rascunho_parado(self):
        self.assertEqual(len(self.de(self.ciclo(date(2030, 3, 1)), "Rascunho parado")), 1)
        self.assertEqual(self.de(self.ciclo(date(2030, 1, 20)), "Rascunho parado"), [])

    def test_lacunas_numa_tarefa_por_pagina(self):
        lacunas = self.de(self.ciclo(date(2030, 1, 20)), "2 lacuna")
        self.assertEqual(len(lacunas), 1)
        self.assertIn("O local; O orçamento", lacunas[0]["detalhe"])

    def test_nada_pendente_nao_e_lacuna(self):
        pagina = PAGINA.replace("- O local.\n- O orçamento.", "- Nada pendente sobre esta decisão.")
        self.assertEqual([t for t in self.ciclo(date(2030, 1, 20), pagina) if t["agente"] == "lacunas"], [])

    def test_fonte_sem_pagina_ignora_quarentena(self):
        fontes = [t for t in self.ciclo(date(2030, 1, 20)) if t["agente"] == "fontes"]
        self.assertEqual([t["detalhe"].split()[0] for t in fontes], ["ATA-2030-01-20"])

    def test_indice_fica_fora_e_wiki_nao_muda(self):
        with tempfile.TemporaryDirectory() as d:
            wiki_falsa(Path(d))
            antes = (Path(d) / "wiki/decisoes/festa.md").read_text(encoding="utf-8")
            tarefas = zelador.ciclo(d, date(2030, 3, 1))
            zelador.salvar(tarefas, d, date(2030, 3, 1))
            salvo = json.loads((Path(d) / zelador.ARQUIVO_TAREFAS).read_text(encoding="utf-8"))
            depois = (Path(d) / "wiki/decisoes/festa.md").read_text(encoding="utf-8")
        self.assertFalse(any(t["pagina"] == "wiki/index.md" for t in tarefas))
        self.assertEqual(antes, depois)
        self.assertEqual(len(salvo["tarefas"]), len(tarefas))


if __name__ == "__main__":
    unittest.main()
