"""PDF in documento modificabile (editabile.py e /editabile): intestazione, logo e numero di
pagina ripetuti spostati in intestazione e piè di pagina, nota a piè di pagina rimasta nel
testo, paragrafo spezzato tra due pagine ricomposto, immagini incorporate con le loro
dimensioni, punti elenco disegnati come immagini tolti, pagine scansionate segnalate e poi
rimesse al loro posto con le trascrizioni (del RAG), DOCX e ODT con LibreOffice. Impaginazione
ricostruita (impaginazione.py): allineamenti, caratteri, righe da compilare, caselle, tabelle,
riquadri, sottolineature, timbri, paragrafi e salti di pagina. Ritocchi: foto affiancate sulla stessa riga
(ridotte se non ci stanno), tabelle con la griglia, titoli in proporzione, sottolineature
lunghe tolte, testo evidenziato in grassetto.
    cd converter/tests && python test_editabile.py
"""

from __future__ import annotations

import asyncio
import io
import re
import shutil
import sys
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import editabile  # noqa: E402
from main import Settings, create_app  # noqa: E402

PARAGRAFO = (
    "Il dirigente, vista la proposta del responsabile del procedimento e verificata la regolarità "
    "dell'istruttoria, dispone quanto segue in merito all'affidamento del servizio"
)


def png(larghezza: int, altezza: int, colore=(0.1, 0.3, 0.7)) -> bytes:
    import pymupdf

    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, larghezza, altezza), False)
    pixmap.set_rect(pixmap.irect, tuple(int(c * 255) for c in colore))
    return pixmap.tobytes("png")


def pdf_di_prova(scansionata: bool = False) -> bytes:
    import pymupdf

    documento = pymupdf.open()
    logo = png(300, 90)
    for n in range(1, 4):
        pagina = documento.new_page()  # A4 verticale: 595 x 842 punti
        pagina.insert_image(pymupdf.Rect(50, 30, 200, 75), stream=logo)
        pagina.insert_text((220, 60), "COMUNE DI PROVA - Settore Affari generali", fontsize=10)
        y = 130
        if n == 1:
            pagina.insert_text((50, y), "Determinazione n. 12 del 3 marzo 2026", fontsize=16)
            y += 40
        for k in range(6):
            pagina.insert_textbox(pymupdf.Rect(50, y, 545, y + 60), f"{k + 1}. {PARAGRAFO} ({n}.{k}).", fontsize=11)
            y += 70
        if n == 2:
            pagina.insert_text((50, y + 10), "Elenco dei documenti:", fontsize=11)
            pagina.insert_image(pymupdf.Rect(55, y + 22, 60, y + 27), stream=png(8, 8, (0, 0, 0)))  # punto elenco
            pagina.insert_text((70, y + 28), "relazione tecnica", fontsize=11)
            pagina.insert_text((50, 760), "1 Nota: il servizio è finanziato con fondi del PNRR.", fontsize=8)
        if n == 1:  # il paragrafo continua nella pagina successiva
            pagina.insert_text((50, 780), "Il presente atto è trasmesso al servizio finanziario per", fontsize=11)
        if n == 2:
            pagina.insert_text((50, 120), "il visto di regolarità contabile.", fontsize=11)
        pagina.insert_text((290, 815), str(n), fontsize=9)
    if scansionata:
        pagina = documento.new_page()
        pagina.insert_image(pagina.rect, stream=png(400, 560, (0.95, 0.95, 0.95)))
    return documento.tobytes()


