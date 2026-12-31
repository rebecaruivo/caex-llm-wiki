"""Testes do extrator e do organizador com um compilado bagunçado montado na hora (sem rede)."""
import io
import tempfile
import unittest
import zipfile
from pathlib import Path

from caex.comum.caminhos import RAIZ
from caex.ingestao import extrair  # noqa: E402
from caex.ingestao import organizador  # noqa: E402

ATA_1 = ("Ata da Assembleia do CAEX de 05/05/2030. Mesa composta por membros do CAEX. "
         "Foi aprovado por contraste que a Feira de Projetos acontece no segundo semestre, no pátio central. "
         "Também foi aprovado o limite de trinta minutos para cada apresentação dos grupos inscritos.")
ATA_2 = ("Ata de Reunião do CAEX de 08/08/2030. Presentes quatro membros. A oficina de robótica concluiu "
         "o ciclo de quatro encontros e as prioridades do semestre são jogos digitais e eletrônica básica.")
WHATS = "\n".join([
    "12/05/2030 19:30 - Pessoa A: alguém sabe se a assembleia é hoje?",
    "12/05/2030 19:31 - Pessoa B: <Mídia oculta>",
    "12/05/2030 19:32 - Pessoa B: é hoje sim, no pátio central às 19h30",
    "12/05/2030 19:33 - Pessoa C: figurinha omitida",
    "12/05/2030 19:40 - Pessoa A: valeu, vou levar o crachá para votar",
])


