"""Zelador mais barato e mais atento: raciocínio por agente, detector incremental, normas antigas (sem rede)."""
import importlib.util
import json
import unittest
from datetime import date
from pathlib import Path

from caex.comum.caminhos import RAIZ
from caex import zelador
from caex.zelador import modelo as modelo_zelador  # noqa: E402

_spec = importlib.util.spec_from_file_location("avaliar_contradicao", RAIZ / "tools" / "avaliar_contradicao.py")
avaliar = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(avaliar)


def pagina(caminho, titulo, fatos, fontes=()):
    texto = (f"---\ntitulo: {titulo}\nfontes: [{', '.join(fontes)}]\n---\n## Resumo\nx\n\n## O que as fontes dizem\n"
             + "\n".join(f"- {f}" for f in fatos) + "\n\n## O que ainda não sabemos\n- nada\n")
    return {"caminho": caminho, "titulo": titulo, "texto": texto, "fatos": [f"- {f}" for f in fatos],
            "fontes": list(fontes), "status": "rascunho", "atualizado_em": "2026-11-28", "validado_em": None}


class TestMedidorERaciocinio(unittest.TestCase):
    def test_medidor_separa_raciocinio(self):
        m = zelador.Medidor(zelador.PRECOS_PADRAO)
        m.registrar("detector_contradicao", "gemini-3.5-flash", 1000, 500, 400)
        a = m.resumo()["por_agente"]["detector_contradicao"]
        self.assertEqual((a["tokens_saida"], a["tokens_raciocinio"]), (500, 400))

    def test_ler_raciocinio(self):
        self.assertEqual(zelador.RACIOCINIO_PADRAO, {})  # todos no padrão do modelo até serem medidos
        n = zelador.ler_raciocinio("detector_contradicao=low, coordenador=padrao, moderador=errado",
                                   {"coordenador": "minimal"})
        self.assertEqual(n["detector_contradicao"], "low")
        self.assertNotIn("coordenador", n)  # "padrao" tira o nível: o modelo decide
        self.assertNotIn("moderador", n)    # nível inválido é ignorado

    def test_modelo_que_nao_aceita_nivel_segue_sem(self):
        enviados = []
        original = modelo_zelador._chamar_com_espera

        def falso(pedido, modelo, *a, **k):
            corpo = json.loads(pedido.data)
            enviados.append("thinkingConfig" in corpo["generationConfig"])
            if "thinkingConfig" in corpo["generationConfig"]:
                raise zelador.ErroModelo("falha ao chamar m: HTTP Error 400: Bad Request")
            return {"candidates": [{"content": {"parts": [{"text": '{"ok": 1}'}]}}],
                    "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "thoughtsTokenCount": 3}}
        modelo_zelador._chamar_com_espera = falso
        try:
            m = zelador.Medidor(zelador.PRECOS_PADRAO)
            llm = zelador.criar_llm("k", m, {"coordenador": "minimal"})
            self.assertEqual(llm("p", "m", "coordenador"), {"ok": 1})
            self.assertEqual(llm("p", "m", "coordenador"), {"ok": 1})
        finally:
            modelo_zelador._chamar_com_espera = original
        self.assertEqual(enviados, [True, False, False])  # depois do 400, não manda mais o nível
        self.assertEqual(m.chamadas[0]["tokens_raciocinio"], 3)


class TestDetectorIncremental(unittest.TestCase):
    def setUp(self):
        self.paginas = [
            pagina("wiki/a.md", "Assembleias", ["A assembleia acontece às segundas, às 19h, na sala do CA."]),
            pagina("wiki/b.md", "Frequência das assembleias", ["A assembleia acontece às terças, às 18h, no anfiteatro."]),
            pagina("wiki/c.md", "Acolhida", ["O grupo de acolhida organizou cartazes e boletins diários."]),
            pagina("wiki/pendencias.md", "Pendências", []),
        ]

    def test_paginas_mudadas(self):
        self.assertIsNone(zelador.paginas_mudadas(self.paginas, {}))
        hashes = zelador.hashes_por_pagina(self.paginas)
        hashes["wiki/a.md"] = "velho"
        self.assertEqual(zelador.paginas_mudadas(self.paginas, hashes), ["wiki/a.md"])

    def test_lote_tem_a_vizinha_e_cabe_no_limite(self):
        lotes = zelador.lotes_do_detector(self.paginas, ["wiki/a.md"])
        self.assertIn("wiki/b.md", lotes[0][0])
        self.assertNotIn("wiki/pendencias.md", lotes[0][0])
        muitos = zelador.lotes_do_detector(self.paginas, ["wiki/a.md", "wiki/c.md"], limite=1)
        self.assertEqual(len(muitos), 2)  # passou do limite: divide em lotes

    def test_contradicao_entre_paginas_que_nao_mudaram_e_descartada(self):
        def llm(prompt, modelo, agente):
            self.assertIn("wiki/a.md", prompt.split("## Pendências")[0])  # o foco vai no prompt
            return {"contradicoes": [
                {"pagina_a": "wiki/a.md", "trecho_a": "A assembleia acontece às segundas, às 19h",
                 "pagina_b": "wiki/b.md", "trecho_b": "A assembleia acontece às terças, às 18h", "explicacao": "dia e hora"},
                {"pagina_a": "wiki/b.md", "trecho_a": "A assembleia acontece às terças, às 18h",
                 "pagina_b": "wiki/c.md", "trecho_b": "O grupo de acolhida organizou cartazes", "explicacao": "fora do foco"}]}
        tarefas, extra = zelador.detector_contradicao(self.paginas, llm, "m", ["wiki/a.md"])
        self.assertEqual(len(tarefas), 1)
        self.assertEqual((extra["fora_do_foco"], extra["paginas_mudadas"]), (1, 1))


class TestNormasAntigas(unittest.TestCase):
    def test_norma_antiga_e_nova(self):
        fontes = {"OFI-2005-01-01": {"autoridade": "oficial", "data": "2005-01-01"},
                  "OFI-2028-03-01": {"autoridade": "oficial", "data": "2028-03-01"},
                  "ATA-2030-05-05": {"autoridade": "ca-deliberativa", "data": "2030-05-05"}}
        ps = [pagina("wiki/p/velha.md", "Trancamento", ["x"], ["OFI-2005-01-01", "ATA-2030-05-05"]),
              pagina("wiki/p/atual.md", "Matrícula", ["x"], ["OFI-2005-01-01", "OFI-2028-03-01"]),
              pagina("wiki/p/ca.md", "Assembleia", ["x"], ["ATA-2030-05-05"])]
        tarefas = zelador.normas_antigas(ps, fontes, date(2030, 5, 15))
        self.assertEqual([t["evidencias"][0]["pagina"] for t in tarefas], ["wiki/p/velha.md"])
        self.assertEqual(tarefas[0]["tipo"], "norma_antiga")

    def test_wiki_sem_fonte_oficial_nao_gera_tarefa(self):
        self.assertEqual(zelador.normas_antigas(zelador.ler_paginas(), zelador.ler_fontes(), date(2030, 5, 15)), [])


class TestLacunaMarcada(unittest.TestCase):
    def test_uma_pergunta_marcada_vira_tarefa(self):
        perguntas = [zelador.MARCA_MEMBRO + "Tem armário para o CA?", "Quem cuida do site?"]
        llm = lambda p, m, a: {"temas": [
            {"tema": "armário do ca", "perguntas": [0], "existe_na_wiki": False, "quem_procurar": "gestão"},
            {"tema": "site", "perguntas": [1], "existe_na_wiki": False, "quem_procurar": "gestão"}]}
        tarefas, _ = zelador.cacador_lacunas(perguntas, [], llm, "m", min_perguntas=2)
        self.assertEqual([t["titulo"] for t in tarefas], ['Um membro marcou como lacuna: "armário do ca"'])
        self.assertNotIn(zelador.MARCA_MEMBRO, tarefas[0]["evidencias"][0]["trecho"])

    def test_regras_sem_custo_rodam_mesmo_se_o_coordenador_esquecer(self):
        obs = {"horas_desde_ultima_execucao": {f: None for f in zelador.FERRAMENTAS}, "fontes_novas_na_entrada": 0,
               "perguntas_sem_resposta_novas": 1, "tarefas_abertas": 0, "wiki_mudou_desde_ultima_comparacao": False}
        llm = lambda p, m, a: {"acoes": [{"ferramenta": "cacador_lacunas", "motivo": "pergunta nova"}], "resumo": "x"}
        plano = zelador.planejar(obs, llm, "m", zelador.config(), zelador.Medidor(zelador.PRECOS_PADRAO))
        self.assertEqual([a["ferramenta"] for a in plano["executar"]], ["cacador_lacunas", "auditor_validade"])


class TestGestao(unittest.TestCase):
    def test_mandato_vencido_vira_tarefa(self):
        p = pagina("wiki/gestao.md", "Gestão", [])
        p["texto"] = p["texto"].replace("titulo: Gestão", "titulo: Gestão\nmandato_ate: 2026-11-30")
        self.assertEqual(zelador.gestao_vencida([p], date(2026, 12, 4))[0]["tipo"], "gestao_vencida")
        self.assertEqual(zelador.gestao_vencida([p], date(2026, 11, 1)), [])

    def test_wiki_sem_mandato_nao_gera_tarefa(self):
        self.assertEqual(zelador.gestao_vencida(zelador.ler_paginas(), date(2026, 12, 4)), [])

    def test_ingest_nao_edita_a_gestao(self):
        from caex.ingestao import compilador
        self.assertIn("wiki/gestao.md", compilador.ARQUIVOS_SO_HUMANOS)


class TestEntradaDoModerador(unittest.TestCase):
    def test_so_arquivos_soltos(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            e = Path(tmp)
            (e / "organizado").mkdir()
            (e / "organizado" / "ata.md").write_text("ata organizada", encoding="utf-8")
            (e / "nomes.txt").write_text("Pessoa Fictícia", encoding="utf-8")
            (e / "solta.md").write_text("fonte solta", encoding="utf-8")
            self.assertEqual([a["nome"] for a in zelador.ler_entrada(e, set())], ["solta.md"])


class TestAvaliacao(unittest.TestCase):
    def test_caso_plantado_e_pontuado(self):
        casos = {c["id"]: c for c in json.loads(avaliar.CASOS.read_text(encoding="utf-8"))["casos"]}
        caso = casos["C2-hora-semana"]
        alvo_trecho = "começará às 14h, no Auditório Central"

        def llm(prompt, modelo, agente):
            return {"contradicoes": [{"pagina_a": caso["pagina"], "trecho_a": "começará às 9h, no Auditório Central",
                                      "pagina_b": caso["alvo"], "trecho_b": alvo_trecho, "explicacao": "horário"}]}
        r = avaliar.avaliar_caso(caso, llm, "m", "incremental")
        self.assertTrue(r["acertou"])
        neutro = avaliar.avaliar_caso(casos["N1-mesmo-horario-outras-palavras"], lambda *a: {"contradicoes": []}, "m", "incremental")
        self.assertFalse(neutro["falso_alarme"])


    def test_juntos_uma_chamada_e_pontua_pelo_trecho(self):
        casos = json.loads(avaliar.CASOS.read_text(encoding="utf-8"))["casos"]
        c2 = next(c for c in casos if c["id"] == "C2-hora-semana")
        n1 = next(c for c in casos if c["id"] == "N1-mesmo-horario-outras-palavras")
        chamadas = []

        def llm(prompt, modelo, agente):
            chamadas.append(1)
            return {"contradicoes": [
                {"pagina_a": c2["pagina"], "trecho_a": "começará às 9h, no Auditório Central",
                 "pagina_b": c2["alvo"], "trecho_b": "começará às 14h, no Auditório Central", "explicacao": "x"},
                {"pagina_a": n1["pagina"], "trecho_a": "a sala do CA abre às 9h e fecha às 18h",
                 "pagina_b": "wiki/processos/assembleia.md", "trecho_b": "teve mesa formada por coordenação geral",
                 "explicacao": "alarme falso de propósito"}]}
        resultados, extra = avaliar.avaliar_juntos(casos, llm, "m", "completo")
        por_id = {r["id"]: r for r in resultados}
        self.assertEqual(len(chamadas), 1)
        self.assertTrue(por_id["C2-hora-semana"]["acertou"])
        self.assertFalse(por_id["C1-horario-sala"]["acertou"])
        self.assertTrue(por_id["N1-mesmo-horario-outras-palavras"]["falso_alarme"])
        self.assertFalse(por_id["N2-substituicao-registrada"]["falso_alarme"])


if __name__ == "__main__":
    unittest.main()