class Editabile(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.statistiche = editabile.Statistiche()
        cls.html = asyncio.run(editabile.pdf_in_html(pdf_di_prova(), in_processo=False, statistiche=cls.statistiche))
        cls.corpo = cls.html.split('<div title="header">', 1)[1].split("</div>", 1)[1].split('<div title="footer">', 1)[0]

    def test_intestazione_e_pie_di_pagina(self):
        intestazione = self.html.split('<div title="header">', 1)[1].split("</div>", 1)[0]
        self.assertIn("COMUNE DI PROVA", intestazione)
        self.assertIn("<img ", intestazione)  # il logo
        pie = self.html.split('<div title="footer">', 1)[1].split("</div>", 1)[0]
        self.assertIn("<sdfield type=PAGE", pie)  # numero di pagina come campo
        self.assertNotIn("COMUNE DI PROVA", self.corpo)  # tolta dal testo di ogni pagina
        self.assertTrue(self.statistiche.intestazione and self.statistiche.pie_di_pagina)
        self.assertEqual(self.statistiche.pagine, 3)

    def test_testo_note_e_paragrafi(self):
        self.assertIn("Determinazione n. 12", self.corpo)
        self.assertIn("finanziato con fondi del PNRR", self.corpo)  # la nota resta nel testo
        self.assertRegex(testo_di(self.corpo), r"servizio finanziario per\s+il visto di regolarità contabile")

    def test_immagini(self):
        self.assertEqual(self.corpo.count("<img "), 0)  # il punto elenco disegnato è tolto
        self.assertRegex(self.html, r'<img width="\d+" height="\d+" src="data:image/png;base64,')
        self.assertEqual(self.statistiche.immagini, self.html.count("<img "))

    def test_pagina_scansionata(self):
        with self.assertRaises(editabile.PagineDaTrascrivere) as e:
            asyncio.run(editabile.pdf_in_html(pdf_di_prova(True), in_processo=False))
        self.assertEqual(e.exception.pagine, [4])  # la quarta, numerate da 1
        statistiche = editabile.Statistiche()
        html = asyncio.run(editabile.pdf_in_html(
            pdf_di_prova(True), trascrizioni={4: "Allegato scansionato: verbale di consegna."}, in_processo=False,
            statistiche=statistiche,
        ))  # fmt: skip
        self.assertIn("verbale di consegna", html)
        self.assertEqual(statistiche.pagine_ocr, 1)

    def test_separazione_senza_ripetizioni(self):
        doc = editabile.separa_intestazioni(["# Titolo\n\nTesto unico."])
        self.assertEqual((doc.intestazione, doc.pie_di_pagina, doc.pagine), ([], [], ["# Titolo\n\nTesto unico."]))
        # le righe di una tabella non sono intestazioni, anche se si ripetono
        tabella = "| Sezione | Ambito |\n|---|---|\n| A | B |"
        doc = editabile.separa_intestazioni([tabella, tabella, tabella])
        self.assertEqual(doc.intestazione, [])


def data_uri(larghezza: int, altezza: int) -> str:
    import base64

    return "data:image/png;base64," + base64.b64encode(png(larghezza, altezza)).decode()


class Ritocchi(unittest.TestCase):
    """Ritocchi dell'HTML validi per qualsiasi documento."""

    def _html(self, *pagine: str) -> str:
        return editabile.in_html(editabile.Documento(pagine=list(pagine)))

    def test_foto_affiancate_sulla_stessa_riga(self):
        import pymupdf

        documento = pymupdf.open()
        pagina = documento.new_page()
        pagina.insert_text((50, 80), "Fotografie del registro prima del restauro.", fontsize=11)
        for k in range(5):  # cinque foto in riga, larghe 110 punti l'una
            pagina.insert_image(pymupdf.Rect(50 + k * 100, 100, 140 + k * 100, 220), stream=png(300, 400, (0.6, 0.4, 0.2)))
        pagina.insert_text((50, 260), "Stato di conservazione: buono.", fontsize=11)
        html = asyncio.run(editabile.pdf_in_html(documento.tobytes(), in_processo=False))
        riga = re.search(r"<p[^>]*>((?:\s*<img [^>]+>\s*){2,})</p>", html)
        self.assertIsNotNone(riga, html[:2000])
        larghezze = [int(w) for w in re.findall(r'width="(\d+)"', riga.group(1))]
        self.assertEqual(len(larghezze), 5)
        self.assertLessEqual(sum(larghezze), editabile.LARGHEZZA_MASSIMA)
        self.assertNotIn("Stato di conservazione", riga.group(0))  # il testo dopo resta un paragrafo

    def test_riga_troppo_larga_ridotta_e_immagini_grandi_separate(self):
        piccola, grande = f"![]({data_uri(450, 300)})", f"![]({data_uri(1200, 600)})"  # 288 e 768 px a 96 dpi
        html = self._html("\n".join([piccola, piccola, piccola]))
        larghezze = [int(w) for w in re.findall(r'width="(\d+)"', html)]
        self.assertEqual(len(larghezze), 3)
        self.assertLessEqual(sum(larghezze) + 2 * editabile.SPAZIO_IMMAGINI, editabile.LARGHEZZA_MASSIMA)
        html = self._html(f"{grande}\n\n{grande}")
        self.assertEqual(len(re.findall(r"<p><img ", html)), 2)  # una per paragrafo
        self.assertEqual(re.findall(r'width="(\d+)"', html), [str(editabile.LARGHEZZA_MASSIMA)] * 2)

    def test_tabelle_titoli_sottolineature_evidenziato(self):
        html = self._html(
            "# Relazione\n\n## Preventivo dei costi\n\n| Voce | Importo |\n|---|---|\n| Materiali | 350 € |\n\n"
            "<u>carte:</u> tutte le carte presentano macchie.\n\n"
            "<u>Legatura: la pergamena della coperta è molto deformata e sporca, con lacerazioni</u> e lacune.\n\n"
            "<mark>Novare Servando</mark> restauro"
        )
        self.assertIn('<table border="1" cellspacing="0" cellpadding="4">', html)
        self.assertIn('<h1 style="font-size: 16pt">Relazione</h1>', html)
        self.assertIn('<h2 style="font-size: 14pt">Preventivo dei costi</h2>', html)
        self.assertIn("<u>carte:</u>", html)  # l'etichetta breve resta sottolineata
        self.assertIn("<p>Legatura: la pergamena", html)  # la riga intera no
        self.assertIn("<b>Novare Servando</b>", html)
        self.assertNotIn("<mark>", html)


def pdf_modulo() -> bytes:
    """Un modulo di due pagine: righe da compilare e caselle disegnate, testo posizionato."""
    import pymupdf

    documento = pymupdf.open()
    for n in range(2):
        pagina = documento.new_page()
        pagina.draw_rect(pagina.rect, color=None, fill=(1, 1, 1))  # sfondo, come LibreOffice Draw
        pagina.insert_text((56.7, 800), "Informativa sul trattamento dei dati personali.", fontsize=8)
        if n == 0:
            titolo = "DOMANDA DI PATROCINIO"
            larghezza = pymupdf.get_text_length(titolo, fontname="hebo", fontsize=14)
            pagina.insert_text(((pagina.rect.width - larghezza) / 2, 70), titolo, fontname="hebo", fontsize=14)
            pagina.insert_text((300, 120), "Luogo,", fontsize=12)
            pagina.draw_line((340, 121), (430, 121), width=0.7)
            pagina.insert_text((440, 120), "Data", fontsize=12)
            pagina.draw_line((470, 121), (533, 121), width=0.7)
            pagina.insert_text((56.7, 170), "Il/La sottoscritto/a", fontsize=12)
            pagina.draw_line((170, 171), (533, 171), width=0.7)
            pagina.insert_text((56.7, 200), "Sede in Via/Piazza", fontsize=12)
            pagina.draw_line((165, 201), (330, 201), width=0.7)
            pagina.insert_text((340, 200), "Comune di", fontsize=12)
            pagina.draw_line((400, 201), (533, 201), width=0.7)
            pagina.insert_text((56.7, 230), "L'associazione è iscritta all'albo?", fontsize=12)
            pagina.draw_rect(pymupdf.Rect(400, 216, 426, 235), width=0.9)
            pagina.insert_text((405, 230), "SI", fontsize=12)
            pagina.draw_rect(pymupdf.Rect(436, 216, 462, 235), width=0.9)
            pagina.insert_text((440, 230), "NO", fontsize=12)
        else:
            pagina.insert_text((230, 70), "SI DICHIARA", fontname="hebo", fontsize=12)
            pagina.insert_text((60, 100), "•", fontsize=12)
            pagina.insert_text((75, 100), "che l'iniziativa non è in contrasto con i principi fondamentali della Costituzione,", fontsize=11)
            pagina.insert_text((75, 121), "della legge e dello Statuto.", fontsize=11)
            pagina.draw_rect(pymupdf.Rect(56.7, 140, 72, 155), width=0.9)
            pagina.insert_text((90, 152), "Bozza del materiale promozionale", fontsize=12)
            pagina.insert_text((350, 200), "Firma", fontsize=12)
            pagina.draw_line((350, 230), (533, 230), width=0.7)
    return documento.tobytes()


def pagina_html(disegna, pagine: int = 1) -> str:
    """HTML di un PDF di `pagine` pagine A4 disegnate da `disegna(pagina, numero)`."""
    import pymupdf

    documento = pymupdf.open()
    for n in range(pagine):
        disegna(documento.new_page(), n)
    return asyncio.run(editabile.pdf_in_html(documento.tobytes(), in_processo=False))


def testo_di(html: str) -> str:
    return re.sub(r"<[^>]+>", "", html).replace("\u00a0", " ")


def scrivi(pagina, righe, x: float = 57, y: float = 80, passo: float = 14, **opzioni) -> None:
    for k, riga in enumerate(righe):
        pagina.insert_text((x, y + k * passo), riga, fontsize=opzioni.pop("fontsize", 11), **opzioni)


class Moduli(unittest.TestCase):
    """Modulo con righe da compilare e caselle disegnate."""

    @classmethod
    def setUpClass(cls):
        cls.html = asyncio.run(editabile.pdf_in_html(pdf_modulo(), in_processo=False))
        cls.corpo = cls.html.split("</head><body>", 1)[1].split('<div title="footer">', 1)[0]

    def test_righe_da_compilare_e_caselle(self):
        testo = testo_di(self.corpo)
        self.assertRegex(testo, r"Il/La sottoscritto/a\s*_{20,}")
        self.assertRegex(testo, r"Sede in Via/Piazza\s*_{10,}\s+Comune di\s*_{10,}")  # due campi, una riga
        self.assertRegex(testo, r"albo\?\s+☐ SI\s+☐ NO")
        self.assertRegex(testo, r"☐\s+Bozza del materiale")

    def test_allineamenti_e_caratteri(self):
        stile = {testo_di(c).split()[0]: s for s, c in re.findall(r'<p [^>]*?style="([^"]*)">(.*?)</p>', self.corpo) if testo_di(c).strip()}
        self.assertIn("text-align:center", stile["DOMANDA"])
        self.assertIn("text-align:right", stile["Luogo,"])
        self.assertIn("margin-left", stile["Firma"])
        self.assertRegex(self.corpo, r"<b>DOMANDA DI PATROCINIO</b>")
        self.assertIn("font-family:'Arial'; font-size:12pt", self.corpo)  # Helvetica -> Arial

    def test_paragrafo_ricomposto_e_pagine(self):
        # il punto elenco su due righe è un paragrafo solo, con rientro sporgente
        self.assertRegex(self.corpo, r'text-indent:-[\d.]+pt[^"]*">.*Costituzione,</span> <span[^>]*>della legge')
        self.assertRegex(self.html, r"@page \{ size: 595\.0pt 842\.0pt; margin-left: 5[67]\.\dpt")  # foglio e margini del PDF
        pie = self.html.split('<div title="footer">', 1)[1]
        self.assertIn("Informativa sul trattamento", pie)  # ripetuta: nel piè di pagina
        self.assertNotIn("Informativa", self.corpo)
        self.assertNotIn("data-y", self.html)

    def test_stili(self):
        # Il carattere prevalente è quello di base del documento; un paragrafo di un altro carattere
        # che comincia con un simbolo ha uno stile suo (LibreOffice perde quello del simbolo).
        self.assertIn("body, p, td { font-family:'Arial'; font-size:12pt }", self.html)
        html = editabile._stili("<head></head><p style=\"margin-top:0pt\"><span style=\"font-family:'Arial'; font-size:9pt\"><b>€ 10</b></span></p>"
                                "<p style=\"margin-top:0pt\"><span style=\"font-family:'Arial'; font-size:11pt\">Testo più lungo</span></p>")  # fmt: skip
        self.assertIn("p.s1 { font-family:'Arial'; font-size:9pt; font-weight:bold }", html)
        self.assertEqual(html.count('<p class="s1"'), 1)


class Impaginazione(unittest.TestCase):
    """Documenti qualsiasi."""

    def test_campi_scritti_con_i_trattini(self):
        def disegna(p, n):
            scrivi(p, ["Io sottoscritto ______________________________", "nato a ____________________ il ______________",
                       "con la qualifica di ______________________", "Data ______________ Firma ____________________"], passo=20)  # fmt: skip

        html = pagina_html(disegna, 2)
        self.assertEqual(testo_di(html).count("Firma ___"), 2)  # ripetuta, ma non è un piè di pagina
        self.assertNotIn('title="footer"', html)
        self.assertEqual(len(re.findall(r"<p [^>]*>(?:(?!</p>).)*con la qualifica", html)), 2)  # una riga, un paragrafo

    def test_paragrafo_giustificato(self):
        import pymupdf

        html = pagina_html(lambda p, n: p.insert_textbox(pymupdf.Rect(57, 60, 538, 300), f"{PARAGRAFO}. " * 4, fontsize=11, align=3))
        self.assertIn("text-align:justify", html)
        self.assertEqual(html.count("Il dirigente"), 4)
        self.assertEqual(len(re.findall(r"<p [^>]*>", html)), 1)

    def test_elenco_con_rientri_propri_e_colonne_di_campi(self):
        import pymupdf

        def disegna(p, n):
            scrivi(p, ["Riga normale larga quanto tutta la pagina, per mostrare bene il margine destro del testo corrente"] * 3, y=45, passo=13)
            p.insert_text((80, 100), "2", fontsize=11)
            p.insert_textbox(pymupdf.Rect(100, 89, 500, 200), f"{PARAGRAFO}, con le modalità indicate nel capitolato.", fontsize=11, align=3)
            for x, t in ((57, "CODICE FISCALE"), (260, "TEL."), (400, "FAX")):
                p.insert_text((x, 240), t, fontsize=11)

        html = pagina_html(disegna)
        voce = next(p for p in re.findall(r"<p .*?</p>", html) if "Il dirigente" in p)
        self.assertRegex(voce, r"text-indent:-[\d.]+pt.*text-align:justify; margin-right:\d")
        self.assertIn("capitolato.", voce)  # un paragrafo solo
        self.assertRegex(testo_di(html), r"CODICE FISCALE {10,}TEL\. {10,}FAX")  # le distanze restano

    def test_paragrafo_tra_due_pagine(self):
        def disegna(p, n):
            if n == 0:
                scrivi(p, [f"Riga {k} del testo della determinazione dirigenziale." for k in range(47)], y=70, passo=15)
                p.insert_text((57, 790), "visto il decreto del Presidente che nomina responsabile il dott. Giovan Battista", fontsize=12.7)
            else:
                p.insert_text((57, 70), "Verdi del Settore Ambiente;", fontsize=12.7)
                scrivi(p, [f"Voce {k} del dispositivo della determinazione." for k in range(40)], y=100, passo=15)

        self.assertRegex(testo_di(pagina_html(disegna, 2)), r"Giovan Battista Verdi del Settore")  # maiuscola, ma riga piena

    def test_pagina_corta_e_foglio_orizzontale(self):
        import pymupdf

        html = pagina_html(lambda p, n: scrivi(p, [f"Modulo {n}"] + ["Testo breve della pagina del modulo."] * 5, passo=30), 2)
        self.assertEqual(html.count("page-break-before:always"), 1)
        documento = pymupdf.open()
        scrivi(documento.new_page(width=842, height=595), ["Prospetto orizzontale con un testo abbastanza lungo da leggere."] * 4)
        html = asyncio.run(editabile.pdf_in_html(documento.tobytes(), in_processo=False))
        self.assertIn("size: 842.0pt 595.0pt", html)

    def test_tabella_e_riquadro(self):
        import pymupdf

        def disegna(p, n):
            p.draw_rect(pymupdf.Rect(56, 100, 540, 125), color=None, fill=(0.863, 0.863, 0.863))
            for r in range(5):
                y = 100 + 25 * r
                p.draw_line((56, y), (540, y), width=0.5)
                if r < 4:
                    p.insert_text((60, y + 17), f"Voce numero {r + 1}", fontsize=11)
            for x in (56, 300, 540):
                p.draw_line((x, 100), (x, 200), width=0.5)
            p.insert_image(pymupdf.Rect(400, 103, 430, 122), stream=png(60, 38))
            p.draw_rect(pymupdf.Rect(56, 250, 540, 300), width=1)
            p.insert_text((70, 275), "OGGETTO: affidamento del servizio", fontsize=11)
            p.draw_line((70, 277), (70 + pymupdf.get_text_length("OGGETTO: affidamento del servizio", fontsize=11), 277), width=0.6)

        html = pagina_html(disegna)
        tabelle = re.findall(r"<table .*?</table>", html)
        self.assertEqual(len(re.findall(r"<img ", tabelle[0])), 1)  # la foto resta nella sua cella
        self.assertEqual([(t.count("<tr>"), t.count("<td")) for t in tabelle], [(4, 8), (1, 1)])
        self.assertNotIn("___", html)  # i bordi non sono righe da compilare
        self.assertIn('bgcolor="#dcdcdc"', tabelle[0])
        self.assertRegex(tabelle[1], r"text-decoration:underline[^>]*>OGGETTO")

    def test_forme_invisibili_e_caselle_barrate(self):
        import pymupdf

        def disegna(p, n):
            scrivi(p, ["La Provincia ha approvato il bilancio di previsione."])
            p.draw_rect(pymupdf.Rect(200, 70, 215, 85), color=None, fill=(1, 1, 1), overlay=False)  # sfondo bianco del testo
            for y, barrata in ((120, True), (150, False)):
                q = pymupdf.Rect(57, y, 69, y + 12)
                p.draw_rect(q, width=0.8)
                if barrata:
                    p.draw_line(q.tl, q.br)
                    p.draw_line(q.tr, q.bl)
                p.insert_text((80, y + 10), "autorizzata" if barrata else "da autorizzare", fontsize=11)

        testo = testo_di(pagina_html(disegna))
        self.assertEqual((testo.count("☒"), testo.count("☐")), (1, 1))
        self.assertRegex(testo, r"☒\s+autorizzata")

    def test_timbro_ruotato_e_logo_con_testo_accanto(self):
        import pymupdf

        def disegna(p, n):
            p.insert_image(pymupdf.Rect(57, 40, 107, 90), stream=png(100, 100))
            scrivi(p, ["COMUNE DI PROVA", "Settore Affari generali"], x=120, y=60)
            scrivi(p, [f"{PARAGRAFO[:80]}"] * 6, y=140, passo=22)
            p.draw_rect(pymupdf.Rect(560, 200, 590, 420), width=0.5)
            p.insert_text((572, 400), "Protocollo n. 1234 del 03/03/2026", fontsize=7, rotate=90)

        html = pagina_html(disegna)
        logo = re.search(r'<table [^>]*border="0".*?</table>', html).group(0)
        self.assertIn("<img ", logo)
        self.assertIn("COMUNE DI PROVA", testo_di(logo))
        ultimo = re.findall(r"<p [^>]*>.*?</p>", html)[-1]
        self.assertIn("Protocollo n. 1234", testo_di(ultimo))  # in fondo, non in mezzo al testo

    def test_testo_su_due_colonne_e_illeggibile(self):
        import pymupdf

        import impaginazione

        documento = pymupdf.open()
        pagina = documento.new_page()
        for x in (57, 310):
            scrivi(pagina, ["testo di una colonna di giornale, riga piena"] * 20, x=x)
        self.assertIsNone(impaginazione.ricostruisci(pagina))  # passa alla conversione in Markdown

        class Finta:
            def __init__(self, testo):
                self.testo = testo

            def get_text(self):
                return self.testo

        immagine = impaginazione.come_immagine(pagina)
        self.assertIn("<img ", immagine.html)
        self.assertTrue(editabile._illeggibile(Finta("\x01\x02\x03 \x04a")))
        self.assertFalse(editabile._illeggibile(Finta("Testo normale, perché no? “sì” • € 10")))


class EditabileHttp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = create_app(Settings(_env_file=None)).test_client()

    def _invia(self, contenuto: bytes, nome: str = "atto.pdf", formato: str = "docx", **campi):
        return self.c.post(f"/editabile?formato={formato}", data={"file": (io.BytesIO(contenuto), nome), **campi},
                           content_type="multipart/form-data")  # fmt: skip

    def test_richieste_rifiutate(self):
        self.assertEqual(self._invia(pdf_di_prova(), formato="pdf").status_code, 422)
        self.assertEqual(self._invia(b"x", nome="atto.odt").status_code, 415)
        r = self._invia(pdf_di_prova(True))
        self.assertEqual(r.status_code, 422)  # pagina scansionata senza trascrizione: la legge il RAG
        self.assertIn("scansionate", r.get_json()["detail"])
        self.assertEqual((r.get_json()["codice"], r.get_json()["pagine"]), ("pagine_scansionate", [4]))
        self.assertEqual(self._invia(pdf_di_prova(), trascrizioni="non json").status_code, 422)

    @unittest.skipIf(shutil.which("soffice") is None, "LibreOffice non installato")
    def test_docx_e_odt(self):
        r = self._invia(pdf_di_prova(), formato="docx")
        self.assertEqual(r.status_code, 200, r.data[:300])
        self.assertEqual((r.headers["X-Pagine"], r.headers["X-Pagine-Ocr"]), ("3", "0"))
        with zipfile.ZipFile(io.BytesIO(r.data)) as z:
            nomi = z.namelist()
            self.assertTrue(any(n.startswith("word/header") for n in nomi), nomi)
            self.assertTrue(any(n.startswith("word/media/") for n in nomi), nomi)
            self.assertIn("COMUNE DI PROVA", "".join(z.read(n).decode() for n in nomi if n.startswith("word/header")))
        r = self._invia(pdf_di_prova(True), trascrizioni='{"4": "Allegato scansionato: verbale di consegna."}')
        self.assertEqual((r.status_code, r.headers["X-Pagine-Ocr"]), (200, "1"))
        with zipfile.ZipFile(io.BytesIO(r.data)) as z:
            self.assertIn("verbale di consegna", z.read("word/document.xml").decode())
        r = self._invia(pdf_di_prova(), formato="odt")
        self.assertEqual(r.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(r.data)) as z:
            self.assertIn("<style:header>", z.read("styles.xml").decode())
            self.assertTrue(any(n.startswith("Pictures/") for n in z.namelist()))


if __name__ == "__main__":
    unittest.main()
