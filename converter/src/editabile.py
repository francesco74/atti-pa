"""PDF in documento modificabile (DOCX o ODT), per lo strumento "Da PDF a documento
modificabile" (progettazione/strumenti.md).

Pagina per pagina, come la conversione in Markdown di pa-common:
- le pagine con testo si ricostruiscono dalle posizioni, con allineamenti, caratteri, rientri,
  righe da compilare, caselle, tabelle e margini del PDF (impaginazione.py);
- quelle dove la ricostruzione non è affidabile (testo su più colonne, grafici) passano da
  PyMuPDF4LLM con il layout AI e le immagini incorporate (data URI); le immagini che il layout
  riconosce con molto testo dentro (es. una nota stampata come immagine con il testo
  sovrapposto) diventano testo modificabile, quelle con poco testo (loghi, timbri) restano
  immagini;
- quelle con caratteri senza corrispondenza Unicode (si leggono sulla carta, ma il testo
  estratto è illeggibile) restano un'immagine;
- le pagine scansionate non si leggono qui (atti-pa non ha un OCR suo): chi chiama ne riceve
  l'elenco (`PagineDaTrascrivere`), le fa trascrivere dal RAG dell'ente e le ripassa
  (`trascrizioni`); se ne ricava il testo, non le immagini.

Intestazioni e piè di pagina: le righe ai bordi della pagina (testo o immagini) che si
ripetono in almeno metà delle pagine si tolgono dal testo e vanno, una volta sola, in
intestazione e piè di pagina del documento, prese dalla prima pagina in cui compaiono. I
numeri di pagina diventano il campo "numero di pagina". Le note a piè di pagina non si
ripetono: restano in fondo alla loro pagina, cioè subito dopo il testo che le richiama. Le
pagine si susseguono senza interruzioni forzate (il testo modificabile non occupa lo stesso
spazio del PDF), salvo dopo una pagina che finiva molto prima del fondo; un paragrafo spezzato
tra due pagine si ricompone.

Il documento si compone in HTML (Markdown -> HTML con markdown-it) e LibreOffice lo converte:
`<div title="header">` e `<div title="footer">` diventano intestazione e piè di pagina. Ritocchi
per qualsiasi documento: le immagini piccole una dopo l'altra (es. foto affiancate) restano
sulla stessa riga, ridotte se non ci stanno; tabelle con la griglia; titoli in proporzione al
testo; tolte le sottolineature lunghe (PyMuPDF4LLM a volte sottolinea l'intera riga invece
della sola etichetta); il testo evidenziato o colorato diventa grassetto.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import html
import io
import logging
import re
import struct
from collections import Counter
from dataclasses import dataclass, field

from pa_common import processo
from pa_common.conversione import pdf as pdf_pa
from pa_common.errori import ConversioneNonRiuscita, OcrNonDisponibile, TempoScaduto, TroppePagine

import impaginazione

log = logging.getLogger("converter.editabile")


class PagineDaTrascrivere(OcrNonDisponibile):
    """Il PDF ha pagine scansionate senza trascrizione: `pagine`, numerate da 1."""

    def __init__(self, pagine: list[int], totale: int):
        super().__init__(f"{len(pagine)} pagine su {totale} sono scansionate: servono le trascrizioni")
        self.pagine = pagine

DPI_IMMAGINI = 150  # risoluzione delle immagini estratte
TESTO_IN_IMMAGINE = 60  # caratteri oltre i quali un'immagine con testo diventa testo
RIGHE_BORDO = 3  # righe in cima e in fondo alla pagina dove stanno intestazioni e piè
FASCIA_TESTA, FASCIA_PIEDE = 0.22, 0.86  # parte della pagina, in altezza, dove possono stare
IMMAGINE_MINIMA = 16  # px (96 dpi): sotto, in larghezza o in altezza, è una decorazione
SPAZIO_IMMAGINI = 8  # px tra le immagini di una riga
ILLEGGIBILI_MASSIMI = 0.2  # parte di caratteri illeggibili oltre la quale la pagina resta un'immagine
AGIO, FONDO_MINIMO = 20.0, 14.0  # pt: spazio in più in fondo al foglio e margine che resta
LARGHEZZA_MASSIMA = 640  # px (96 dpi): larghezza utile di una pagina A4 con margini normali

_IMMAGINE = re.compile(r"!\[[^\]]*\]\((data:image/[a-z]+;base64,[A-Za-z0-9+/=]+)\)")
_TESTO_IMMAGINE = re.compile(
    r"(?P<img>!\[[^\]]*\]\(data:image/[a-z]+;base64,[A-Za-z0-9+/=]+\))?\s*"
    r"<!-- Start of picture text -->(?P<testo>.*?)<!-- End of picture text -->",
    re.DOTALL,
)
_NUMERO_PAGINA = re.compile(r"^[-–|\s]*(?:pag(?:ina|\.)?\s*)?\d{1,4}(?:\s*(?:di|/)\s*\d{1,4})?[-–|\s]*$", re.IGNORECASE)
_IMG_HTML = re.compile(r'<img src="(data:image/[a-z]+;base64,([A-Za-z0-9+/=]+))"')
_TAG = re.compile(r"<[^>]+>")
_CAMPO_PAGINA = '<sdfield type=PAGE subtype=RANDOM format=PAGE>1</sdfield>'


@dataclass
class Statistiche:
    pagine: int = 0
    pagine_ocr: int = 0
    immagini: int = 0
    intestazione: bool = False
    pie_di_pagina: bool = False


@dataclass
class Documento:
    pagine: list[str]  # Markdown di ogni pagina, senza intestazione e piè di pagina
    intestazione: list[str] = field(default_factory=list)  # righe Markdown
    pie_di_pagina: list[str] = field(default_factory=list)
    numero_in_testa: bool = False  # numero di pagina in intestazione / nel piè di pagina
    numero_in_fondo: bool = False
    margini: tuple[float, float, float, float] | None = None  # pt: pagine ricostruite
    formato: tuple[float, float] | None = None  # pt: larghezza e altezza del foglio
    interruzioni: set[int] = field(default_factory=set)  # pagine (da 0) che cominciano su un foglio nuovo


# --- estrazione (in un processo separato) ----------------------------------------------------


def _immagini_con_testo(testo: str) -> str:
    """Le immagini con il testo riconosciuto dal layout: molto testo -> testo, poco -> immagine
    (loghi, timbri); un numero di pagina stampato come immagine torna testo, per toglierlo."""

    def sostituisci(m: re.Match) -> str:
        dentro = re.sub(r"\s*<br>\s*", "\n", m.group("testo")).strip()
        if len(dentro) >= TESTO_IN_IMMAGINE or not m.group("img") or _e_numero_pagina(dentro):
            return "\n\n" + dentro + "\n\n"
        return m.group("img")

    return _TESTO_IMMAGINE.sub(sostituisci, testo)


def _dimensioni(data_uri: str) -> tuple[int, int] | None:
    """Larghezza e altezza in px a 96 dpi di un'immagine PNG estratta (data URI o solo base64)."""
    dati = data_uri.split(",", 1)[-1][:64]
    try:
        dimensioni = _dimensioni_png(base64.b64decode(dati + "=" * (-len(dati) % 4)))
    except ValueError:
        return None
    return tuple(round(d * 96 / DPI_IMMAGINI) for d in dimensioni) if dimensioni else None