def docx(texto):
    corpo = "".join(f"<w:p><w:r><w:t>{linha}</w:t></w:r></w:p>" for linha in texto.split("\n"))
    xml = ('<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats.org/'
           f'wordprocessingml/2006/main"><w:body>{corpo}</w:body></w:document>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", xml)
    return buf.getvalue()


def compilado():
    interno = io.BytesIO()
    with zipfile.ZipFile(interno, "w") as z:
        z.writestr("comunicado.txt", "Comunicado do CAEX: as oficinas de robótica começam na próxima semana na sala 3, sempre às quintas.")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("compilado/atas-2030.docx", docx(ATA_1 + "\n\n" + ATA_2))
        z.writestr("compilado/grupo.txt", WHATS)
        z.writestr("compilado/ata 05-05.md", ATA_1)
        z.writestr("compilado/ata 05-05 (1).md", ATA_1)                       # duplicata exata
        z.writestr("compilado/ata 05-05 revisada.md", ATA_1 + " Revisado.")  # duplicata parecida
        z.writestr("compilado/foto.jpg", b"\xff\xd8\xff")
        z.writestr("compilado/antigos.zip", interno.getvalue())
        z.writestr("__MACOSX/lixo", b"x")
    return buf.getvalue()


class Falso:
    def __init__(self):
        self.chamadas = 0

    def __call__(self, prompt, modelo, agente):
        self.chamadas += 1
        if "Ata de Reunião do CAEX" in prompt and "Ata da Assembleia" in prompt:
            return {"documentos": [
                {"inicio": "Ata da Assembleia do CAEX de 05/05/2030. Mesa composta", "titulo": "Assembleia 05/05",
                 "tipo": "ata-assembleia", "data": "2030-05-05", "resumo": "feira de projetos"},
                {"inicio": "Ata de Reunião do CAEX de 08/08/2030. Presentes", "titulo": "Reunião 08/08",
                 "tipo": "ata-reuniao", "data": "2030-08-08", "resumo": "oficinas"},
                {"inicio": "um início que o modelo inventou e não existe no texto", "titulo": "x", "tipo": "outro"},
            ]}
        # Caso comum: um documento só, começando no início do texto.
        texto = prompt.split("## Arquivo:", 1)[1].split("\n", 1)[1].split("## Resposta", 1)[0].strip()
        return {"documentos": [{"inicio": " ".join(texto.split()[:10]), "titulo": "t", "tipo": "outro"}]}


class TestExtrair(unittest.TestCase):
    def test_compilado_bagunçado(self):
        docs, ignorados = extrair.extrair_bytes("caex.zip", compilado())
        origens = {d["origem"] for d in docs}
        self.assertIn("caex.zip/compilado/antigos.zip/comunicado.txt", origens)  # zip dentro de zip
        self.assertTrue(any(i["motivo"] == "mídia ou binário" for i in ignorados))
        whats = next(d for d in docs if d["formato"] == "whatsapp")
        self.assertNotIn("Mídia oculta", whats["texto"])
        self.assertNotIn("figurinha", whats["texto"])
        doc = next(d for d in docs if d["formato"] == "docx")
        self.assertIn("Ata de Reunião do CAEX", doc["texto"])
        self.assertFalse(any("__MACOSX" in o for o in origens))

    def test_similaridade(self):
        self.assertGreater(extrair.similaridade(ATA_1, ATA_1 + " Revisado."), 0.8)
        self.assertLess(extrair.similaridade(ATA_1, ATA_2), 0.1)
        self.assertGreater(extrair.contido(ATA_1, ATA_1 + "\n" + ATA_2), 0.9)

    @unittest.skipUnless(__import__("importlib").util.find_spec("pypdf") and __import__("importlib").util.find_spec("reportlab"),
                         "pypdf ou reportlab não instalados")
    def test_pdf(self):
        from reportlab.pdfgen import canvas
        buf = io.BytesIO()
        c = canvas.Canvas(buf)
        c.drawString(72, 720, "Ata da Assembleia do CAEX de 05/05/2030 com texto suficiente para contar.")
        c.save()
        docs, _ = extrair.extrair_bytes("ata.pdf", buf.getvalue())
        self.assertIn("Assembleia", docs[0]["texto"])


class TestOrganizar(unittest.TestCase):
    def test_divide_deduplica_e_avisa(self):
        docs, _ = extrair.extrair_bytes("caex.zip", compilado())
        manifesto = {"fontes": [{"id": "ATA-2030-05-05", "tipo": "ata-assembleia", "data": "2030-05-05"}]}
        falso = Falso()
        segmentos, stats = organizador.organizar(docs, falso, "m", RAIZ, manifesto)
        self.assertEqual(stats["duplicatas_exatas"], 1)
        self.assertEqual(stats["inicios_invalidos_descartados"], 1)  # o início inventado não vira documento
        titulos = {s["titulo"] for s in segmentos}
        self.assertIn("Reunião 08/08", titulos)
        # a ata de 05/05 aparece no docx, no .md e na versão revisada: só uma fica útil
        uteis_0505 = [s for s in segmentos if s.get("data") == "2030-05-05" and not s.get("duplicata_de") and s["tipo"] != "conversa"]
        self.assertEqual(len(uteis_0505), 1)
        self.assertEqual(uteis_0505[0]["possivelmente_ja_existe"], ["ATA-2030-05-05"])
        conversa = next(s for s in segmentos if s["tipo"] == "conversa")
        self.assertEqual(conversa["autoridade_sugerida"], "conversa")
        self.assertEqual(conversa["data"], "2030-05-12")
        # WhatsApp não gasta chamada de modelo
        self.assertEqual(falso.chamadas, sum(1 for d in docs if d["formato"] != "whatsapp") - stats["duplicatas_exatas"])

    def test_sem_modelo_grava_e_separa_duplicatas(self):
        docs, _ = extrair.extrair_bytes("caex.zip", compilado())
        segmentos, stats = organizador.organizar(docs, None, None, RAIZ, {})
        with tempfile.TemporaryDirectory() as pasta:
            organizador.gravar(segmentos, pasta)
            principais = list(Path(pasta).glob("*.md"))
            duplicadas = list((Path(pasta) / "duplicatas").glob("*.md"))
            self.assertEqual(len(principais), stats["uteis"])
            self.assertEqual(len(duplicadas), stats["duplicatas_parecidas"])
            self.assertIn("<!-- organizador", principais[0].read_text(encoding="utf-8"))

    def test_localizar_tolera_quebra_de_linha(self):
        texto = "Cabeçalho\nAta da   Assembleia\ndo CAEX de 05/05/2030"
        self.assertIsNotNone(organizador.localizar(texto, "Ata da Assembleia do CAEX de 05/05/2030"))
        self.assertIsNone(organizador.localizar(texto, "curto"))


class TestCaminhosEExtensoes(unittest.TestCase):
    def test_caminho_wsl_no_windows(self):
        # o comando que travou: caminho do WSL digitado no PowerShell
        self.assertEqual(extrair.normalizar_caminho("/mnt/c/Users/pessoa/Downloads/compilado.zip", "nt"),
                         "C:/Users/pessoa/Downloads/compilado.zip")
        self.assertEqual(extrair.normalizar_caminho("/c/Users/x.zip", "nt"), "C:/Users/x.zip")
        self.assertEqual(extrair.normalizar_caminho(r"C:\Users\x.zip", "nt"), r"C:\Users\x.zip")

    def test_caminho_windows_no_wsl(self):
        self.assertEqual(extrair.normalizar_caminho(r"C:\Users\pessoa\Downloads\compilado.zip", "posix"),
                         "/mnt/c/Users/pessoa/Downloads/compilado.zip")
        self.assertEqual(extrair.normalizar_caminho('"/home/x/a.zip"', "posix"), "/home/x/a.zip")

    def test_ponto_no_nome_nao_e_extensao(self):
        self.assertEqual(extrair.sufixo_de("Reunião de planejamento - 09.05.30_"), "")
        self.assertEqual(extrair.sufixo_de("ata.PDF"), ".pdf")
        self.assertEqual(extrair.sufixo_de("ata 22.04.2030"), "")
        texto = ATA_1.encode("utf-8")
        docs, ign = extrair.extrair_bytes("ATA - Reunião de planejamento - 02.05.30_", texto)
        self.assertEqual((len(docs), ign), (1, []))
        docs, _ = extrair.extrair_bytes("Reunião de planejamento - 09.05.30_", docx(ATA_2))
        self.assertEqual(docs[0]["formato"], "docx")

    def test_binario_sem_extensao_e_ignorado(self):
        docs, ign = extrair.extrair_bytes("imagem.adding", b"\x00\x01binario" * 100)
        self.assertEqual(docs, [])
        self.assertIn("binário", ign[0]["motivo"])


if __name__ == "__main__":
    unittest.main()
