"""Composizione dei documenti HTML della trasparenza: schede generate dal form di uno schema
e verbali di validazione, con il nome e il logo dell'ente. I modelli sono in modelli/, con
segnaposto _nome_: nelle schede una riga con un segnaposto senza valore viene omessa (note,
sottotitolo, logo assente). Il verbale può avere il modello proprio dell'ente (importato da
Word o ODT e ritoccato nell'editor), con i segnaposto di SEGNAPOSTO_VERBALE."""

from __future__ import annotations

import base64
import re
import uuid
from pathlib import Path

from bs4 import BeautifulSoup

from .registro import Schema, genera_documento
from .sicurezza import sanifica_html

MODELLI = Path(__file__).resolve().parent / "modelli"
_SEGNAPOSTO = re.compile(r"_([a-z][a-z0-9_]*[a-z0-9])_")  # non le righe "_____" da compilare

# Tipi dei documenti salvati
SCHEDA = "SCHEDA"  # generata dal form di uno schema (con i dati per rigenerarla)
ANALISI = "ANALISI"  # report di un'analisi con l'LLM (con l'esito di validazione)
VERBALE = "VERBALE"  # verbale di validazione
TIPI = (SCHEDA, ANALISI, VERBALE)


def _modello(nome: str) -> str:
    return (MODELLI / f"{nome}.html").read_text(encoding="utf-8")


def compila(modello: str, valori: dict[str, str]) -> str:
    """Sostituisce i segnaposto riga per riga; omette le righe con un segnaposto vuoto."""
    righe = []
    for riga in modello.splitlines():
        riga = riga.strip()
        sostituiti = {n: str(valori.get(n, "")).strip() for n in _SEGNAPOSTO.findall(riga)}
        if not all(sostituiti.values()):
            continue
        for nome, valore in sostituiti.items():
            riga = riga.replace(f"_{nome}_", valore)
        righe.append(riga)
    return " ".join(righe)


def logo_incorporato(logo: bytes | None, mime: str | None) -> str:
    """Logo dell'ente come data URI (il documento resta autosufficiente anche esportato)."""
    if not logo or not mime:
        return ""
    return f"data:{mime};base64,{base64.b64encode(logo).decode()}"


def scheda(schema: Schema, dati: dict, nome_ente: str, logo: str = "") -> str:
    """Documento da pubblicare generato dai dati (già validati) del form di uno schema."""
    valori = {**genera_documento(schema, dati), "client_description": nome_ente, "logo": logo}
    return sanifica_html(compila(_modello("scheda"), valori))


# Segnaposto del modello del verbale (anche quello proprio dell'ente), con la spiegazione
# mostrata all'amministratore
SEGNAPOSTO_VERBALE = {
    "_logo_": "logo dell'ente: scritto nel testo o come indirizzo di un'immagine; senza logo si toglie",
    "_ente_": "nome dell'ente",
    "_data_": "data in cui si crea il verbale",
    "_documenti_": "punto in cui inserire i documenti scelti; se manca, vanno in fondo al verbale",
}
_SEPARATORE = " <br/><hr><br /> "
# il segnaposto come parola a sé: non dentro le righe "_____" da compilare a mano
_TESTO_VERBALE = re.compile(r"(?<!\w)_(ente|data)_(?!\w)")
_LOGO = re.compile(r"(?<!\w)_logo_(?!\w)")
_LARGHEZZA_LOGO = "400"  # come nel modello predefinito
_DOCUMENTI = re.compile(r"(?<!\w)_documenti_(?!\w)")
_CONTENITORI = {"td", "th", "li", "body"}  # si svuotano, non si sostituiscono


def modello_verbale() -> str:
    """Modello predefinito del verbale, per gli enti che non ne hanno uno proprio."""
    return _modello("verbale")


def verbale(documenti: list[str], logo: str = "", *, modello: str | None = None, ente: str = "", data: str = "") -> str:
    """Verbale di validazione (dal `modello` dell'ente o da quello predefinito) con i
    documenti indicati, nell'ordine dato, al posto di _documenti_ o in fondo.

    I segnaposto si sostituiscono nel documento, non riga per riga: il modello salvato
    dall'editor può stare tutto su una riga."""
    soup = BeautifulSoup(sanifica_html(modello or modello_verbale()), "html.parser")
    for img in soup.find_all("img", src=lambda s: (s or "").strip() == "_logo_"):
        if logo:
            img["src"] = logo
        else:
            img.decompose()
    # _logo_ scritto nel testo (il caso di un modello importato da Word): diventa l'immagine
    for nodo in soup.find_all(string=_LOGO):
        parti = []
        for i, pezzo in enumerate(_LOGO.split(nodo)):
            if i and logo:
                parti.append(soup.new_tag("img", src=logo, alt="Logo ente", width=_LARGHEZZA_LOGO))
            if pezzo:
                parti.append(pezzo)
        if parti:
            nodo.replace_with(*parti)
        else:
            nodo.extract()
    valori = {"ente": ente, "data": data}
    for nodo in soup.find_all(string=_TESTO_VERBALE):
        nodo.replace_with(_TESTO_VERBALE.sub(lambda m: valori[m.group(1)], nodo))
    contenuto = "".join(f"{_SEPARATORE}{d}" for d in documenti)
    nodo = soup.find(string=_DOCUMENTI)
    if nodo is None:
        return sanifica_html(str(soup) + contenuto)
    segno = f"documenti-{uuid.uuid4().hex}"
    _metti_segno(nodo, segno)
    return sanifica_html(str(soup).replace(segno, contenuto, 1))


def _metti_segno(nodo, segno: str) -> None:
    """Al posto del blocco (paragrafo, div...) che contiene solo _documenti_, così i
    documenti non finiscono dentro un <p>; una cella o una voce di elenco si svuota soltanto.
    Se il segnaposto sta in mezzo al testo, si sostituisce solo lui."""
    blocco = nodo.parent
    if blocco is None or blocco.parent is None or blocco.get_text(strip=True) != "_documenti_":
        nodo.replace_with(_DOCUMENTI.sub(segno, nodo, count=1))
        return
    while (
        blocco.name not in _CONTENITORI
        and blocco.parent.parent is not None  # non la radice del documento
        and blocco.parent.name not in _CONTENITORI
        and blocco.parent.get_text(strip=True) == "_documenti_"
    ):
        blocco = blocco.parent
    if blocco.name in _CONTENITORI:
        blocco.clear()
        blocco.append(segno)
    else:
        blocco.replace_with(segno)


def modello_importato(html: str) -> str:
    """Modello del verbale dall'HTML prodotto da LibreOffice (Word o ODT convertito): il solo
    contenuto del corpo, senza intestazione e fogli di stile, sanificato."""
    soup = BeautifulSoup(html, "html.parser")
    corpo = soup.body or soup
    for tag in corpo.find_all(["style", "meta", "title", "link"]):
        tag.decompose()
    return sanifica_html(corpo.decode_contents()).strip()