def _senza_decorazioni(testo: str) -> str:
    """Toglie le immagini minuscole (punti elenco, filetti disegnati come immagini)."""

    def filtra(m: re.Match) -> str:
        dimensioni = _dimensioni(m.group(1))
        return "" if dimensioni and min(dimensioni) < IMMAGINE_MINIMA else m.group(0)

    return _IMMAGINE.sub(filtra, testo)


def _markdown_pagina(documento, numero: int) -> str:
    import pymupdf4llm

    opzioni = {
        "pages": [numero], "header": True, "footer": True, "show_progress": False, "use_ocr": False,
        "embed_images": True, "image_format": "png", "dpi": DPI_IMMAGINI,
    }  # fmt: skip
    messaggi = io.StringIO()
    with contextlib.redirect_stdout(messaggi):
        testo = pymupdf4llm.to_markdown(documento, **opzioni)
    if messaggi.getvalue().strip():
        log.debug("PyMuPDF4LLM: %s", messaggi.getvalue().strip()[:500])
    return _senza_decorazioni(_immagini_con_testo(testo))


def _illeggibile(pagina) -> bool:
    """Testo con caratteri senza corrispondenza Unicode: sulla carta si legge, estratto no."""
    testo = "".join(pagina.get_text().split())
    persi = sum(1 for c in testo if c == "\ufffd" or ord(c) < 32 or 127 <= ord(c) < 160)
    return persi > ILLEGGIBILI_MASSIMI * len(testo)


