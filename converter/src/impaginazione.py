"""Pagina di un PDF in HTML modificabile con l'impaginazione dell'originale, per lo strumento
"Da PDF a documento modificabile" (editabile.py).

La conversione in Markdown conserva il testo ma perde allineamenti, caratteri, rientri, righe
da compilare e caselle. Qui la pagina si ricostruisce dalle posizioni, senza regole legate a un
tipo di documento:
- le righe di un paragrafo che va a capo si ricompongono (una riga continua nella successiva
  se la prima parola di questa non ci sarebbe stata); rientri, anche sporgenti per gli elenchi,
  allineamento (sinistra, centro, destra, giustificato), interlinea e spazi dal PDF;
- tipo, dimensione, grassetto, corsivo, colore, sottolineatura, apici dei caratteri;
- righe da compilare: caratteri ("____") o linee disegnate, che diventano trattini bassi;
  caselle: caratteri (anche Wingdings), disegni o campi interattivi, che diventano ☐ e ☒;
- tabelle con la griglia, riquadri (tabelle di una cella) e testi incolonnati senza griglia
  (tabelle senza bordi);
- immagini e disegni (loghi vettoriali) come immagini.
Il documento resta a flusso: si scrive e si modifica come un testo normale.

`ricostruisci` restituisce None quando il risultato non sarebbe affidabile (testo su più
colonne, pagine fatte di disegni o di testo ruotato): la pagina segue la conversione in Markdown.
Ogni paragrafo, tabella o immagine è una riga di HTML seguita da una riga vuota: passa
invariata nel Markdown (markdown-it con l'HTML ammesso).
"""

from __future__ import annotations

import base64
import contextlib
import html
import io
import re
from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass, field, replace

DISEGNI_MASSIMI = 4000  # oltre, la pagina è una tavola o un grafico
DPI_IMMAGINI = 150
CHIARO = 0.93  # componenti RGB oltre le quali un colore non si vede sulla carta
LINEA_MINIMA = 12.0  # pt: lunghezza minima di una linea
SPESSORE_LINEA = 2.5  # pt: un rettangolo pieno più sottile è una linea
CASELLA = (5.0, 32.0)  # pt: lato di una casella disegnata
TESTO_CASELLA = 3  # caratteri al più dentro una casella ("SI")
DISEGNO_AL_TRATTO = 25.0  # pt: lato minimo di un disegno senza riempimento
DISTANZA_DISEGNO = 8.0  # pt: forme più vicine sono parti dello stesso disegno
DISEGNO_MINIMO = 12.0  # pt: lato minimo di un'immagine o di un disegno da conservare
RIGHE_ACCANTO = 8  # righe di testo al più, accanto a un'immagine, da tenere affiancate
TESTO_SOPRA = 0.35  # parte di un'immagine coperta dal testo, oltre la quale ne è solo lo sfondo
TESTO_DISEGNO = 60  # caratteri oltre i quali un disegno col testo dentro non è un logo
SPAZIO = 0.278  # larghezze in em: spazio e trattino basso (Arial), poi gli altri caratteri
TRATTINO_BASSO = 0.556
LARGHEZZE = {"Times New Roman": (0.25, 0.5), "Calibri": (0.226, 0.498), "Verdana": (0.352, 0.636),
             "Courier New": (0.6, 0.6), "Garamond": (0.25, 0.5), "Cambria": (0.22, 0.5), "Tahoma": (0.313, 0.546)}  # fmt: skip
STACCO = 1.2  # em: distanza oltre la quale due testi di una riga sono staccati
COLONNA = 25  # caratteri medi per parte: testo su due colonne, non campi affiancati
INTERLINEA = {"Calibri": 1.22, "Verdana": 1.22, "Tahoma": 1.21, "Segoe UI": 1.33, "Open Sans": 1.36,
              "Arial Black": 1.41, "Comic Sans MS": 1.39, "Impact": 1.22, "Candara": 1.22, "Constantia": 1.22,
              "Corbel": 1.22}  # fmt: skip
INTERLINEA_NORMALE = 1.15  # altezza di una riga in em, secondo il carattere
MARGINE_MINIMO = 28.0  # pt
RIDUZIONE_MASSIMA = 0.85  # un titolo oltre i margini si riduce fin qui
RUOTATO_MASSIMO = 0.25  # testo ruotato rispetto a quello dritto: oltre, la pagina non si ricostruisce
PAGINA_CORTA = 0.78  # testo che finisce prima, in altezza: dopo c'era un salto di pagina
RIENTRO_MASSIMO = 60.0  # pt: rientro della prima riga di un paragrafo
SPAZIO_NUOVA_PAGINA = 0.5  # em prima del primo paragrafo di una pagina dopo la prima
FISSO = "\u00a0"
PIENA = 'class="piena"'  # paragrafi con l'ultima riga piena: possono continuare nella pagina dopo
PIEDE = 'class="piede"'  # paragrafi del piè di pagina della carta intestata (editabile.py)
CASELLA_VUOTA, CASELLA_PIENA = "☐", "☒"
_PUNTI = "•◦▪▫‣⁃·●○■□➢✓❖"
_MARCATORE = re.compile(rf"^(?:[{_PUNTI}☐☒\-–—*]|\(?\d{{1,3}}[.)]|\d{{1,2}}(?:\.\d{{1,2}})+\.?|\(?[a-zA-Z][.)])$")
_NUMERO = re.compile(r"[€\s\d.,%+\-]+")
_FINE_PERIODO = re.compile(r"[.;:!?»”)\]]$")
# Caratteri simbolo (Wingdings, Symbol) senza corrispondenza Unicode nel PDF
_SIMBOLI = {0xA8: CASELLA_VUOTA, 0x6F: CASELLA_VUOTA, 0x71: CASELLA_VUOTA, 0x72: CASELLA_VUOTA, 0xFE: CASELLA_PIENA,
            0xFD: CASELLA_PIENA, 0x78: CASELLA_PIENA, 0xFC: "✓", 0xB7: "•", 0xA7: "▪", 0x6E: "■", 0x6C: "●",
            0xD8: "➢", 0x76: "❖", 0xE0: "→", 0x2D: "-"}  # fmt: skip
_FAMIGLIE = {"ArialUnicode": "Arial", "Helvetica": "Arial", "HelveticaNeue": "Arial", "NimbusSans": "Arial",
             "Times": "Times New Roman", "NimbusRomNo9L": "Times New Roman", "Courier": "Courier New",
             "CourierNew": "Courier New", "LiberationSans": "Arial", "LiberationSerif": "Times New Roman",
             "LiberationMono": "Courier New", "Carlito": "Calibri", "Caladea": "Cambria"}  # fmt: skip
_NOTI = ("arial", "times", "courier", "calibri", "cambria", "candara", "consolas", "constantia", "corbel", "georgia", "verdana",
         "tahoma", "trebuchet", "segoe", "garamond", "bookantiqua", "bookman", "century", "comicsans", "franklin", "gillsans",
         "palatino", "impact", "lucida", "aptos", "yugothic", "opensans", "roboto", "titillium", "dejavu", "symbol")  # fmt: skip


@dataclass(frozen=True)
class Stile:
    famiglia: str = "Arial"
    dimensione: float = 11.0
    grassetto: bool = False
    corsivo: bool = False
    colore: int = 0
    apice: bool = False
    sottolineato: bool = False


@dataclass
class Elemento:
    x0: float
    x1: float
    testo: str
    stile: Stile | None = None  # None: riga da compilare o casella disegnata, prende quello vicino
    bordo: float = 0.0  # casella disegnata: lato destro
    spazio: bool = False  # nel PDF c'è uno spazio prima