def _ricostruisci(pagina, numero: int):
    """L'impaginazione della pagina (impaginazione.py); un errore non ferma la conversione."""
    try:
        return impaginazione.ricostruisci(pagina, prima_pagina=numero == 0)
    except Exception:
        log.warning("Pagina %d: ricostruzione non riuscita", numero + 1, exc_info=True)
        return None


def estrai_pagine(contenuto: bytes) -> list[tuple[str, object]]:
    """Pagina per pagina ("html", impaginazione.Pagina) se l'impaginazione si ricostruisce,
    ("testo", markdown con immagini) altrimenti, oppure ("immagine", png da trascrivere).
    Lavoro di CPU: da eseguire in un processo separato (`processo.esegui`)."""
    import pymupdf
    import pymupdf4llm

    limita = getattr(pdf_pa, "_limita_thread_onnx", None)
    if limita:
        limita()
    if hasattr(pymupdf4llm, "use_layout"):
        pymupdf4llm.use_layout(True)
    pagine: list[tuple[str, object]] = []
    try:
        documento = pymupdf.open(stream=contenuto, filetype="pdf")
    except (RuntimeError, ValueError) as e:
        raise ConversioneNonRiuscita("PDF non leggibile") from e
    with documento:
        for numero in range(len(documento)):
            pagina = documento[numero]
            area, caratteri, vettori, serve_ocr = pdf_pa.ispeziona_pagina(pagina)
            if not serve_ocr and _illeggibile(pagina):
                log.debug("Pagina %d come immagine: il testo non si estrae", numero + 1)
                pagine.append(("html", impaginazione.come_immagine(pagina)))
            elif serve_ocr:
                log.debug("Pagina %d all'OCR (%d caratteri, %d vettori)", numero + 1, caratteri, vettori)
                zoom = pymupdf.Matrix(pdf_pa.ZOOM_OCR, pdf_pa.ZOOM_OCR)
                pagine.append(("immagine", pagina.get_pixmap(matrix=zoom, alpha=False, clip=area).tobytes("png")))
            elif ricostruita := _ricostruisci(pagina, numero):
                pagine.append(("html", ricostruita))
            else:
                log.debug("Pagina %d in Markdown: impaginazione non ricostruibile", numero + 1)
                pagine.append(("testo", _markdown_pagina(documento, numero)))
    return pagine


# --- intestazioni e piè di pagina ------------------------------------------------------------


def _chiave(riga: str) -> str:
    """Forma confrontabile tra pagine: impronta per le immagini, testo senza formattazione,
    numeri e maiuscole per il resto."""
    if m := _IMMAGINE.fullmatch(riga.strip()):
        return "img:" + hashlib.sha1(m.group(1).encode()).hexdigest()
    if immagini := re.findall(r'<img [^>]*src="([^"]+)"', riga):
        testo = re.sub(r"\d+", "#", " ".join(_TAG.sub(" ", riga).lower().split()))
        return "img:" + hashlib.sha1("".join(immagini).encode()).hexdigest() + testo
    riga = _TAG.sub("", riga)  # paragrafi delle pagine ricostruite
    riga = re.sub(r"[#*_`>|]", " ", riga)
    return " ".join(re.sub(r"\d+", "#", riga).lower().split())


def _e_numero_pagina(riga: str) -> bool:
    testo = re.sub(r"[#*_`>]", " ", html.unescape(_TAG.sub("", riga))).strip()
    return bool(testo) and bool(_NUMERO_PAGINA.match(testo))


def _altezza_in_pagina(riga: str) -> float | None:
    """Posizione (0 in alto, 1 in basso) di un paragrafo, o di un logo con il testo accanto,
    delle pagine ricostruite."""
    m = re.match(r'<(?:p|table) [^>]*?data-y="([\d.]+)"', riga)
    return float(m.group(1)) if m else None


def _bordi(righe: list[str]) -> tuple[list[int], list[int]]:
    """Indici delle righe non vuote in cima e in fondo (le tabelle non sono intestazioni)."""
    piene = [i for i, r in enumerate(righe) if r.strip()]
    # Una riga da compilare ("Data ____ Firma ____") può ripetersi in più pagine, ma è testo.
    def candidata(i: int, testa: bool) -> bool:
        y = _altezza_in_pagina(righe[i])
        if "___" in righe[i] or (y is None and righe[i].lstrip().startswith(("|", "<table"))):
            return False
        margine = 0.1 if _e_numero_pagina(righe[i]) else 0.0
        return y is None or (y <= FASCIA_TESTA if testa else y >= FASCIA_PIEDE - margine)

    cima = [i for i in piene[:RIGHE_BORDO] if candidata(i, True)]
    fondo = [i for i in piene[-RIGHE_BORDO:] if candidata(i, False) and i not in cima]
    return cima, fondo