@dataclass
class Riga:
    base: float
    alto: float
    elementi: list[Elemento] = field(default_factory=list)
    filetto: bool = False  # linea sotto tutta la riga, come il bordo di un titolo

    @property
    def x0(self) -> float:
        return self.elementi[0].x0

    @property
    def x1(self) -> float:
        return max(max(e.x1, e.bordo) for e in self.elementi)

    @property
    def dimensione(self) -> float:
        conta = Counter(e.stile.dimensione for e in self.elementi if e.stile and not e.stile.apice)
        return conta.most_common(1)[0][0] if conta else 11.0

    @property
    def altezza(self) -> float:
        conta = Counter(e.stile.famiglia for e in self.elementi if e.stile)
        famiglia = conta.most_common(1)[0][0] if conta else ""
        return INTERLINEA.get(famiglia, INTERLINEA_NORMALE) * self.dimensione

    @property
    def testo(self) -> str:
        return "".join(e.testo for e in self.elementi)

    def parole(self) -> list[list[Elemento]]:
        gruppi: list[list[Elemento]] = []
        for e in self.elementi:
            if gruppi and e.x0 - gruppi[-1][-1].x1 < (0.03 if e.spazio else 0.12) * self.dimensione:
                gruppi[-1].append(e)
            else:
                gruppi.append([e])
        return gruppi

    def marcatore(self) -> bool:
        """Comincia con un punto elenco, un numero, una lettera o una casella. Un numero senza
        punto lo è solo se il testo è staccato più del normale."""
        parole = self.parole()
        if len(parole) < 2:
            return False
        prima = "".join(e.testo for e in parole[0])
        if re.fullmatch(r"\d{1,2}", prima):
            spazi = [b[0].x0 - a[-1].x1 for a, b in zip(parole, parole[1:])]
            return spazi[0] > 0.7 * self.dimensione and all(spazi[0] > 1.25 * s for s in spazi[1:4])
        return bool(_MARCATORE.match(prima))

    def inizio_testo(self) -> float:
        """Dove comincia il testo, dopo il punto elenco, il numero o la casella."""
        return self.parole()[1][0].x0 if self.marcatore() else self.x0

    def a_campi(self) -> bool:
        """Parti incolonnate con tabulazioni ("CAP 55100   COMUNE Lucca"), non testo che scorre
        (nel giustificato gli spazi sono larghi ma simili)."""
        parole = self.parole()[1 if self.marcatore() else 0:]
        spazi = sorted(b[0].x0 - a[-1].x1 for a, b in zip(parole, parole[1:]))
        if not spazi or spazi[-1] < 2 * self.dimensione:
            return False
        return len(spazi) == 1 or spazi[-1] > 3 * spazi[(len(spazi) - 1) // 3] or len(self.segmenti()) == len(parole) < 6

    def segmenti(self) -> list[list[Elemento]]:
        """Parti staccate della riga (il testo dopo un marcatore non è una parte a sé)."""
        parti: list[list[Elemento]] = []
        for n, parola in enumerate(self.parole()):
            vicina = parti and parola[0].x0 - parti[-1][-1].x1 < STACCO * self.dimensione
            if vicina or (n == 1 and self.marcatore()):
                parti[-1].extend(parola)
            else:
                parti.append(list(parola))
        return parti


@dataclass
class Blocco:
    """Una parte della pagina già pronta (tabella, immagine), con la sua posizione."""

    alto: float
    basso: float
    html: str
    x0: float = 0.0  # immagini: estremi, per l'allineamento
    x1: float = 0.0


# --- lettura della pagina --------------------------------------------------------------------


def _famiglia(nome: str, flag: int = 0) -> str:
    """Il carattere con il nome di Word; uno poco diffuso diventa Arial, Times New Roman o Courier
    New, secondo il tipo (`flag` di MuPDF: 4 con grazie, 8 a spaziatura fissa).
    "ABCDEF+Arial-BoldMT" -> "Arial", "TimesNewRomanPS-ItalicMT" -> "Times New Roman"."""
    nome = re.sub(r"^[A-Z]{6}\+", "", nome or "")
    base, _, variante = nome.partition("-")
    base = re.sub(r"(PSMT|PS|MT|MS)$", "", base.split(",")[0])
    if base in _FAMIGLIE:
        return _FAMIGLIE[base]
    if not re.sub(r"[\W_]", "", base).lower().startswith(_NOTI):  # non c'è sul computer di chi apre il documento
        return "Courier New" if flag & 8 else "Times New Roman" if flag & 4 and not re.search(r"(?i)sans|grotes|gothic", nome) else "Arial"
    if variante.lower().startswith(("black", "narrow")):
        base += " " + re.match(r"(?i)black|narrow", variante).group(0).capitalize()
    base = re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", base).strip()
    return re.sub(r"[^\w .]", "", base) if re.search(r"[A-Za-z]{3}", base) else "Arial"


def _stile(span) -> Stile:
    nome, flag = (span.get("font") or "").lower(), span.get("flags", 0)
    return Stile(
        famiglia=_famiglia(span.get("font"), flag), dimensione=max(4.0, round(span.get("size", 11) * 2) / 2),
        grassetto=bool(flag & 16) or "bold" in nome, colore=span.get("color", 0) or 0,
        corsivo=bool(flag & 2) or "italic" in nome or "oblique" in nome, apice=bool(flag & 1),
    )  # fmt: skip


def _simbolo(carattere: str, font: str) -> str:
    codice = ord(carattere[0]) if carattere else 0
    if 0xF000 <= codice <= 0xF0FF:
        return _SIMBOLI.get(codice - 0xF000, "•")
    if "wingdings" in font.lower() and codice < 0x100:
        return _SIMBOLI.get(codice, carattere)
    return carattere


def _leggi_testo(pagina) -> tuple[list[tuple[float, float, Elemento]], list[tuple[float, float, Elemento]]]:
    """(linea di base, bordo superiore, elemento) dei caratteri visibili e, a parte, delle righe
    ruotate (timbri a lato del foglio, intestazioni verticali di una tabella), una per elemento.
    La linea di base è quella della riga di MuPDF, così apici e pedici restano con il testo."""
    import pymupdf

    caratteri, ruotati = [], []
    opzioni = pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_LIGATURES & ~pymupdf.TEXT_PRESERVE_IMAGES
    for blocco in pagina.get_text("rawdict", flags=opzioni)["blocks"]:
        for linea in blocco.get("lines", []):
            visibili, vuoto, dopo_spazio = [(s, [c for c in s["chars"] if c["c"].strip()]) for s in linea["spans"]], False, set()
            for c in (c for s in linea["spans"] for c in s["chars"]):
                if c["c"].strip() and vuoto:
                    dopo_spazio.add(id(c))
                vuoto = not c["c"].strip()
            visibili = [(s, cc) for s, cc in visibili if cc]
            if not visibili:
                continue
            if abs(linea["dir"][0] - 1) > 0.01:
                x0, y0, x1, y1 = linea["bbox"]
                testo = " ".join("".join(c["c"] for s in linea["spans"] for c in s["chars"]).split())
                ruotati.append(((y0 + y1) / 2 + 2, y0, Elemento(x0, x1, testo, _stile(visibili[0][0]))))
                continue
            principale = max(visibili, key=lambda v: (not v[0].get("flags", 0) & 1, len(v[1])))
            base = principale[1][0]["origin"][1]
            for span, cc in visibili:
                stile, precedente = _stile(span), None
                for c in cc:
                    # Una legatura sciolta ("fi") ha la seconda lettera larga zero: resta
                    # nell'ordine del testo, non in quello delle posizioni.
                    x0 = c["bbox"][0] if precedente is None else max(c["bbox"][0], precedente + 0.01)
                    precedente = x0
                    testo = _simbolo(c["c"], span.get("font") or "")
                    caratteri.append((base, c["bbox"][1], Elemento(x0, max(x0, c["bbox"][2]), testo, stile, spazio=id(c) in dopo_spazio)))
    return caratteri, ruotati


def _separa_firme(pagina, caratteri) -> tuple[list, list]:
    """Il testo dell'aspetto di una firma digitale sta sopra il documento e ne spezzerebbe le
    righe: a parte, una riga per elemento come il testo ruotato."""
    import pymupdf

    zone = [w.rect for w in pagina.widgets() or [] if w.field_type == pymupdf.PDF_WIDGET_TYPE_SIGNATURE]
    if not zone:
        return caratteri, []
    dentro = [c for c in caratteri if c[2].stile.dimensione < 8 and any(_dentro(c[2], c[0], z) for z in zone)]
    prese = {id(c) for c in dentro}
    firme = [(r.base, r.alto, Elemento(r.x0, r.x1, " ".join("".join(e.testo for e in p) for p in r.parole()), r.elementi[0].stile))
             for r in _in_righe(dentro)]  # fmt: skip
    return [c for c in caratteri if id(c) not in prese], firme


def _visibile(colore) -> bool:
    return colore is not None and min(colore) < CHIARO


@dataclass
class Forme:
    orizzontali: list[tuple[float, float, float]] = field(default_factory=list)  # x0, x1, y
    verticali: list[tuple[float, float, float]] = field(default_factory=list)  # x, y0, y1
    riquadri: list = field(default_factory=list)  # Rect con il bordo
    caselle: list = field(default_factory=list)  # Rect
    figure: list = field(default_factory=list)  # Rect dei disegni con curve o diagonali
    angoli: list = field(default_factory=list)  # Rect degli angoli dei riquadri arrotondati
    altre: list = field(default_factory=list)  # Rect delle forme piene piccole (parti di un disegno)


def _diagonale(a, b) -> bool:
    largo, alto = abs(a.x - b.x), abs(a.y - b.y)
    return min(largo, alto) > 0.3 and min(largo, alto) > 0.15 * max(largo, alto)


def _leggi_forme(disegni) -> Forme:
    """Le forme che si vedono. Riempimenti bianchi (sfondi del testo) e tracciati senza colore,
    che molti programmi mettono nei PDF, non sono linee né caselle."""
    forme = Forme()
    for d in disegni:
        tratto, pieno = _visibile(d.get("color")), _visibile(d.get("fill"))
        r = d["rect"]
        if not tratto and not pieno:
            continue
        if any(i[0] == "c" for i in d["items"]):
            if pieno or min(r.width, r.height) >= DISEGNO_AL_TRATTO:  # non gli angoli di un riquadro arrotondato
                forme.figure.append(r)
            else:
                forme.angoli.append(r)
            continue
        rettangolo = all(i[0] in ("re", "qu") for i in d["items"])  # grande: lo sfondo di una cella
        if pieno and max(r.width, r.height) <= (30 if rettangolo else 100):
            forme.altre.append(r)
        linee = [i for i in d["items"] if i[0] == "l"]
        if any(_diagonale(i[1], i[2]) for i in linee):
            forme.figure.append(r)
            continue
        if len(linee) >= 3 and len(linee) == len(d["items"]) and min(r.width, r.height) > SPESSORE_LINEA:
            rettangoli, linee = [r], []  # poligono chiuso
        else:
            rettangoli = [i[1].rect if i[0] == "qu" else i[1] for i in d["items"] if i[0] in ("re", "qu")]
        for i in linee:
            a, b = i[1], i[2]
            if abs(a.y - b.y) <= 2 and abs(a.x - b.x) >= LINEA_MINIMA:
                forme.orizzontali.append((min(a.x, b.x), max(a.x, b.x), (a.y + b.y) / 2))
            elif abs(a.x - b.x) <= 2 and abs(a.y - b.y) >= 4:
                forme.verticali.append((a.x, min(a.y, b.y), max(a.y, b.y)))
        for q in rettangoli:
            if q.height <= SPESSORE_LINEA and q.width >= LINEA_MINIMA:
                forme.orizzontali.append((q.x0, q.x1, (q.y0 + q.y1) / 2))
            elif q.width <= SPESSORE_LINEA and q.height >= 4:
                forme.verticali.append(((q.x0 + q.x1) / 2, q.y0, q.y1))
            elif tratto and all(CASELLA[0] <= lato <= CASELLA[1] for lato in (q.width, q.height)) \
                    and 0.6 <= q.width / q.height <= 1.7:
                forme.caselle.append(q)
            elif tratto and q.height > CASELLA[0]:
                forme.riquadri.append(q)
    return forme


def _sottolinea(caratteri, orizzontali) -> list[tuple[float, float, float]]:
    """Segna come sottolineato il testo con una linea sotto, larga come il testo; restituisce le
    altre linee (bordi, righe da compilare)."""
    altre = []
    per_base = sorted(((base, e) for base, _, e in caratteri if e.stile), key=lambda c: c[0])
    basi = [b for b, _ in per_base]
    for x0, x1, y in orizzontali:
        vicini = [e for base, e in per_base[bisect_left(basi, y - 5):bisect_left(basi, y + 0.5)]
                  if x0 - 1 <= (e.x0 + e.x1) / 2 <= x1 + 1 and y - base <= 0.3 * e.stile.dimensione]  # fmt: skip
        if vicini and min(e.x0 for e in vicini) - x0 <= 3 and x1 - max(e.x1 for e in vicini) <= 3 \
                and sum(e.x1 - e.x0 for e in vicini) > 0.6 * (x1 - x0):
            for e in vicini:
                e.stile = replace(e.stile, sottolineato=True)
        else:
            altre.append((x0, x1, y))
    return altre


def _unisci_tratti(orizzontali) -> list[tuple[float, float, float]]:
    """I tratti consecutivi sulla stessa riga sono una linea sola."""
    unite: list[list[float]] = []
    for x0, x1, y in sorted(orizzontali, key=lambda o: (round(o[2]), o[0])):
        if unite and abs(unite[-1][2] - y) <= 1 and x0 <= unite[-1][1] + 1:
            unite[-1][1] = max(unite[-1][1], x1)
        else:
            unite.append([x0, x1, y])
    return [tuple(u) for u in unite]


def _riquadri_da_linee(forme: Forme) -> list:
    """Riquadri disegnati con quattro linee invece che con un rettangolo."""
    import pymupdf

    trovati = []
    orizzontali = _unisci_tratti(forme.orizzontali)
    for n, (x0, x1, y0) in enumerate(orizzontali):
        for a0, a1, y1 in orizzontali[n + 1:]:
            if abs(a0 - x0) > 3 or abs(a1 - x1) > 3 or y1 - y0 < 10:
                continue
            lati = [sum(min(b, y1) - max(a, y0) for x, a, b in forme.verticali if abs(x - lato) <= 3 and a < y1 and b > y0)
                    for lato in (x0, x1)]  # fmt: skip
            if min(lati) >= 0.9 * (y1 - y0):
                trovati.append(pymupdf.Rect(x0, y0, x1, y1))
                break
    return trovati


def _raggruppa(forme: Forme, caratteri) -> list:
    """I disegni (es. le lettere di un logo vettoriale) riuniti con le forme vicine senza testo."""
    import pymupdf

    gruppi: list = []

    def aggiungi(r) -> None:
        unito = True
        while unito:
            unito = False
            for g in gruppi:
                if (g + (-DISTANZA_DISEGNO, -DISTANZA_DISEGNO, DISTANZA_DISEGNO, DISTANZA_DISEGNO)).intersects(r):
                    gruppi.remove(g)
                    r, unito = r | g, True
                    break
        gruppi.append(r)

    for r in forme.figure:
        aggiungi(pymupdf.Rect(r) + (-2, -2, 2, 2))
    if gruppi:
        for _ in range(3):  # una forma ne avvicina un'altra
            for r in forme.altre:
                largo = pymupdf.Rect(r) + (-DISTANZA_DISEGNO, -DISTANZA_DISEGNO, DISTANZA_DISEGNO, DISTANZA_DISEGNO)
                if not any(r in g for g in gruppi) and any(g.intersects(largo) for g in gruppi) \
                        and not any(_dentro(e, base, r) for base, _, e in caratteri):
                    aggiungi(pymupdf.Rect(r))
    return gruppi


# --- tabelle, riquadri, immagini -------------------------------------------------------------


def _tabelle(pagina, disegni) -> list:
    visibili = [d for d in disegni if _visibile(d.get("color")) or _visibile(d.get("fill"))]
    if not visibili:
        return []
    with contextlib.redirect_stdout(io.StringIO()):
        trovate = pagina.find_tables(strategy="lines_strict", paths=visibili, use_layout=False).tables
    return [t for t in trovate if t.row_count * t.col_count > 1]


def _dentro(e: Elemento, base: float, r) -> bool:
    return r[0] - 1 <= (e.x0 + e.x1) / 2 <= r[2] + 1 and r[1] <= base - 1 <= r[3] + 1


def _tabella_html(tabella, caratteri, usati: set[int], predefinito: Stile, dritti: int, figure: list[Blocco], sfondi) -> Blocco | None:
    """La tabella con il suo testo e le immagini (`figure`) che stanno in una cella; `dritti`: i caratteri da quell'indice sono timbri o testo
    ruotato. None se non ha testo suo (un disegno, lo sfondo, il riquadro di un timbro)."""
    celle = [c for r in tabella.rows for c in r.cells if c]

    def bordi(valori) -> list[float]:
        unici: list[float] = []
        for v in sorted(valori):
            if not unici or v - unici[-1] > 2:
                unici.append(v)
        return unici

    xx = bordi([c[0] for c in celle] + [c[2] for c in celle])
    yy = bordi([c[1] for c in celle] + [c[3] for c in celle])
    vicino = lambda v, vv: min(range(len(vv)), key=lambda i: abs(vv[i] - v))  # noqa: E731
    righe: dict[int, list] = {}
    for c in celle:
        righe.setdefault(vicino(c[1], yy), []).append(c)
    parti, presi, poste = [], set(), []
    for n in range(len(yy) - 1):
        parti.append("<tr>")
        for c in sorted(righe.get(n, [])):
            dentro = [i for i, (base, _, e) in enumerate(caratteri)
                      if i not in usati and i not in presi and _dentro(e, base, c)]  # fmt: skip
            presi.update(dentro)
            colonne = max(1, vicino(c[2], xx) - vicino(c[0], xx))
            altezza = max(1, vicino(c[3], yy) - vicino(c[1], yy))
            attributi = f' width="{round((c[2] - c[0]) * 96 / 72)}"'
            attributi += (f' colspan="{colonne}"' if colonne > 1 else "") + (f' rowspan="{altezza}"' if altezza > 1 else "")
            if sfondo := _sfondo(c, sfondi):
                attributi += ' bgcolor="#{:02x}{:02x}{:02x}"'.format(*(round(255 * v) for v in sfondo))
                for e in (caratteri[i][2] for i in dentro):
                    if sum(sfondo) < 1.5 and e.stile.colore == 0xFFFFFF:
                        e.stile = replace(e.stile, colore=0xFEFEFE)  # il testo bianco qui si vede
            contenuto = _cella([caratteri[i] for i in dentro], c[0], c[2], predefinito)
            sue = [f for f in figure if c[0] <= (f.x0 + f.x1) / 2 <= c[2] and c[1] <= (f.alto + f.basso) / 2 <= c[3]
                   and not any(f is p for p in poste)]  # fmt: skip
            if sue:
                poste += sue
                contenuto = _in_cella(sue, c, contenuto if dentro else "", caratteri[dentro[0]][0] if dentro else 0)
            parti.append(f'<td{attributi} valign="top">{contenuto}</td>')
        parti.append("</tr>")
    ruotato = sum(len(caratteri[i][2].testo) for i in presi if i >= dritti)
    if not (presi or poste) or ruotato > 2 * sum(1 for i in presi if i < dritti) and not poste:
        return None
    figure[:] = [f for f in figure if not any(f is p for p in poste)]
    usati.update(presi)
    larghezza = round((xx[-1] - xx[0]) * 96 / 72)
    testo = f'<table width="{larghezza}" border="1" cellspacing="0" cellpadding="3" style="border-collapse:collapse">'
    return Blocco(yy[0], yy[-1], testo + "".join(parti) + "</table>")


def _sfondo(cella, sfondi) -> tuple | None:
    """Il colore dell'ultima forma piena che copre la cella."""
    x0, y0, x1, y1 = cella
    area = max(1.0, (x1 - x0) * (y1 - y0))
    for r, colore in reversed(sfondi):
        largo, alto = min(r.x1, x1) - max(r.x0, x0), min(r.y1, y1) - max(r.y0, y0)
        if largo > 0 and alto > 0 and largo * alto > 0.8 * area:
            return colore if len(colore) == 3 else None
    return None


def _in_cella(figure: list[Blocco], cella, testo: str, base: float) -> str:
    """Le immagini di una cella, entro la sua larghezza, sopra o sotto il testo."""
    massima = (cella[2] - cella[0] - 6) * 96 / 72

    def misura(m: re.Match) -> str:
        larga, alta = int(m.group(1)), int(m.group(2))
        scala = min(1.0, massima / larga)
        return f'<img width="{max(1, round(larga * scala))}" height="{max(1, round(alta * scala))}"'

    immagini = " ".join(re.sub(r'<img width="(\d+)" height="(\d+)"', misura, f.html) for f in figure)
    centrata = abs((figure[0].x0 + figure[-1].x1) / 2 - (cella[0] + cella[2]) / 2) <= 6
    paragrafo = f'<p style="{"text-align:center; " if centrata else ""}margin-top:0pt; margin-bottom:0pt">{immagini}</p>'
    return testo + paragrafo if testo and base < figure[0].basso - 5 and base < figure[0].alto + 8 else paragrafo + testo


def _cella(caratteri, x0: float, x1: float, predefinito: Stile) -> str:
    return _righe_in_cella(_in_righe(caratteri), x0, x1, predefinito)


def _righe_in_cella(righe: list[Riga], x0: float, x1: float, predefinito: Stile) -> str:
    if not righe:
        return '<p style="margin-top:0pt; margin-bottom:0pt"><br></p>'
    sinistra = min(min(r.x0 for r in righe), x0 + 12)
    # Centrato se tutte le righe hanno il centro della cella e non cominciano nello stesso punto.
    inizi = [r.x0 for r in righe]
    centrato = all(abs((r.x0 + r.x1) / 2 - (x0 + x1) / 2) <= 4 for r in righe) and (
        max(inizi) - min(inizi) > 3 if len(righe) > 1 else inizi[0] - x0 > 8)
    if centrato:
        return "".join(_testo_html(righe, x0 + 3, x1 - 3, (x0 + x1) / 2, predefinito, verso="centro"))
    if all(_NUMERO.fullmatch(r.testo) for r in righe) and x1 - max(r.x1 for r in righe) < min(r.x0 for r in righe) - x0 - 2 \
            and x1 - max(r.x1 for r in righe) < 6:
        return "".join(f'<p style="text-align:right; margin-top:0pt; margin-bottom:0pt; line-height:100%">{_contenuto(r.elementi, predefinito)}</p>'
                       for r in righe)  # fmt: skip
    return "".join(_testo_html(righe, sinistra, max(max(r.x1 for r in righe), x1 - 6), (x0 + x1) / 2, predefinito))


def _immagine(pagina, r) -> str:
    """La zona della pagina come immagine, così com'è (trasparenze e disegni compresi)."""
    dati = pagina.get_pixmap(clip=r, dpi=DPI_IMMAGINI, alpha=False).tobytes("png")
    return (f'<img width="{max(1, round(r.width * 96 / 72))}" height="{max(1, round(r.height * 96 / 72))}" '
            f'src="data:image/png;base64,{base64.b64encode(dati).decode()}">')


# --- righe -----------------------------------------------------------------------------------


def _in_righe(caratteri) -> list[Riga]:
    righe: list[Riga] = []
    for base, alto, e in sorted(caratteri, key=lambda c: c[0]):
        riga = next((r for r in reversed(righe[-3:]) if abs(r.base - base) <= 0.25 * (e.stile or Stile()).dimensione), None)
        if riga is None:
            riga = Riga(base, alto)
            righe.append(riga)
        riga.alto = min(riga.alto, alto)
        riga.elementi.append(e)
    for r in righe:
        r.elementi.sort(key=lambda e: e.x0)
    return righe


def _aggiungi_campi(righe: list[Riga], linee, caselle, barrate) -> None:
    """Righe da compilare e caselle disegnate (`barrate`: con una croce disegnata), nella riga di
    testo accanto o in una nuova; le linee sotto un testo lo sottolineano."""

    def accanto(y: float, sopra: float, sotto: float) -> Riga | None:
        vicine = [r for r in righe if y - sopra <= r.base <= y + sotto]
        return min(vicine, key=lambda r: abs(r.base - y)) if vicine else None

    for x0, x1, y in linee:
        riga = accanto(y, 7, 3)
        sopra = [e for e in riga.elementi if e.stile and x0 - 1 <= (e.x0 + e.x1) / 2 <= x1 + 1] if riga else []
        if sum(e.x1 - e.x0 for e in sopra) > 0.5 * (x1 - x0):
            for e in sopra:
                e.stile = replace(e.stile, sottolineato=True)
            continue
        if sopra and sopra[0] is riga.elementi[0] and x0 <= sopra[0].x0 + 3 and sopra[-1].x1 - x0 > 20:
            riga.filetto = True
            continue
        if riga is None:
            riga = Riga(y - 1.5, y - 11)
            righe.append(riga)
        # Le ultime lettere dell'etichetta finiscono a volte sopra l'inizio della riga.
        inizio = max([x0] + [e.x1 for e in sopra if e.x1 < x0 + 0.5 * (x1 - x0)])
        riga.elementi.append(Elemento(inizio, x1, "_"))
        riga.elementi.sort(key=lambda e: e.x0)
    for q in caselle:
        riga = accanto((q.y0 + q.y1) / 2 + 3, q.height / 2 + 3, q.height / 2 + 3)
        if riga is None:
            riga = Riga(q.y1 - 2, q.y0)
            righe.append(riga)
        segni = [e for e in riga.elementi if q.x0 <= (e.x0 + e.x1) / 2 <= q.x1]
        barrata = q in barrate or "".join(e.testo for e in segni) in ("x", "X", "✓", "✗", CASELLA_PIENA)
        if barrata:
            riga.elementi = [e for e in riga.elementi if e not in segni]
        riga.elementi.append(Elemento(q.x0, q.x0 + 1, CASELLA_PIENA if barrata else CASELLA_VUOTA, bordo=q.x1))
        riga.elementi.sort(key=lambda e: e.x0)
    righe.sort(key=lambda r: r.base)


# --- paragrafi e HTML ------------------------------------------------------------------------


def _css(s: Stile, scala: float = 1.0) -> str:
    regole = [f"font-family:'{s.famiglia}'", f"font-size:{round(s.dimensione * scala * 2) / 2:g}pt"]
    if s.colore and s.colore != 0xFFFFFF:
        regole.append(f"color:#{s.colore:06x}")
    if s.sottolineato:
        regole.append("text-decoration:underline")
    return "; ".join(regole)


def _contenuto(elementi: list[Elemento], predefinito: Stile, scala: float = 1.0, rientro: float | None = None) -> str:
    """Il testo con i suoi stili; le distanze tra parti staccate diventano spazi fissi, quelle
    larghe del testo giustificato no. `rientro`: dove comincia la seconda riga di un paragrafo
    con il rientro sporgente ("OGGETTO:   testo")."""
    pezzi: list[tuple[str, Stile]] = []

    def aggiungi(testo: str, stile: Stile) -> None:
        if pezzi and pezzi[-1][1] == stile:
            pezzi[-1] = (pezzi[-1][0] + testo, stile)
        else:
            pezzi.append((testo, stile))

    primo = next((e.stile for e in elementi if e.stile), predefinito)
    riga = Riga(0, 0, elementi)
    parole = riga.parole()
    dopo_marcatore = parole[1][0] if riga.marcatore() else None
    if dopo_marcatore is None and rientro is not None:
        dopo_marcatore = next((p[0] for p in parole[1:] if abs(p[0].x0 - rientro) <= 1.5), None)
    spazi = sorted(b[0].x0 - a[-1].x1 for a, b in zip(parole, parole[1:]))
    giustificata = len(spazi) > 2 and spazi[len(spazi) // 3] > 0.6 * riga.dimensione and not riga.a_campi()
    precedente, stile = None, replace(primo, sottolineato=False)
    for e in elementi:
        dimensione = stile.dimensione
        spazio, trattino = LARGHEZZE.get(stile.famiglia, (SPAZIO, TRATTINO_BASSO))
        if precedente is not None:
            distanza, neutro = e.x0 - precedente.x1, stile
            if e.stile is None or not (stile.sottolineato and e.stile.sottolineato):
                neutro = replace(stile, sottolineato=False)
            if precedente.bordo and e.x0 <= precedente.bordo:
                aggiungi(" ", neutro)  # etichetta dentro la casella: "☐ SI"
            elif (distanza >= STACCO * dimensione and not giustificata) or (e is dopo_marcatore and distanza > 1.6 * spazio * dimensione):
                spazi = round(distanza / (spazio * dimensione))
                aggiungi(FISSO * (min(spazi, 2) if e.bordo else spazi), neutro)
            elif distanza >= (0.03 if e.spazio else 0.12) * dimensione:
                aggiungi(" ", neutro)
        if e.stile:
            stile = e.stile
            aggiungi(e.testo, stile)
        else:
            stile = replace(stile, sottolineato=False, apice=False)
            campo = e.testo == "_"
            aggiungi("_" * max(3, int((e.x1 - e.x0) / (trattino * stile.dimensione))) if campo else e.testo, stile)
        precedente = e
    parti = []
    for testo, s in pezzi:
        testo = html.escape(testo, quote=False)
        for attivo, tag in ((s.grassetto, "b"), (s.corsivo, "i"), (s.apice, "sup")):
            if attivo:
                testo = f"<{tag}>{testo}</{tag}>"
        parti.append(f'<span style="{_css(s, scala)}">{testo}</span>')
    return "".join(parti)


def _allineamento(n: int, righe: list[Riga], sinistra: float, destra: float, centro: float) -> str:
    """"centro", "destra" o "" (a sinistra, con l'eventuale rientro). Righe vicine che cominciano
    nello stesso punto sono un blocco rientrato, non testo centrato o a destra."""
    r = righe[n]
    if r.x0 < sinistra - 12 and abs((r.x0 + r.x1) / 2 - centro) <= 15:
        return "centro"  # oltre i margini, centrato sulla pagina
    if r.x0 <= sinistra + 12:
        return ""
    vicine = [righe[k] for k in (n - 1, n + 1) if 0 <= k < len(righe) and abs(righe[k].base - r.base) <= 3.5 * r.dimensione]
    if any(abs(v.x0 - r.x0) <= 1.5 and abs(v.x1 - r.x1) > 4 for v in vicine):
        return ""
    if len(r.segmenti()) > 2 or r.marcatore():
        return ""
    if any(v.marcatore() and abs(v.inizio_testo() - r.x0) <= 5 for v in vicine):
        return ""  # seguito di una voce di elenco
    if min(abs((r.x0 + r.x1) / 2 - c) for c in (centro, (sinistra + destra) / 2)) <= min(9, 2 + 0.25 * (r.x0 - sinistra)):
        return "centro"
    allineate = any(abs(v.x1 - r.x1) <= 1.5 and abs(v.x0 - r.x0) > 4 for v in vicine)
    allineate = allineate and r.x1 > sinistra + 0.6 * (destra - sinistra)
    if r.x0 > sinistra + 0.2 * (destra - sinistra) and (abs(destra - r.x1) <= 4 or allineate):
        return "destra"
    return ""


def _continua(righe: list[Riga], nuova: Riga, sinistra: float, destra: float, come: str, come_prima: str) -> bool:
    """La riga nuova continua il paragrafo: nella riga precedente la sua prima parola non ci
    sarebbe stata, stesso carattere, stessa interlinea, rientro compatibile, niente elenco."""
    ultima, corpo = righe[-1], nuova.dimensione
    passo = nuova.base - ultima.base
    if come != come_prima or abs(corpo - ultima.dimensione) > 0.6 or passo > 2.3 * corpo:
        return False
    if ultima.filetto:
        return False
    if len(righe) > 1 and abs(passo - (ultima.base - righe[-2].base)) > 3:
        return False
    if nuova.a_campi() or ultima.a_campi() or ultima.elementi[-1].bordo or any(e.stile is None for e in ultima.elementi[-1:]):
        return False
    if re.fullmatch(r"[_.…\s]+", nuova.testo) or re.search(r"(?:_{3}|[.…]{4,}\d*)$", ultima.testo):
        return False
    if nuova.marcatore() and (_FINE_PERIODO.search(ultima.testo) or nuova.testo[0] in _PUNTI + "☐☒" or
                              nuova.parole()[0][0].testo in "-–—*" or righe[0].marcatore()):  # fmt: skip
        return False
    parola = nuova.parole()[0]
    manca = parola[-1].x1 - parola[0].x0 + SPAZIO * corpo * 0.8
    if come == "centro":
        return ultima.x1 - ultima.x0 + manca > 0.93 * (destra - sinistra)
    # Un elenco può avere un margine destro suo: lo mostrano due righe che finiscono insieme.
    insieme = any(abs(r.x1 - ultima.x1) <= 1 for r in (nuova, *righe[-2:-1])) and ultima.x1 - ultima.x0 > 0.5 * (destra - sinistra)
    if come == "destra" or (ultima.x1 + manca < destra - 1 and not insieme):
        return False
    if len(righe) > 1:
        return abs(nuova.x0 - ultima.x0) <= 3
    rientri = (ultima.x0, ultima.inizio_testo(), sinistra)
    if any(abs(nuova.x0 - x) <= 10 for x in rientri):
        return True
    # Prima riga rientrata in un testo già rientrato, o sporgente ("OGGETTO:   testo").
    sporge = any(abs(p[0].x0 - nuova.x0) <= 1.5 for p in ultima.parole()[1:4])
    return not _FINE_PERIODO.search(ultima.testo) and (sporge or 0 < ultima.x0 - nuova.x0 <= RIENTRO_MASSIMO)


def _testo_html(righe: list[Riga], sinistra: float, destra: float, centro: float, predefinito: Stile,
                prima: float = 0.0, verso: str | None = None) -> list[str]:  # fmt: skip
    """Paragrafi HTML delle righe, dall'alto in basso; `prima`: spazio sopra il primo; `verso`:
    allineamento già noto."""
    come = [verso if verso is not None else _allineamento(n, righe, sinistra, destra, centro) for n in range(len(righe))]
    paragrafi: list[tuple[list[Riga], str, float]] = []
    for n, r in enumerate(righe):
        if paragrafi and _continua(paragrafi[-1][0], r, sinistra, destra, come[n], paragrafi[-1][1]):
            paragrafi[-1][0].append(r)
        else:
            sopra = r.base - righe[n - 1].base - r.altezza if n else prima
            paragrafi.append(([r], come[n], max(0.0, min(sopra, 200))))
    risultato, in_piu = [], 0.0  # spazio che l'interlinea del paragrafo precedente lascia sotto
    for gruppo, verso, sopra in paragrafi:
        r, regole, scala = gruppo[0], [], 1.0
        if verso:
            regole.append("text-align:" + ("center" if verso == "centro" else "right"))
            if len(gruppo) == 1 and r.x1 - r.x0 > destra - sinistra:
                scala = max(RIDUZIONE_MASSIMA, (destra - sinistra) / (r.x1 - r.x0))
        else:
            corpo = gruppo[1].x0 if len(gruppo) > 1 else (r.inizio_testo() if r.marcatore() else r.x0)
            if corpo - sinistra > 3:
                regole.append(f"margin-left:{corpo - sinistra:.1f}pt")
            if abs(r.x0 - corpo) > 3:
                regole.append(f"text-indent:{r.x0 - max(corpo, sinistra):.1f}pt")
            fini = [q.x1 for q in gruppo[:-1]]
            if fini and max(fini) - min(fini) <= 2 and (abs(max(fini) - destra) <= 4 or len(fini) > 1):
                regole.append("text-align:justify")
                if destra - max(fini) > 4:
                    regole.append(f"margin-right:{destra - max(fini):.1f}pt")
        interlinea = 100
        if len(gruppo) > 1:
            passo = (gruppo[-1].base - r.base) / (len(gruppo) - 1)
            interlinea = max(100, min(250, round(100 * passo / r.altezza)))
        sopra = max(0.0, sopra - in_piu)
        in_piu = (interlinea / 100 - 1) * r.altezza
        regole += [f"margin-top:{sopra:.1f}pt", "margin-bottom:0pt", f"line-height:{interlinea}%"]
        if gruppo[-1].filetto:
            regole.append("border-bottom:1pt solid #000000; padding-bottom:1pt")
        contenuto = ""
        for q in gruppo:
            if re.search(r"[a-zà-ù]-(?:</\w+>)*$", contenuto) and q.testo[:1].islower():
                contenuto = re.sub(r"-((?:</\w+>)*)$", r"\1", contenuto)  # parola spezzata a fine riga
            elif contenuto:
                contenuto += " "
            contenuto += _contenuto(q.elementi, predefinito, scala, gruppo[1].x0 if q is r and len(gruppo) > 1 and not verso else None)
        ultima = gruppo[-1]
        piena = not verso and ultima.x1 >= destra - 3 and not ultima.filetto and ultima.elementi[-1].stile
        risultato.append(f'<p {PIENA + " " if piena else ""}data-y="{(r.base + ultima.base) / 2:.0f}" style="{"; ".join(regole)}">{contenuto}</p>')
    return risultato


def _incolonnate(righe: list[Riga]) -> list[tuple[int, int, list[tuple[float, float]]]]:
    """Gruppi di almeno tre righe consecutive con parti staccate nelle stesse colonne: (prima,
    dopo l'ultima, estremi delle colonne)."""
    gruppi, n = [], 0
    while n < len(righe):
        colonne: list[list[float]] = []
        fine = n
        while fine < len(righe):
            parti = [(p[0].x0, max(max(e.x1, e.bordo) for e in p)) for p in righe[fine].segmenti()]
            if len(parti) < 2 or (fine > n and righe[fine].base - righe[fine - 1].base > 3 * righe[fine].dimensione):
                break
            nuove = [list(c) for c in colonne]
            for x0, x1 in parti:
                toccate = [c for c in nuove if x0 < c[1] + 3 and x1 > c[0] - 3]
                for c in toccate[1:]:
                    nuove.remove(c)
                if toccate:
                    toccate[0][0] = min([x0] + [c[0] for c in toccate])
                    toccate[0][1] = max([x1] + [c[1] for c in toccate])
                else:
                    nuove.append([x0, x1])
            if len(nuove) < 2 or any(len({i for i, c in enumerate(nuove) if c[0] <= p[0][0] and p[0][0] <= c[1]}) != 1
                                     for p in ([[(x0, x1)] for x0, x1 in parti])) or len(nuove) < max(2, len(colonne)):  # fmt: skip
                break
            distinte = {next(i for i, c in enumerate(nuove) if c[0] <= x0 <= c[1]) for x0, _ in parti}
            if len(distinte) != len(parti):
                break
            colonne, fine = nuove, fine + 1
        if fine - n >= 3:
            gruppi.append((n, fine, sorted((a, b) for a, b in colonne)))
            n = fine
        else:
            n += 1
    return gruppi


def _colonne_html(righe: list[Riga], colonne, destra: float, predefinito: Stile) -> str:
    inizi = [a for a, _ in colonne] + [max(destra, colonne[-1][1])]
    parti = []
    for n, r in enumerate(righe):
        sopra = max(0.0, r.base - righe[n - 1].base - r.altezza) if n else 0.0
        celle = {next(i for i, c in enumerate(colonne) if c[0] <= p[0].x0 <= c[1]): p for p in r.segmenti()}
        parti.append("<tr>")
        for i, (a, b) in enumerate(colonne):
            larghezza, testo, verso = round((inizi[i + 1] - a) * 96 / 72), "<br>", ""
            if i in celle:
                p = celle[i]
                testo = _contenuto(p, predefinito)
                numero = _NUMERO.fullmatch("".join(e.testo for e in p))
                verso = "text-align:right; " if numero and abs(p[-1].x1 - b) <= 2 and p[0].x0 > a + 3 else ""
            parti.append(f'<td width="{larghezza}" valign="top"><p style="{verso}margin-top:{sopra:.1f}pt; '
                         f'margin-bottom:0pt; line-height:100%">{testo}</p></td>')
        parti.append("</tr>")
    larghezza = round((inizi[-1] - inizi[0]) * 96 / 72)
    return f'<table width="{larghezza}" border="0" cellspacing="0" cellpadding="0">' + "".join(parti) + "</table>"


def _su_colonne(righe: list[Riga]) -> bool:
    """Testo che scorre su più colonne: molte righe con due parti lunghe e lo stesso stacco."""
    doppie = [p for p in (r.segmenti() for r in righe) if len(p) >= 2 and all(len(x) >= COLONNA for x in p[:2])]
    if len(doppie) < 6 or len(doppie) < 0.25 * len(righe):
        return False
    inizi = Counter(round(p[1][0].x0 / 4) for p in doppie)
    return sum(sorted(inizi.values())[-2:]) >= 0.6 * len(doppie)


# --- pagina ----------------------------------------------------------------------------------


def _quantile(valori: list[float], q: float) -> float:
    return sorted(valori)[min(len(valori) - 1, int(q * len(valori)))]


def _campi_interattivi(pagina) -> tuple[list[tuple[float, float, Elemento]], list, list]:
    """Testo, caselle e righe da compilare dei campi di un modulo PDF interattivo."""
    import pymupdf

    testo, linee, caselle = [], [], []
    for w in pagina.widgets() or []:
        r, valore = w.rect, str(w.field_value or "").strip()
        if w.field_type in (pymupdf.PDF_WIDGET_TYPE_CHECKBOX, pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON):
            segno = CASELLA_PIENA if valore not in ("", "Off", "False") else CASELLA_VUOTA
            testo.append((r.y1 - 2, r.y0, Elemento(r.x0, r.x1, segno, Stile(dimensione=max(6.0, min(14.0, round(r.height)))))))
        elif w.field_type in (pymupdf.PDF_WIDGET_TYPE_TEXT, pymupdf.PDF_WIDGET_TYPE_COMBOBOX, pymupdf.PDF_WIDGET_TYPE_LISTBOX):
            if not valore:
                linee.append((r.x0, r.x1, r.y1 - 1))
                continue
            corpo = w.text_fontsize or max(7.0, min(11.0, r.height * 0.7))
            for n, riga in enumerate(valore.splitlines()):
                x, base = r.x0 + 2, (r.y0 + corpo * (1.2 * n + 1)) if "\n" in valore else r.y1 - 0.3 * corpo
                for parola in riga.split():
                    larga = 0.5 * corpo * len(parola)
                    testo.append((base, base - corpo, Elemento(x, x + larga, parola, Stile(dimensione=round(corpo * 2) / 2))))
                    x += larga + SPAZIO * corpo
    return testo, linee, caselle


@dataclass
class Pagina:
    html: str
    margini: tuple[float, float, float, float]  # pt: sinistro, destro, superiore, inferiore
    formato: tuple[float, float]  # pt: larghezza e altezza
    corta: bool  # il testo finisce molto prima del fondo


def ricostruisci(pagina, prima_pagina: bool = True) -> Pagina | None:
    """La pagina ricostruita, o None se la ricostruzione non è affidabile."""
    import pymupdf

    disegni = pagina.get_drawings()
    if len(disegni) > DISEGNI_MASSIMI:
        return None
    area = pagina.rect
    caratteri, timbri = _leggi_testo(pagina)
    if not caratteri or sum(len(e.testo) for _, _, e in timbri) > RUOTATO_MASSIMO * len(caratteri):
        return None
    caratteri, firme = _separa_firme(pagina, caratteri)
    timbri += firme
    forme = _leggi_forme(disegni)
    campi_testo, campi_linee, _ = _campi_interattivi(pagina)
    caratteri += campi_testo
    forme.orizzontali = _sottolinea(caratteri, _unisci_tratti(forme.orizzontali))
    stili = Counter(e.stile for _, _, e in caratteri)
    predefinito = replace(stili.most_common(1)[0][0], grassetto=False, corsivo=False, colore=0, apice=False, sottolineato=False)
    caratteri += timbri
    dritti = len(caratteri) - len(timbri)
    usati: set[int] = set()
    blocchi: list[Blocco] = []

    # Immagini e disegni (loghi): la zona della pagina così com'è.
    figure = [pymupdf.Rect(i["bbox"]) & area for i in pagina.get_image_info()]
    gruppi = _raggruppa(forme, caratteri)
    figure += [g & area for g in gruppi if not any(g.intersects(q) for q in forme.caselle)]
    zone: list = []
    for r in sorted(figure, key=lambda r: -r.get_area()):
        if min(r.width, r.height) < DISEGNO_MINIMO or any((r & z).get_area() > 0.7 * r.get_area() for z in zone if r.intersects(z)):
            continue
        sopra = [i for i, (base, _, e) in enumerate(caratteri) if _dentro(e, base, r)]
        coperta = sum((e.x1 - e.x0) * e.stile.dimensione for e in (caratteri[i][2] for i in sopra))
        if coperta > TESTO_SOPRA * r.get_area():
            continue  # sfondo del testo (evidenziazione, testo stampato anche come immagine)
        if len(sopra) > TESTO_DISEGNO:
            if r.get_area() > 0.5 * area.get_area() and r in figure[: len(figure) - len(gruppi)]:
                continue  # sfondo o filigrana sotto il testo
            return None  # grafico o schema
        if r.get_area() > 0.6 * area.get_area():
            return None
        zone.append(r)
        blocchi.append(Blocco(r.y0, r.y1, _immagine(pagina, r), r.x0, r.x1))
        usati.update(sopra)  # il poco testo di un logo è già nell'immagine

    # Tabelle con la griglia e riquadri attorno al testo.
    figure_pagina, altri = blocchi, []
    sfondi = [(d["rect"], d["fill"]) for d in disegni if _visibile(d.get("fill")) and min(d["rect"].width, d["rect"].height) > 5]
    griglie = []
    for t in _tabelle(pagina, disegni):
        r = pymupdf.Rect(t.bbox)
        if any(r.intersects(z) and (r & z).get_area() > 0.5 * r.get_area() and z not in r + (-3, -3, 3, 3) for z in zone):
            continue
        blocco = _tabella_html(t, caratteri, usati, predefinito, dritti, figure_pagina, sfondi)
        if blocco:
            altri.append(blocco)
            griglie.append(r)
    blocchi = figure_pagina + altri
    for q in sorted(forme.riquadri + _riquadri_da_linee(forme), key=lambda q: q.get_area()):
        if any(q.intersects(g) for g in griglie) or q.width > 0.97 * area.width or q.height > 0.6 * area.height:
            continue
        dentro = [i for i, (base, _, e) in enumerate(caratteri) if i not in usati and _dentro(e, base, q)]
        if len(dentro) > TESTO_CASELLA and any(i < dritti for i in dentro):
            usati.update(dentro)
            griglie.append(pymupdf.Rect(q))
            contenuto = _cella([caratteri[i] for i in dentro], q.x0, q.x1, predefinito)
            sue = [b for b in blocchi if b.html.startswith("<img") and pymupdf.Point((b.x0 + b.x1) / 2, (b.alto + b.basso) / 2) in q]
            if sue:
                contenuto = _in_cella(sue, q, contenuto, caratteri[dentro[0]][0])
                blocchi = [b for b in blocchi if not any(b is f for f in sue)]
            rientro = " align=\"right\"" if q.x0 > area.width / 2 else ""
            if abs((q.x0 + q.x1) / 2 - area.width / 2) <= 15 and q.width < 0.7 * area.width:
                rientro = " align=\"center\""
            blocchi.append(Blocco(q.y0, q.y1, f'<table{rientro} width="{round(q.width * 96 / 72)}" border="1" cellspacing="0" '
                                  f'cellpadding="3"><tr><td height="{round(q.height * 96 / 72)}" valign="top">{contenuto}</td></tr></table>'))  # fmt: skip

    # Righe da compilare e caselle: le forme isolate, fuori da griglie e riquadri.
    def libera(x0: float, x1: float, y: float) -> bool:
        if any(g.x0 - 3 <= x1 and x0 <= g.x1 + 3 and g.y0 - 3 <= y <= g.y1 + 3 for g in griglie + zone):
            return False
        if any(a.y0 - 2 <= y <= a.y1 + 2 and (abs(a.x1 - x0) <= 3 or abs(a.x0 - x1) <= 3) for a in forme.angoli):
            return False
        return not any(x0 - 2 <= x <= x1 + 2 and y0 - 2 <= y <= y1 + 2 for x, y0, y1 in forme.verticali)

    linee = [o for o in forme.orizzontali if libera(*o)] + campi_linee
    caselle = []
    for q in forme.caselle:
        testo = sum(1 for base, _, e in caratteri if _dentro(e, base, q))
        if testo <= TESTO_CASELLA and libera(q.x0, q.x1, (q.y0 + q.y1) / 2) and not any(
            (pymupdf.Rect(q) & pymupdf.Rect(c)).get_area() > 0 for c in caselle
        ):
            caselle.append(q)

    righe = _in_righe([c for i, c in enumerate(caratteri[:dritti]) if i not in usati])
    timbri = [c[2] for i, c in enumerate(caratteri[dritti:], dritti) if i not in usati]
    if _su_colonne(righe):
        return None
    testo_basso = max((r.base for r in righe), default=area.height)
    # Una linea larga quanto il testo, lontana da un'etichetta, sopra o sotto tutto il testo è un
    # filetto (di solito dell'intestazione o del piè di pagina), non un campo.
    larghe = [o for o in linee if o[1] - o[0] > 0.7 * area.width]
    filetti = [o for o in larghe if o[2] < area.height * 0.15 or o[2] > area.height * 0.88]
    barrate = [q for q in caselle if any(q.intersects(f) for f in forme.figure)]
    _aggiungi_campi(righe, [o for o in linee if o not in filetti], caselle, barrate)
    righe = [r for r in righe if r.elementi]
    if not righe and not blocchi:
        return None

    sinistra, destra = _margini_testo(righe, area) if righe else (56.7, area.width - 56.7)
    if griglie and min(g.x0 for g in griglie) < sinistra - 12:
        sinistra = min(g.x0 for g in griglie)  # tabelle che cominciano prima del testo
    estremo = max([destra] + [r.x1 for r in righe if r.x0 >= sinistra - 12] + [g.x1 for g in griglie])
    estremo = min(estremo, area.width - MARGINE_MINIMO)
    alto = min([r.alto for r in righe] + [b.alto for b in blocchi])
    basso = max([testo_basso] + [r.base for r in righe] + [b.basso for b in blocchi])
    margini = (
        max(MARGINE_MINIMO, sinistra), max(MARGINE_MINIMO, area.width - estremo),
        min(120.0, max(MARGINE_MINIMO, alto)), min(90.0, max(MARGINE_MINIMO, area.height - basso - 6)),
    )  # fmt: skip
    righe, blocchi = _affianca(righe, blocchi, destra, predefinito)
    parti = _componi(righe, blocchi, sinistra, destra, area.width, predefinito, prima_pagina)
    if prima_pagina:
        parti = _segna_piede(righe, blocchi, area, parti)
    parti = [re.sub(r'data-y="(\d+)"', lambda m: f'data-y="{int(m.group(1)) / area.height:.2f}"', x) for x in parti]
    testo = " - ".join(html.escape(e.testo, quote=False) for e in timbri if len(e.testo) > 1)
    if testo:  # in fondo alla pagina, in piccolo
        stile = _css(replace(predefinito, dimensione=min(7.0, timbri[0].stile.dimensione)))
        parti.append(f'<p data-y="1" style="margin-top:6pt; margin-bottom:0pt"><span style="{stile}">{testo}</span></p>')
    return Pagina("\n\n".join(parti), margini, (area.width, area.height), _corta(righe, blocchi, area))


def _margini_testo(righe: list[Riga], area) -> tuple[float, float]:
    """Margine sinistro (il più esterno con abbastanza righe) e destro del testo."""
    inizi = sorted(r.x0 for r in righe)
    minimo = max(2, round(0.08 * len(righe)))
    sinistra = next((x for x in inizi if sum(1 for y in inizi if 0 <= y - x <= 3) >= minimo), inizi[0])
    larga = max(r.x1 - r.x0 for r in righe)
    lunghe = [r.x1 for r in righe if r.x1 - r.x0 >= 0.75 * larga and r.x0 >= sinistra - 12]
    destra = _quantile(lunghe, 0.8) if lunghe else max(r.x1 for r in righe)
    if len(lunghe) < 3 and larga < 0.6 * area.width:  # il margine destro non si vede: come il sinistro
        destra = max(destra, area.width - max(sinistra, MARGINE_MINIMO))
    return sinistra, destra


def _affianca(righe: list[Riga], blocchi: list[Blocco], destra: float, predefinito: Stile) -> tuple[list[Riga], list[Blocco]]:
    """Immagini affiancate nello stesso paragrafo; un'immagine con poche righe di testo solo da un
    lato (logo e nome dell'ente) diventa una tabella senza bordi."""
    immagini = sorted((b for b in blocchi if b.html.startswith("<img")), key=lambda b: b.x0)
    altri = [b for b in blocchi if not b.html.startswith("<img")]
    gruppi: list[Blocco] = []
    for b in immagini:
        for g in gruppi:
            comune = min(g.basso, b.basso) - max(g.alto, b.alto)
            tra = any(g.x1 - 3 <= r.x0 <= b.x0 and g.alto < r.base < g.basso for r in righe)
            if b.x0 >= g.x1 - 3 and comune > 0.5 * min(g.basso - g.alto, b.basso - b.alto) and not tra:
                g.html += " " + b.html
                g.alto, g.basso, g.x1 = min(g.alto, b.alto), max(g.basso, b.basso), b.x1
                break
        else:
            gruppi.append(replace(b))
    for g in gruppi:
        accanto = [r for r in righe if g.alto <= r.base - 0.3 * r.dimensione <= g.basso]
        a_destra = all(r.x0 >= g.x1 - 2 for r in accanto)
        if accanto:  # anche la riga che comincia poco sopra l'immagine
            accanto = [r for r in righe if g.alto - 0.7 * r.dimensione <= r.base - 0.3 * r.dimensione < g.alto
                       and (r.x0 >= g.x1 - 2 if a_destra else r.x1 <= g.x0 + 2)] + accanto  # fmt: skip
        if not 1 <= len(accanto) <= RIGHE_ACCANTO or not (a_destra or all(r.x1 <= g.x0 + 2 for r in accanto)):
            altri.append(g)
            continue
        righe = [r for r in righe if not any(r is a for a in accanto)]
        x0, x1 = min([g.x0] + [r.x0 for r in accanto]), max([g.x1, destra] + [r.x1 for r in accanto])
        meta = min(r.x0 for r in accanto) - 4 if a_destra else g.x0
        # Il testo comincia all'altezza che ha accanto all'immagine.
        testo = _vuoto(accanto[0].alto - g.alto) if accanto[0].alto - g.alto > 4 else ""
        testo += _righe_in_cella(accanto, meta if a_destra else x0, x1 if a_destra else meta, predefinito)
        figura = f'<p style="margin-top:0pt; margin-bottom:0pt">{g.html}</p>'
        celle = [(meta - x0, figura if a_destra else testo), (x1 - meta, testo if a_destra else figura)]
        contenuto = "".join(f'<td width="{round(w * 96 / 72)}" valign="top">{c}</td>' for w, c in celle)
        altri.append(Blocco(min(g.alto, accanto[0].alto), max(g.basso, accanto[-1].base),
                            f'<table data-y="{(g.alto + g.basso) / 2:.0f}" width="{round((x1 - x0) * 96 / 72)}" border="0" cellspacing="0" cellpadding="0"><tr>{contenuto}</tr></table>'))  # fmt: skip
    return righe, altri


def _componi(righe, blocchi, sinistra, destra, larghezza, predefinito, prima_pagina) -> list[str]:
    """Testo, testi incolonnati, tabelle e immagini nell'ordine della pagina."""
    incolonnate = _incolonnate(righe)
    tratti: list[tuple[float, float, object]] = [(b.alto, b.basso, b) for b in blocchi]
    n = 0
    for a, b, colonne in [*incolonnate, (len(righe), len(righe), None)]:
        tagli = sorted(x.alto for x in blocchi)
        gruppo: list[Riga] = []
        for r in righe[n:a]:  # il testo si interrompe dove c'è una tabella o un'immagine
            if gruppo and any(gruppo[-1].base <= t < r.base for t in tagli):
                tratti.append((gruppo[0].base, gruppo[-1].base, gruppo))
                gruppo = []
            gruppo.append(r)
        if gruppo:
            tratti.append((gruppo[0].base, gruppo[-1].base, gruppo))
        if colonne:
            tratti.append((righe[a].base, righe[b - 1].base, (righe[a:b], colonne)))
        n = b
    # Il testo si ordina secondo la prima linea di base, come i tagli qui sopra.
    tratti.sort(key=lambda t: (t[0], isinstance(t[2], Blocco)))
    tratti = [(t[2][0].alto if isinstance(t[2], list) else t[2][0][0].alto if isinstance(t[2], tuple) else t[0], *t[1:]) for t in tratti]
    parti: list[str] = []
    fine = None
    for alto, basso, cosa in tratti:
        sopra = 0.0 if fine is None else max(0.0, min(alto - fine, 200))
        if fine is None and not prima_pagina:
            sopra = SPAZIO_NUOVA_PAGINA * predefinito.dimensione
            if isinstance(cosa, list) and cosa[0].elementi[0].stile and cosa[0].elementi[0].stile.grassetto:
                sopra *= 2  # un titolo
        if isinstance(cosa, list):
            parti += _testo_html(cosa, sinistra, destra, larghezza / 2, predefinito, sopra)
        elif isinstance(cosa, tuple):
            if fine is not None and sopra > 2:
                parti.append(_vuoto(sopra))
            parti.append(_colonne_html(cosa[0], cosa[1], destra, predefinito))
        elif cosa.html.startswith("<img"):
            parti.append(f'<p data-y="{(alto + basso) / 2:.0f}" style="{_verso_immagine(cosa, cosa.x1 - cosa.x0, sinistra, destra, larghezza)}'
                         f'margin-top:{sopra:.1f}pt; margin-bottom:0pt">{cosa.html}</p>')  # fmt: skip
        else:
            if fine is not None and sopra > 2:
                parti.append(_vuoto(sopra))
            parti.append(cosa.html)
        fine = max(fine or 0.0, basso)
    return parti


def come_immagine(pagina) -> Pagina:
    """L'intera pagina come immagine, entro margini normali."""
    area = pagina.rect
    margine, massima = 56.7, area.height - 160
    scala = min(1.0, (area.width - 2 * margine) / area.width, massima / area.height)
    figura = re.sub(r'<img width="(\d+)" height="(\d+)"', lambda m: '<img width="{}" height="{}"'.format(
        *(round(int(v) * scala) for v in m.groups())), _immagine(pagina, area))  # fmt: skip
    testo = f'<p data-y="0.5" style="text-align:center; margin-top:0pt; margin-bottom:0pt">{figura}</p>'
    return Pagina(testo, (margine, margine, margine, margine), (area.width, area.height), True)


def _corpo(righe: list[Riga]) -> float:
    """Dimensione del testo prevalente."""
    conta: Counter = Counter()
    for r in righe:
        conta[r.dimensione] += len(r.testo)
    return conta.most_common(1)[0][0] if conta else 0.0


def _corta(righe: list[Riga], blocchi: list[Blocco], area) -> bool:
    """Il testo finisce molto prima del fondo; nella fascia del piè di pagina conta solo una
    riga lunga del carattere del testo."""
    fascia, corpo = 0.88 * area.height, _corpo(righe)
    if any(r.base >= fascia and r.dimensione >= 0.95 * corpo and r.x1 - r.x0 > 0.4 * area.width for r in righe):
        return False
    fondo = [r.base for r in righe if r.base < fascia and re.search(r"[^\W\d]", r.testo)] + [b.basso for b in blocchi if b.alto < fascia]
    return max(fondo, default=0) < PAGINA_CORTA * area.height


def _segna_piede(righe, blocchi, area, parti: list[str]) -> list[str]:
    """Nella prima pagina della carta intestata, immagini e testo piccolo centrato in fondo al
    foglio sono il piè di pagina: marcati, vanno nel piè di pagina del documento invece di
    interrompere il testo. Le note non sono centrate."""
    limite = area.height * 0.86
    corpo = _corpo([r for r in righe if r.base < limite])
    in_fondo = [r for r in righe if r.base >= limite]
    in_fondo = [r for r in in_fondo if re.search(r"[^\W\d]", r.testo)]  # non i numeri di pagina
    piccole = [r for r in in_fondo if r.dimensione < 0.85 * corpo and abs((r.x0 + r.x1) / 2 - area.width / 2) <= 25]
    figure = [b for b in blocchi if b.alto >= limite - 12 and b.html.startswith("<img")]
    inizio = min([q.base for q in piccole] + [b.alto + 12 for b in figure], default=0)
    if not piccole and not figure or any(r not in piccole and r.base > inizio for r in in_fondo):
        return parti
    n = len(parti)  # da qui in poi è piè di pagina
    while n and (m := re.match(r'<p [^>]*?data-y="(\d+)"', parti[n - 1])) and int(m.group(1)) >= limite - 1:
        dimensione = re.search(r"font-size:([\d.]+)pt", parti[n - 1])
        if "<img" not in parti[n - 1] and dimensione and float(dimensione.group(1)) >= 0.85 * corpo:
            break
        n -= 1
    return parti[:n] + [x.replace(PIENA + " ", "").replace("<p ", f"<p {PIEDE} ", 1) for x in parti[n:]]


def _vuoto(altezza: float) -> str:
    """Spazio prima di una tabella, che in HTML non ha un margine."""
    corpo = max(2, min(40, round(altezza / INTERLINEA_NORMALE)))
    return f'<p style="margin-top:0pt; margin-bottom:0pt; line-height:100%"><span style="font-size:{corpo}pt"><br></span></p>'


def _verso_immagine(blocco, larga: float, sinistra: float, destra: float, larghezza: float) -> str:
    x0 = blocco.x0
    if abs(x0 + larga / 2 - larghezza / 2) <= 15 and x0 > sinistra + 12:
        return "text-align:center; "
    if x0 > larghezza / 2 and abs(x0 + larga - destra) <= 25:
        return "text-align:right; "
    return f"margin-left:{x0 - sinistra:.1f}pt; " if x0 > sinistra + 3 else ""