def separa_intestazioni(pagine: list[str]) -> Documento:
    """Toglie dalle pagine le righe ai bordi ripetute in almeno metà delle pagine (almeno due)
    e i numeri di pagina; le prime trovate diventano intestazione e piè di pagina."""
    righe_pagine = [p.splitlines() for p in pagine]
    bordi = [_bordi(r) for r in righe_pagine]
    conteggio: dict[str, int] = {}
    for righe, (cima, fondo) in zip(righe_pagine, bordi):
        for chiave in {_chiave(righe[i]) for i in cima + fondo}:
            conteggio[chiave] = conteggio.get(chiave, 0) + 1
    soglia = max(2, (len(pagine) + 1) // 2)
    ripetute = {k for k, n in conteggio.items() if k and n >= soglia}

    doc = Documento(pagine=[])
    piede = [r for righe in righe_pagine for r in righe if r.startswith(f"<p {impaginazione.PIEDE}")]
    for righe, (cima, fondo) in zip(righe_pagine, bordi):
        togliere = set()
        for indici, parte in ((cima, "testa"), (fondo, "fondo")):
            trovate = []
            for i in indici:
                if _e_numero_pagina(righe[i]) and len(pagine) > 1:
                    togliere.add(i)
                    if parte == "testa":
                        doc.numero_in_testa = True
                    else:
                        doc.numero_in_fondo = True
                elif _chiave(righe[i]) in ripetute:
                    togliere.add(i)
                    trovate.append(righe[i])
            destinazione = doc.intestazione if parte == "testa" else doc.pie_di_pagina
            if trovate and not destinazione:
                destinazione.extend(trovate)
        doc.pagine.append("\n".join(r for i, r in enumerate(righe) if i not in togliere))
    if piede:  # piè di pagina della carta intestata, stampato solo sulla prima pagina
        doc.pagine = ["\n".join(r for r in p.splitlines() if r not in piede) for p in doc.pagine]
        doc.pie_di_pagina = doc.pie_di_pagina or piede
    for parte in (doc.intestazione, doc.pie_di_pagina):  # senza gli spazi che c'erano nella pagina
        parte[:] = [re.sub(r"margin-top:([\d.]+)pt", lambda m: f"margin-top:{min(6.0, float(m.group(1))):.1f}pt", r) for r in parte]
    if doc.numero_in_testa and doc.numero_in_fondo:
        doc.numero_in_testa = False  # un solo numero di pagina: nel piè
    return doc


# --- HTML per LibreOffice --------------------------------------------------------------------


def _dimensioni_png(dati: bytes) -> tuple[int, int] | None:
    if dati[:8] != b"\x89PNG\r\n\x1a\n" or len(dati) < 24:
        return None
    return struct.unpack(">II", dati[16:24])


def _misura_immagini(testo_html: str) -> str:
    """Larghezza e altezza delle immagini come nel PDF (estratte a DPI_IMMAGINI), entro la
    larghezza della pagina: senza, LibreOffice le ingrandirebbe."""

    def misura(m: re.Match) -> str:
        dimensioni = _dimensioni(m.group(2))
        if not dimensioni:
            return m.group(0)
        larghezza, altezza = dimensioni
        if larghezza > LARGHEZZA_MASSIMA:
            larghezza, altezza = LARGHEZZA_MASSIMA, round(altezza * LARGHEZZA_MASSIMA / larghezza)
        return f'<img width="{max(larghezza, 1)}" height="{max(altezza, 1)}" src="{m.group(1)}"'

    return _IMG_HTML.sub(misura, testo_html)


_FINE_FRASE = re.compile(r"[.:;!?»”)\]]\s*$")


def _unisci_paragrafi(testo: str, pagina: str) -> str:
    """Come `unisci_pagine`, per le pagine ricostruite in HTML: se l'ultimo paragrafo non è
    finito e il primo della pagina comincia con una minuscola, sono lo stesso paragrafo."""
    prima = pagina.split("\n", 1)[0]
    ultimo = html.unescape(_TAG.sub("", testo.rsplit("\n", 1)[-1])).strip()
    inizio = html.unescape(_TAG.sub("", prima)).strip()
    # Con una maiuscola ("il Dr. Paolo / Rossi") solo se la riga finiva al margine.
    piena = testo.rsplit("\n", 1)[-1].startswith(f"<p {impaginazione.PIENA}")
    continua = inizio[:1].islower() or (piena and inizio[:1].isalnum() and not re.search(r"text-(?:align:[cr]|indent)|margin-left", prima[:200]))
    if "<img" in prima or not ultimo or _FINE_FRASE.search(ultimo) or ultimo.endswith("_") or not continua \
            or re.match(r"(?:\w|\d+)[.)]", inizio):  # fmt: skip
        return testo + "\n\n" + pagina
    if piena and pagina.count("text-align:justify") > 1 and "\n" in testo:  # come gli altri paragrafi
        resto, ultima = testo.rsplit("\n", 1)
        testo = resto + "\n" + (ultima if "text-align" in ultima else ultima.replace('style="', 'style="text-align:justify; ', 1))
    return testo.removesuffix("</p>") + " " + re.sub(r"^<p [^>]*>", "", pagina)


def _su_foglio_nuovo(pagina: str) -> str:
    if pagina.startswith("<p ") and "<img" not in pagina.split("\n", 1)[0]:
        return re.sub(r'^(<p [^>]*?style=")', r"\1page-break-before:always; ", pagina)
    return '<p style="page-break-before:always; margin-top:0pt; margin-bottom:0pt; line-height:100%"><span style="font-size:2pt"><br></span></p>\n\n' + pagina


def unisci_pagine(pagine: list[str], interruzioni: set[int] = frozenset()) -> str:
    """Il testo delle pagine di seguito. Un paragrafo spezzato tra due pagine (la pagina finisce
    senza punteggiatura di chiusura e la successiva inizia con una minuscola) si ricompone."""
    testo = ""
    for n, pagina in enumerate(pagine):
        pagina = pagina.strip("\n")
        if not pagina.strip():
            continue
        if testo and n in interruzioni:
            testo = testo.rstrip() + "\n\n" + _su_foglio_nuovo(pagina)
            continue
        ultima = testo.rstrip().rsplit("\n", 1)[-1] if testo.strip() else ""
        prima = pagina.lstrip()
        if ultima.startswith("<p ") and prima.startswith("<p "):
            testo = _unisci_paragrafi(testo.rstrip(), prima)
            continue
        spezzato = (
            ultima and not _FINE_FRASE.search(ultima) and not ultima.lstrip().startswith(("|", "#", "!["))
            and re.sub(r"^[_*\s]+", "", prima)[:1].islower()
        )
        testo = testo.rstrip() + " " + prima if spezzato else (testo + "\n\n" + pagina if testo else pagina)
    return re.sub(r"\n{3,}", "\n\n", testo)


def in_html(doc: Documento, titolo: str = "") -> str:
    from markdown_it import MarkdownIt

    md = MarkdownIt("commonmark", {"html": True}).enable("table").enable("strikethrough")

    def blocco(righe: list[str], numero: bool) -> str:
        corpo = md.render("\n\n".join(righe)) if righe else ""
        if numero:
            corpo += f'<p align="center">{_CAMPO_PAGINA}</p>'
        return corpo

    parti = ['<!DOCTYPE html><html><head><meta charset="utf-8">', f"<title>{html.escape(titolo)}</title>"]
    if doc.margini:  # pagine ricostruite: il foglio e i margini del PDF
        sinistro, destro, sopra, sotto = doc.margini
        foglio = "size: {:.1f}pt {:.1f}pt; ".format(*doc.formato) if doc.formato else ""
        parti.append(f"<style>@page {{ {foglio}margin-left: {sinistro:.1f}pt; margin-right: {destro:.1f}pt; "
                     f"margin-top: {sopra:.1f}pt; margin-bottom: {sotto:.1f}pt }}</style>")
    parti.append("</head><body>")
    if doc.intestazione or doc.numero_in_testa:
        parti.append(f'<div title="header">{blocco(doc.intestazione, doc.numero_in_testa)}</div>')
    parti.append(md.render(_raggruppa_immagini(unisci_pagine(doc.pagine, doc.interruzioni))))
    if doc.pie_di_pagina or doc.numero_in_fondo:
        parti.append(f'<div title="footer">{blocco(doc.pie_di_pagina, doc.numero_in_fondo)}</div>')
    parti.append("</body></html>")
    testo = _ritocca("\n".join(parti))
    return _stili(testo) if doc.margini else testo


_CARATTERE = r"font-family:'[^']+'; font-size:[\d.]+pt"


def _stili(testo_html: str) -> str:
    """Stili per le pagine ricostruite: il carattere prevalente è quello di base del documento,
    che vale anche per il testo aggiunto dopo. LibreOffice perde il carattere dei simboli con cui
    comincia un paragrafo ("€ 10", "• voce", "☐"): se non è quello di base, il paragrafo ha uno
    stile suo."""
    testo_html = re.sub(r'(<p )class="(?:piena|piede)" (?:class="piena" )?', r"\1", testo_html)
    conta: Counter = Counter()
    for carattere, testo in re.findall(rf'<span style="({_CARATTERE})[^"]*">(.*?)</span>', testo_html):
        conta[carattere] += len(_TAG.sub("", testo))
    if not conta:
        return testo_html
    base = conta.most_common(1)[0][0]
    regole = [f"body, p, td {{ {base} }}"]
    nomi: dict[str, str] = {}

    def con_stile(m: re.Match) -> str:
        prima = html.unescape(_TAG.sub("", m.group("testo"))).strip()[:1]
        if not prima or prima.isalnum():
            return m.group(0)
        stile = m.group("carattere")
        if m.group("testo").count("<span") == 0:  # tutto il paragrafo ha lo stesso stile
            stile += m.group("altro").replace("; text-decoration:underline", "")
            stile += "; font-weight:bold" if m.group("testo").startswith("<b>") else ""
            stile += "; font-style:italic" if "<i>" in m.group("testo")[:6] else ""
        if stile == base:
            return m.group(0)
        nome = nomi.setdefault(stile, f"s{len(nomi) + 1}")
        return m.group(0).replace("<p ", f'<p class="{nome}" ', 1)

    testo_html = re.sub(rf'<p style="[^"]*"><span style="(?P<carattere>{_CARATTERE})(?P<altro>[^"]*)">(?P<testo>.*?)</p>', con_stile, testo_html)
    regole += [f"p.{nome} {{ {stile} }}" for stile, nome in nomi.items()]
    return testo_html.replace("</head>", "<style>" + " ".join(regole) + "</style></head>", 1)


def _raggruppa_immagini(testo: str) -> str:
    """Le immagini piccole una dopo l'altra (nel PDF di solito affiancate in riga, es. le foto
    di una relazione) vanno nello stesso paragrafo, quindi di seguito sulla riga."""
    righe, risultato, gruppo = testo.split("\n"), [], []

    def chiudi():
        if gruppo:  # paragrafo a sé: righe vuote prima e dopo
            risultato.extend(["", " ".join(gruppo), ""])
            gruppo.clear()

    for riga in righe:
        r = riga.strip()
        if _IMMAGINE.fullmatch(r) and _piccola(r):
            gruppo.append(r)
        elif not r and gruppo:
            continue
        else:
            chiudi()
            risultato.append(riga)
    chiudi()
    return "\n".join(risultato)


def _piccola(riga: str) -> bool:
    """Larga meno di mezza pagina: può stare in riga con altre."""
    dimensioni = _dimensioni(_IMMAGINE.fullmatch(riga).group(1))
    return bool(dimensioni) and dimensioni[0] < LARGHEZZA_MASSIMA / 2


_SOTTOLINEATO = re.compile(r"<u>(.*?)</u>", re.DOTALL)
_TITOLO = re.compile(r"<h([1-6])>")
_DIMENSIONI_TITOLI = {"1": 16, "2": 14, "3": 13}


def _ritocca(testo_html: str) -> str:
    """Ritocchi dell'HTML per LibreOffice: misure delle immagini (le righe di immagini entro la
    pagina), tabelle con la griglia, titoli in proporzione al testo, sottolineature lunghe
    tolte (PyMuPDF4LLM sottolinea a volte l'intera riga), testo evidenziato in grassetto."""
    testo_html = _misura_immagini(re.sub(r'(<(?:p|table) [^>]*?)data-y="[\d.]+" ', r"\1", testo_html))
    testo_html = re.sub(r"<p>((?:\s*<img [^>]+>\s*){2,})</p>", _riga_di_immagini, testo_html)
    testo_html = testo_html.replace("<table>", '<table border="1" cellspacing="0" cellpadding="4">')
    testo_html = _TITOLO.sub(lambda m: f'<h{m.group(1)} style="font-size: {_DIMENSIONI_TITOLI.get(m.group(1), 12)}pt">', testo_html)
    testo_html = _SOTTOLINEATO.sub(lambda m: m.group(0) if len(re.sub("<[^>]+>", "", m.group(1))) <= 40 else m.group(1), testo_html)
    return testo_html.replace("<mark>", "<b>").replace("</mark>", "</b>")


def _riga_di_immagini(m: re.Match) -> str:
    """Una riga di immagini più larga della pagina si riduce in proporzione."""
    immagini = re.findall(r'<img width="(\d+)" height="(\d+)" (src="[^"]+")', m.group(1))
    if not immagini:
        return m.group(0)
    spazi = SPAZIO_IMMAGINI * (len(immagini) - 1)  # tra un'immagine e l'altra, non si riducono
    fattore = min(1.0, (LARGHEZZA_MASSIMA - spazi) / sum(int(w) for w, _, _ in immagini))
    return "<p>" + " ".join(
        f'<img width="{max(1, round(int(w) * fattore))}" height="{max(1, round(int(h) * fattore))}" {src}>'
        for w, h, src in immagini) + "</p>"


# --- catena completa -------------------------------------------------------------------------


async def pdf_in_html(
    contenuto: bytes,
    *,
    trascrizioni: dict[int, str] | None = None,
    max_pagine: int | None = None,
    timeout: float = 900,
    titolo: str = "",
    in_processo: bool = True,
    statistiche: Statistiche | None = None,
) -> str:
    """HTML del PDF pronto per LibreOffice. `trascrizioni`: testo delle pagine scansionate
    (numerate da 1); se ne manca qualcuna solleva `PagineDaTrascrivere`. Solleva anche
    `ConversioneNonRiuscita` e sottoclassi."""
    statistiche = statistiche if statistiche is not None else Statistiche()
    totale = pdf_pa.conta_pagine(contenuto)
    statistiche.pagine = totale
    if max_pagine and totale > max_pagine:
        raise TroppePagine(f"Il PDF ha {totale} pagine, oltre il limite di {max_pagine}")
    try:
        if in_processo:
            pagine = await asyncio.to_thread(processo.esegui, estrai_pagine, (contenuto,), timeout)
        else:
            pagine = await asyncio.to_thread(estrai_pagine, contenuto)
    except TempoScaduto as e:
        raise TempoScaduto(f"PDF troppo complesso: lettura non conclusa in {timeout:.0f} secondi") from e

    trascrizioni = trascrizioni or {}
    mancanti = [n for n, (tipo, _) in enumerate(pagine, 1) if tipo == "immagine" and n not in trascrizioni]
    if mancanti:
        raise PagineDaTrascrivere(mancanti, len(pagine))
    testi, ricostruite = [], []
    for n, (tipo, dato) in enumerate(pagine, 1):
        if tipo == "immagine":
            statistiche.pagine_ocr += 1
            testi.append(trascrizioni[n])
        elif tipo == "html":
            testi.append(dato.html)
            ricostruite.append((n, dato))
        else:
            testi.append(dato)
    if len(re.sub(r"[\s#*|\-]", "", _IMMAGINE.sub("", "".join(testi)))) < pdf_pa.MIN_CARATTERI and "data:image" not in "".join(testi):
        raise ConversioneNonRiuscita("Il PDF non contiene testo né immagini leggibili")
    doc = separa_intestazioni(testi)
    if ricostruite:
        # Un documento ha un solo formato di foglio: quello della maggior parte delle pagine.
        conta = Counter(tuple(round(d) for d in p.formato) for _, p in ricostruite)
        simili = [p for _, p in ricostruite if tuple(round(d) for d in p.formato) == conta.most_common(1)[0][0]]
        doc.formato = simili[0].formato
        sinistro, _, sopra, sotto = simili[0].margini  # a destra deve starci il testo più largo
        destro = max(impaginazione.MARGINE_MINIMO, min(sum(p.margini[:2]) for p in simili) - sinistro)
        # Un po' d'agio in fondo: pochi punti di differenza non mandano l'ultima riga su un altro foglio.
        sotto = min(sotto, max(FONDO_MINIMO, sotto - AGIO))
        doc.margini = (sinistro, destro, sopra, sotto)
        doc.interruzioni = {n for n, p in ricostruite if p.corta}  # la pagina dopo una corta (n conta da 1)
    statistiche.intestazione = bool(doc.intestazione or doc.numero_in_testa)
    statistiche.pie_di_pagina = bool(doc.pie_di_pagina or doc.numero_in_fondo)
    risultato = in_html(doc, titolo)
    statistiche.immagini = risultato.count("<img ")
    return risultato
