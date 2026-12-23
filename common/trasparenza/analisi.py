"""Analisi e estrazione del modulo trasparenza, senza database: preparazione dei contenuti
(pagina web, documento da URL, file caricati), prompt dell'analisi generato dallo schema o dal
controllo scelto, chiamata all'LLM, report HTML composto dalla risposta JSON. Le esegue il worker
(lavori della tabella trasparenza_lavori).

I documenti arrivano all'LLM come testo: PDF e documenti di testo convertiti in Markdown dal
converter, fogli di calcolo come tabelle, CSV come sono, XML e JSON compattati, pagine web come HTML del contenuto.
"""

from __future__ import annotations

import html as html_lib
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from urllib.parse import urlparse

from pa_common.conversione import testo as testo_semplice
from pa_common.conversione.fogli import fogli_in_markdown
from pa_common.errori import ConversioneNonRiuscita
from pydantic import BaseModel, Field, ValidationError

from common.documenti import DOCUMENTO_SCANSIONATO, DocumentiError

from . import fonti
from .estrazione import MAX_TESTO, estrai, json_schema
from .registro import genera_prompt, get_schema, trova_prompt
from .sicurezza import sanifica_html

log = logging.getLogger("common.trasparenza.analisi")

_RE_TRA_TAG = re.compile(r">\s+<")


def compatta(testo: str, estensione: str) -> str:
    """XML senza gli spazi tra i tag e JSON senza indentazione: i file indentati arrivano presto
    al limite di lunghezza. L'XML resta testo, non lo si interpreta (niente entità esterne); un
    JSON non valido resta com'è."""
    if estensione == "xml":
        return _RE_TRA_TAG.sub("><", testo).strip()
    if estensione == "json":
        try:
            return json.dumps(json.loads(testo), ensure_ascii=False, separators=(",", ":"))
        except ValueError:
            return testo.strip()
    return testo

ANALISI = "ANALISI"
ESTRAZIONE = "ESTRAZIONE"

# Il modello risponde con un JSON compatto (ReportAnalisi) e il report HTML lo compone il
# server: i token generati sono il contenuto e non il markup, che con i modelli locali è la
# parte lenta dell'analisi; badge e tabella sono sempre uguali e leggibili anche in PDF e Word.
OUTPUT_RULES = """
Rispondi ESCLUSIVAMENTE con l'oggetto JSON richiesto, senza HTML né Markdown, con questi campi:

1. "analisi": l'analisi descrittiva dei risultati, in paragrafi di testo semplice (uno per elemento):
   - descrivi l'esito globale dell'audit;
   - commenta la qualità dei dati rispetto ai requisiti delle Istruzioni operative ANAC (All. 4 alla delibera n. 495/2024, come modificato dalla delibera n. 481/2025), limitandoti a quelli verificabili dal documento: integrità, completezza (esattezza e accuratezza), tempestività, costante aggiornamento, semplicità di consultazione, comprensibilità, omogeneità, facile accessibilità e riutilizzabilità (formato aperto), conformità ai documenti originali, indicazione della provenienza (se il dato è una rielaborazione), riservatezza;
   - spiega le criticità riscontrate nei formati, nella tempestività e nella completezza dei dati.
   Sii sintetico: niente ripetizioni di quanto già riportato nei rilievi.

2. "rilievi": la tabella riepilogativa, una riga per ogni campo o controllo verificato, con:
   - "campo": il campo o controllo;
   - "valore_rilevato": il valore trovato nel documento (breve);
   - "esito": uno tra "Positivo", "Negativo" (dato mancante o errore grave), "Parziale" (dato presente ma
     formato errato o incompleto), "Non Applicabile", "Non valutabile";
   - "nota_correttiva": cosa correggere (vuota se l'esito è positivo).

3. "livello_open_data" (da 1 a 5) e "motivazione_open_data" (una frase).

4. "esito_globale": uno tra "Conforme", "Parzialmente conforme", "Non conforme".

5. "esito_validazione", secondo il § 2 delle Istruzioni operative, uno solo tra:
   * "Pubblicabile" (nessuna difformità);
   * "Pubblicabile provvisoriamente" (difformità lievi: il dato va sostituito non appena disponibili dati conformi);
   * "Non pubblicabile" (difformità macroscopiche);
   e "motivazione_validazione": la motivazione in una frase.
"""

WEB_PARSING_RULES = """
Ti verrà fornito il codice HTML della pagina. Segui queste direttive:
1. FILTRO RUMORE: Ignora i menu di navigazione, i footer, i banner e gli script. Concentrati esclusivamente sull'area dei contenuti che descrive i dati da analizzare.
2. ESTRAZIONE CONTATTI: Cerca i dati non solo nel testo visibile, ma anche negli attributi dei link (es. <a href="mailto:..."> o <a href="tel:...">).
3. COERENZA: Se i dati nel codice HTML sono discordanti rispetto ai placeholder forniti, segnalalo nel campo "Dettagli".
"""

OPEN_DATA_RULES = """
In base all'estensione del file (_FILE_EXTENSION_), assegna il livello di Open Data secondo gli standard AGID:
   - **Livello 1**: Formati leggibili da umani ma non strutturati (es. PDF, DOCX).
   - **Livello 2**: Formati strutturati ma proprietari (es. XLS, XLSX).
   - **Livello 3**: Formati strutturati, aperti e non proprietari (es. CSV, ODS, XML, JSON, HTML).
   - **Livello 4**: Dati che utilizzano standard W3C (RDF).
   - **Livello 5**: Linked Open Data (LOD) collegati a dataset esterni.
"""

SISTEMA_ESTRAZIONE = (
    "Estrai dati strutturati dai documenti della Pubblica Amministrazione italiana. Rispondi solo "
    "con l'oggetto JSON richiesto."
)


class AnalisiNonRiuscita(Exception):
    """Errore con un messaggio già pronto per l'utente."""


class DocumentoScansionato(AnalisiNonRiuscita):
    """Un documento da analizzare è una scansione (tutto o in parte): criticità bloccante sul
    formato. Il contenuto si analizza lo stesso se l'OCR del RAG lo legge, o se le pagine
    scansionate sono tutte ricercabili (il testo dell'OCR incorporato nel PDF); altrimenti
    l'analisi non si fa (`motivo`: perché l'OCR non c'è o non l'ha letto). `pagine` numerate
    da 1: tutte le pagine scansionate, `ricercabili` quelle con il testo dell'OCR incorporato,
    `totale` le pagine del documento; `incorporato`: il testo analizzato è quello dell'OCR del PDF."""

    def __init__(self, nome: str, pagine: list[int], totale: int, motivo: str = "", ricercabili: list[int] = ()):
        self.nome, self.totale, self.motivo = nome, totale, motivo
        self.ricercabili = sorted(ricercabili)
        self.pagine = sorted({*pagine, *ricercabili})
        self.incorporato = False
        super().__init__(nome)

    def __str__(self) -> str:
        testo = f"{self.nome}: {_descrivi_pagine(self.pagine, self.totale)}"
        if self.ricercabili:
            n = len(self.ricercabili)
            testo += (
                f" ({'la pagina' if n == 1 else 'le pagine'} {_intervalli(self.ricercabili)} "
                f"{'ha' if n == 1 else 'hanno'} il testo di un OCR incorporato"
                + (", usato per l'analisi" if self.incorporato else "")
                + ")"
            )
        return testo


def _intervalli(numeri: list[int]) -> str:
    """[1, 2, 3, 5] -> "1-3, 5"."""
    parti: list[str] = []
    for n in sorted(numeri):
        if parti and parti[-1].split("-")[-1] == str(n - 1):
            parti[-1] = f"{parti[-1].split('-')[0]}-{n}"
        else:
            parti.append(str(n))
    return ", ".join(parti)


def _descrivi_pagine(pagine: list[int], totale: int) -> str:
    if not pagine or len(pagine) == totale:
        return "è interamente una scansione" if totale > 1 else "è una scansione (un'immagine)"
    return f"{'la pagina' if len(pagine) == 1 else 'le pagine'} {_intervalli(pagine)} di {totale} {'è' if len(pagine) == 1 else 'sono'} una scansione"


_NORMA_FORMATO = (
    "I documenti pubblicati in Amministrazione Trasparente devono essere accessibili (L. 4/2004) e in "
    "formato aperto e riutilizzabile (art. 7 d.lgs. 33/2013; requisito della facile accessibilità e "
    "riutilizzabilità delle Istruzioni operative ANAC): una scansione non lo è"
)
_RIMEDIO = "Pubblicare il documento nativo (PDF generato dal file di testo, ODT, DOCX) al posto della scansione"
_AVVISO_OCR = (
    "Il contenuto delle scansioni è stato letto con l'OCR, che può sbagliare cifre, importi, date e le "
    "parti scritte a mano: "
    "i dati vanno verificati sull'originale. Con questa criticità l'esito di validazione non va oltre "
    '"Pubblicabile provvisoriamente": il dato va sostituito con il documento nativo appena disponibile.'
)
ISTRUZIONI_SCANSIONI = """
<documenti_scansionati>
Questi documenti sono scansioni e il loro testo è stato letto con l'OCR: _ELENCO_.
La criticità sul formato (accessibilità e formato aperto) la riporta già il sistema nel report, con il
limite all'esito di validazione: non aggiungerla ai rilievi. Valuta il contenuto. Il testo dell'OCR può
contenere errori di lettura, soprattutto in cifre, importi, date e nelle parti scritte a mano (nomi,
firme, campi compilati), che spesso escono come sequenze di simboli: se un dato non si legge con certezza,
indica l'esito "Non valutabile" e chiedi di verificarlo sul documento originale.
</documenti_scansionati>
"""


def scansioni_bloccanti(scansioni: list[DocumentoScansionato]) -> AnalisiNonRiuscita:
    """Documenti scansionati che l'OCR non ha letto: senza il loro testo l'analisi non si fa.
    Un solo errore per tutti, così si correggono insieme."""
    elenco = "; ".join(str(s) for s in scansioni)
    documenti = "un documento scansionato" if len(scansioni) == 1 else f"{len(scansioni)} documenti scansionati"
    motivi = sorted({s.motivo[:1].lower() + s.motivo[1:] for s in scansioni if s.motivo})
    return AnalisiNonRiuscita(
        f"Criticità bloccante, analisi non eseguita: {documenti} ({elenco}). {_NORMA_FORMATO}. "
        + (f"Il contenuto non si è potuto leggere con l'OCR: {'; '.join(motivi)}. " if motivi else "")
        + "Pubblica il documento nativo (PDF generato dal file di testo, ODT, DOCX) e ripeti la verifica"
    )


@dataclass
class File:
    nome: str
    contenuto: bytes
    descrizione: str = ""

    @property
    def estensione(self) -> str:
        return fonti.estensione(self.nome)


@dataclass
class Contesto:
    """Dati dell'ente e della richiesta che entrano nel prompt dell'analisi."""

    ente: str
    caratteristiche: str = ""
    note: str = ""
    data_adozione: str = ""
    data_pubblicazione: str = ""


# --- prompt ----------------------------------------------------------------------------------


def prompt_analisi(controllo: str, contesto: Contesto, *, estensione: str = "", url: str = "") -> str:
    """Prompt dell'analisi per uno schema o un suo controllo (variante), con il contesto.
    Per una pagina web indica l'URL al posto dell'estensione e aggiunge le regole di lettura
    dell'HTML."""
    schema, variante = trova_prompt(controllo)
    if schema is None:
        raise AnalisiNonRiuscita("Schema o controllo non previsto")
    if schema.controlli_per_sezione and variante is None:
        raise AnalisiNonRiuscita("Per questo schema scegli la sezione da controllare")
    prompt = genera_prompt(schema, variante)
    if url:
        prompt = prompt.replace("- Estensione originale file: _FILE_EXTENSION_", "- URL di estrazione: _URL_", 1)
        prompt = prompt.replace(
            "</authority_features>\n",
            "</authority_features>\n\n<istruzioni_web_parsing>\n_WEB_PARSING_RULES_\n</istruzioni_web_parsing>\n",
            1,
        )
        prompt = prompt.rstrip().removesuffix("Ecco il testo del documento da analizzare:").rstrip()
        prompt += "\n\nEcco il codice HTML da analizzare:"
    valori = {
        "_OUTPUT_RULES_": OUTPUT_RULES,
        "_WEB_PARSING_RULES_": WEB_PARSING_RULES,
        "_OPEN_DATA_RULES_": OPEN_DATA_RULES,
        "_ADDITIONAL_REQUESTS_": "",
        "_NOTES_": contesto.note or "nessuna",
        "_CUSTOMER_NAME_": contesto.ente,
        "_AUTHORITY_FEATURES_": contesto.caratteristiche or "Non indicate.",
        "_PUB_DATE_": contesto.data_pubblicazione or "N/A",
        "_ADOPTION_DATE_": contesto.data_adozione or "N/A",
        "_DATA_ANALISI_": datetime.now().strftime("%d/%m/%Y"),
        "_URL_": url,
        "_FILE_EXTENSION_": estensione,
    }
    for segnaposto, valore in valori.items():
        prompt = prompt.replace(segnaposto, valore)
    return prompt


# --- report ----------------------------------------------------------------------------------

EsitoRilievo = Literal["Positivo", "Negativo", "Parziale", "Non Applicabile", "Non valutabile"]
EsitoGlobale = Literal["Conforme", "Parzialmente conforme", "Non conforme"]
EsitoValidazione = Literal["Pubblicabile", "Pubblicabile provvisoriamente", "Non pubblicabile"]


class Rilievo(BaseModel):
    campo: str
    valore_rilevato: str
    esito: EsitoRilievo
    nota_correttiva: str


class ReportAnalisi(BaseModel):
    """Risposta del modello. L'ordine dei campi è quello di generazione: prima l'analisi e i
    rilievi, poi gli esiti che ne discendono."""

    analisi: list[str]
    rilievi: list[Rilievo]
    livello_open_data: int = Field(ge=1, le=5)
    motivazione_open_data: str
    esito_globale: EsitoGlobale
    esito_validazione: EsitoValidazione
    motivazione_validazione: str


def _testo(tipo: str = "string") -> dict:
    return {"type": tipo}


def _scelta(valori: tuple[str, ...]) -> dict:
    return {"type": "string", "enum": list(valori)}


# Schema della risposta (in stile Gemini, tradotto da json_schema come per l'estrazione)
SCHEMA_REPORT = {
    "type": "object",
    "properties": {
        "analisi": {"type": "array", "items": _testo()},
        "rilievi": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "campo": _testo(),
                    "valore_rilevato": _testo(),
                    "esito": _scelta(EsitoRilievo.__args__),
                    "nota_correttiva": _testo(),
                },
            },
        },
        "livello_open_data": {"type": "integer", "minimum": 1, "maximum": 5},
        "motivazione_open_data": _testo(),
        "esito_globale": _scelta(EsitoGlobale.__args__),
        "esito_validazione": _scelta(EsitoValidazione.__args__),
        "motivazione_validazione": _testo(),
    },
}

_COLORI_RILIEVO = {
    "Positivo": "#28a745",
    "Negativo": "#dc3545",
    "Parziale": "#ffc107",
    "Non Applicabile": "#6c757d",
    "Non valutabile": "#6c757d",
}
_COLORI_GLOBALE = {"Conforme": "#28a745", "Parzialmente conforme": "#ffc107", "Non conforme": "#dc3545"}
_COLORI_VALIDAZIONE = {
    "Pubblicabile": "#28a745",
    "Pubblicabile provvisoriamente": "#ffc107",
    "Non pubblicabile": "#dc3545",
}
_COLORE_OPEN_DATA = {1: "#dc3545", 2: "#fd7e14", 3: "#ffc107", 4: "#20c997", 5: "#28a745"}
_TESTO_SCURO = {"#ffc107", "#20c997"}  # sfondi chiari: testo nero
_CELLA = "border: 1px solid #999; padding: 6px; vertical-align: top;"


def _badge(testo: str, colore: str, classe: str = "") -> str:
    attributo = f' class="{classe}"' if classe else ""
    testo_colore = "#000" if colore in _TESTO_SCURO else "#fff"
    return (
        f'<span{attributo} style="background-color: {colore}; color: {testo_colore}; padding: 2px 8px; '
        f'border-radius: 4px; font-weight: bold;">{html_lib.escape(testo)}</span>'
    )


def componi_report(
    r: ReportAnalisi,
    titolo: str,
    fonte: str,
    non_letti: list[str] = (),
    scansioni: list[DocumentoScansionato] = (),
) -> str:
    """Report HTML dell'analisi, con stili in linea (si modifica nell'editor e si esporta in
    PDF o Word). L'esito di validazione sta nel badge con class="esito-validazione";
    `non_letti`: documenti collegati alla pagina che non è stato possibile leggere;
    `scansioni`: documenti scansionati letti con l'OCR, con la criticità bloccante sul formato
    (testo fisso, non del modello)."""
    e = html_lib.escape
    righe = "".join(
        "<tr>"
        f'<td style="{_CELLA}">{e(x.campo)}</td>'
        f'<td style="{_CELLA}">{e(x.valore_rilevato)}</td>'
        f'<td style="{_CELLA}">{_badge(x.esito, _COLORI_RILIEVO[x.esito])}</td>'
        f'<td style="{_CELLA}">{e(x.nota_correttiva)}</td>'
        "</tr>"
        for x in r.rilievi
    )
    intestazione = "".join(
        f'<th style="{_CELLA} background-color: #e9ecef;">{c}</th>'
        for c in ("Campo", "Valore rilevato", "Esito", "Nota correttiva")
    )
    html = (
        f"<h2>Analisi di conformità: {e(titolo)}</h2>"
        f"<p><strong>Fonte:</strong> {e(fonte)}<br/>"
        f"<strong>Data dell'analisi:</strong> {datetime.now():%d/%m/%Y}</p>"
        + (
            "<p><strong>Documenti collegati non letti</strong> (non considerati nell'analisi):</p><ul>"
            + "".join(f"<li>{e(x)}</li>" for x in non_letti)
            + "</ul>"
            if non_letti
            else ""
        )
        + (
            '<div style="border: 2px solid #dc3545; padding: 8px 12px; margin: 12px 0;">'
            f"<p><strong>Criticità bloccante sul formato:</strong> {_badge('Documenti scansionati', '#dc3545')}</p>"
            "<ul>" + "".join(f"<li>{e(str(s))}</li>" for s in scansioni) + "</ul>"
            f"<p>{e(_NORMA_FORMATO)}. {e(_RIMEDIO)}.</p>"
            f"<p>{e(_AVVISO_OCR)}</p>"
            "</div>"
            if scansioni
            else ""
        )
        + "<h3>1. Analisi descrittiva dei risultati</h3>"
        + "".join(f"<p>{e(paragrafo)}</p>" for paragrafo in r.analisi if paragrafo.strip())
        + "<h3>2. Sintesi tecnica, Open Data ed esito di validazione</h3>"
        f"<p><strong>Esito globale:</strong> {_badge(r.esito_globale, _COLORI_GLOBALE[r.esito_globale])}</p>"
        f"<p><strong>Livello Open Data:</strong> "
        f"{_badge(f'Livello {r.livello_open_data}', _COLORE_OPEN_DATA[r.livello_open_data])} "
        f"{e(r.motivazione_open_data)}</p>"
        f"<p><strong>Esito di validazione:</strong> "
        f"{_badge(r.esito_validazione, _COLORI_VALIDAZIONE[r.esito_validazione], 'esito-validazione')} "
        f"{e(r.motivazione_validazione)}</p>"
        "<h3>3. Tabella riepilogativa</h3>"
        '<table style="width: 100%; border-collapse: collapse; font-size: 13px;">'
        f"<tr>{intestazione}</tr>{righe}</table>"
    )
    return f"<div class='compliance-section'>{sanifica_html(html)}</div>"


# --- contenuti -------------------------------------------------------------------------------


async def testo_file(f: File, documenti, scansioni: list[DocumentoScansionato] | None = None) -> str:
    """Testo di un file per l'LLM (`documenti`: client del converter). Con `scansioni`
    (l'analisi) un documento scansionato, anche solo in parte, si legge con l'OCR del RAG
    (`documenti.ocr`) e finisce in `scansioni`, per la criticità sul formato; se l'OCR non c'è
    o non lo legge, solleva `DocumentoScansionato` con il motivo. Un PDF ricercabile (con il
    testo dell'OCR) non è una scansione."""
    if f.estensione in fonti.TESTI:
        return compatta(testo_semplice(f.contenuto), f.estensione)
    if f.estensione in fonti.FOGLI:
        # numeri con il formato interno: le verifiche controllano come il dato è presentato
        # (registro.REGOLA_NUMERI_FOGLI_DI_CALCOLO)
        try:
            return fogli_in_markdown(f.contenuto, f".{f.estensione}", annota_formato=True)
        except ConversioneNonRiuscita as e:
            raise AnalisiNonRiuscita(f"Impossibile leggere il foglio di calcolo {f.nome}: {e}") from e
    if f.estensione in fonti.DOCUMENTI:
        if scansioni is None:
            testo = await documenti.markdown(f.contenuto, f.nome)
        else:
            testo = await _testo_audit(f, documenti, scansioni)
        if not testo.strip():
            raise AnalisiNonRiuscita(
                f"{f.nome} non contiene testo leggibile (forse è una scansione): per ora non si può analizzare"
            )
        return testo
    raise AnalisiNonRiuscita(f"Formato non ammesso: {f.nome}")


async def _testo_audit(f: File, documenti, scansioni: list[DocumentoScansionato]) -> str:
    """Testo di un documento per l'analisi. Con pagine scansionate senza testo serve l'OCR del
    RAG; se sono tutte ricercabili si preferisce comunque l'OCR del RAG (di solito migliore) e,
    senza, si usa il testo dell'OCR incorporato. In ogni caso il documento va in `scansioni`."""
    try:
        letto = await documenti.markdown_audit(f.contenuto, f.nome)
    except DocumentiError as e:
        if e.codice != DOCUMENTO_SCANSIONATO:
            raise
        scansione = DocumentoScansionato(f.nome, e.pagine, e.totale, ricercabili=e.ricercabili)
        testo = await _testo_della_scansione(f, documenti, scansione)
        scansioni.append(scansione)
        return testo
    if not letto.ricercabili:
        return letto.testo
    scansione = DocumentoScansionato(f.nome, [], letto.totale, ricercabili=letto.ricercabili)
    scansioni.append(scansione)
    try:
        return await _testo_della_scansione(f, documenti, scansione)
    except DocumentoScansionato:
        log.info("%s: OCR del RAG non disponibile (%s), uso il testo dell'OCR incorporato", f.nome, scansione.motivo)
        scansione.incorporato, scansione.motivo = True, ""
        return letto.testo


async def _testo_della_scansione(f: File, documenti, scansione: DocumentoScansionato) -> str:
    """Testo di un documento scansionato dall'OCR del RAG; senza, `scansione` con il motivo."""
    ocr = getattr(documenti, "ocr", None)
    if ocr is None:
        scansione.motivo = "manca l'OCR"
        raise scansione
    try:
        testo = await ocr(f.contenuto, f.nome)
    except ValueError as e:  # OCR non disponibile o documento non letto (definitivo)
        scansione.motivo = str(e).removeprefix(f"{f.nome}: ")
        raise scansione from e
    if not testo.strip():
        scansione.motivo = "l'OCR non ha trovato testo"
        raise scansione
    return testo


def _intestato(titolo: str, testo: str) -> str:
    return f"--- {titolo} ---\n{testo}\n--- FINE ---"


@dataclass
class Contenuti:
    parti: list[str]
    estensione: str = ""  # del file analizzato (livello Open Data)
    url: str = ""  # della pagina web analizzata
    fonte: str = ""  # per il report: URL o nomi dei file
    non_letti: list[str] = field(default_factory=list)  # documenti collegati saltati, con il motivo
    # documenti scansionati letti con l'OCR (l'analisi): criticità bloccante sul formato
    scansioni: list[DocumentoScansionato] = field(default_factory=list)

    @property
    def testo(self) -> str:
        return "\n\n".join(self.parti)


async def contenuti(
    url: str,
    files: list[File],
    documenti,
    *,
    analizza_documenti=False,
    max_documenti=fonti.MAX_DOCUMENTI,
    segui_link=False,
    max_link=fonti.MAX_LINK,
    client=None,
    audit=False,
) -> Contenuti:
    """Pagina web (con i documenti e i link collegati), documento indicato da un URL o file
    caricati. `client`: client HTTP da usare (nei test). `audit` (l'analisi): i documenti
    scansionati, anche collegati, si leggono con l'OCR e finiscono in `scansioni`; se uno non
    si legge, nessun contenuto e un solo errore che elenca tutti quelli non letti
    (`scansioni_bloccanti`)."""
    scansioni: list[DocumentoScansionato] | None = [] if audit else None
    illeggibili: list[DocumentoScansionato] = []

    async def leggi(f: File) -> str:
        try:
            return await testo_file(f, documenti, scansioni)
        except DocumentoScansionato as e:
            illeggibili.append(e)
            return ""

    def fine(parti: list[str], **campi) -> Contenuti:
        if illeggibili:
            raise scansioni_bloccanti(illeggibili)
        return Contenuti(parti, fonte=fonte, scansioni=scansioni or [], **campi)

    fonte = url
    if url:
        est = fonti.estensione(urlparse(url).path)
        if est in fonti.ESTENSIONI:  # l'URL è direttamente un documento
            nome, dati = await fonti.documento_da_url(url, client)
            files = [File(nome if fonti.estensione(nome) == est else f"documento.{est}", dati)]
        else:
            pagina = await fonti.pagina(
                url, analizza_documenti=analizza_documenti, max_documenti=max_documenti,
                segui_link=segui_link, max_link=max_link, client=client,
            )  # fmt: skip
            parti = [_intestato(f"CONTENUTO DELLA PAGINA WEB ({url})", pagina.html)]
            non_letti = list(pagina.non_letti)
            for nome, dati in pagina.documenti:
                try:
                    parti.append(_intestato(f"DOCUMENTO COLLEGATO: {nome}", await leggi(File(nome, dati))))
                except AnalisiNonRiuscita as e:  # un allegato illeggibile non ferma l'analisi
                    log.warning("Documento collegato %s non letto: %s", nome, e)
                    non_letti.append(f"{nome}: {e}")
                except Exception as e:  # noqa: BLE001 - es. converter non raggiungibile
                    log.warning("Documento collegato %s non convertito: %s", nome, e)
                    non_letti.append(f"{nome}: non convertito in testo")
            return fine(parti, url=url, non_letti=non_letti)
    if not files:
        raise AnalisiNonRiuscita("Indica una pagina web o carica dei documenti")
    fonte = fonte or ", ".join(f.nome for f in files)
    if len(files) == 1:
        testo = await leggi(files[0])
        return fine([testo], estensione=files[0].estensione)
    mappa = "\n".join(
        f"Documento [{i}]: {f.nome} | Note utente: {f.descrizione or 'nessuna'} | Estensione: {f.estensione.upper()}"
        for i, f in enumerate(files, start=1)
    )
    parti = [_intestato("MAPPA DEI DOCUMENTI ALLEGATI ALL'AUDIT", mappa)]
    for f in files:
        parti.append(_intestato(f"DOCUMENTO {f.nome} (note: {f.descrizione or 'nessuna'})", await leggi(f)))
    return fine(parti, estensione="Insieme di documenti misti")


def _righe_tabelle(testo: str) -> int:
    """Righe di dati delle tabelle Markdown (senza intestazioni)."""
    righe = intestazioni = 0
    for riga in testo.splitlines():
        if riga.startswith("|---"):
            intestazioni += 1
        elif riga.startswith("|"):
            righe += 1
    return righe - intestazioni


def _migliaia(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def _controlla_lunghezza(c: Contenuti, max_caratteri: int) -> None:
    """Il contenuto va al modello per intero: un'analisi di una parte non sarebbe un audit
    completo. Il limite dipende dal contesto del modello (TRASPARENZA_MAX_CARATTERI)."""
    caratteri = len(c.testo)
    if caratteri <= max_caratteri:
        return
    limite = f"oltre il limite di {_migliaia(max_caratteri)} impostato per il modello in uso (TRASPARENZA_MAX_CARATTERI)"
    if c.estensione in fonti.FOGLI:
        raise AnalisiNonRiuscita(
            f"Il foglio di calcolo è troppo lungo per un'analisi completa: {_migliaia(_righe_tabelle(c.testo))} righe, "
            f"{_migliaia(caratteri)} caratteri, {limite}. Analizzarne solo una parte non darebbe un audit completo: "
            "dividi il file (es. per mese) o chiedi all'amministratore di alzare il limite, se il modello lo consente"
        )
    raise AnalisiNonRiuscita(
        f"Contenuto troppo lungo per un'analisi completa: {_migliaia(caratteri)} caratteri, {limite}. "
        "Dividilo e riprova, o chiedi all'amministratore di alzare il limite, se il modello lo consente"
    )


# --- esecuzione ------------------------------------------------------------------------------


async def analizza(controllo: str, c: Contenuti, contesto: Contesto, llm, max_caratteri: int = MAX_TESTO) -> dict:
    """Report HTML dell'analisi con l'esito di validazione. `max_caratteri`: contenuto al
    massimo, secondo il contesto del modello."""
    _controlla_lunghezza(c, max_caratteri)
    prompt = prompt_analisi(controllo, contesto, estensione=c.estensione, url=c.url)
    if c.scansioni:
        prompt = _con_istruzioni_scansioni(prompt, c.scansioni)
    log.info("Analisi %s: %d caratteri di contenuto", controllo, len(c.testo))
    risposta = await llm.dati_json(prompt, c.testo, json_schema(SCHEMA_REPORT))
    try:
        report = ReportAnalisi.model_validate(risposta)
    except ValidationError as e:
        raise AnalisiNonRiuscita(f"Il modello ha risposto in un formato non previsto: {e.error_count()} errori") from e
    schema, variante = trova_prompt(controllo)
    titolo = f"{schema.articolo[:1].upper()}{schema.articolo[1:]} - {variante.titolo if variante else schema.titolo}"
    if c.scansioni:
        report = limita_per_scansioni(report, c.scansioni)
    return {"html": componi_report(report, titolo, c.fonte or c.url, c.non_letti, c.scansioni)}


def _con_istruzioni_scansioni(prompt: str, scansioni: list[DocumentoScansionato]) -> str:
    """Le istruzioni sui documenti scansionati, prima della riga che introduce il contenuto."""
    istruzioni = ISTRUZIONI_SCANSIONI.replace("_ELENCO_", "; ".join(str(s) for s in scansioni))
    testo = prompt.rstrip()
    i = testo.rfind("\n\nEcco ")
    if i < 0:
        return f"{testo}\n{istruzioni}"
    return f"{testo[:i]}\n{istruzioni}{testo[i:]}"


def limita_per_scansioni(r: ReportAnalisi, scansioni: list[DocumentoScansionato]) -> ReportAnalisi:
    """Con documenti scansionati il formato non è conforme: un rilievo fisso in testa alla
    tabella, l'esito globale al più "Parzialmente conforme" e quello di validazione al più
    "Pubblicabile provvisoriamente" (difformità lieve: si pubblica in attesa del documento
    nativo, e il verbale ne dà conto). Esiti peggiori restano."""
    rilievo = Rilievo(
        campo="Formato dei documenti (scansioni)",
        valore_rilevato="; ".join(str(s) for s in scansioni),
        esito="Negativo",
        nota_correttiva=_RIMEDIO,
    )
    aggiornato = {"rilievi": [rilievo, *r.rilievi]}
    if r.esito_globale == "Conforme":
        aggiornato["esito_globale"] = "Parzialmente conforme"
    if r.esito_validazione == "Pubblicabile":
        aggiornato["esito_validazione"] = "Pubblicabile provvisoriamente"
        aggiornato["motivazione_validazione"] = (
            "Contenuto senza difformità, ma pubblicato con documenti scansionati, non accessibili né in formato "
            f"aperto: da sostituire con il documento nativo appena disponibile. {r.motivazione_validazione}"
        ).strip()
    return r.model_copy(update=aggiornato)


async def estrai_dati(
    schema_id: str, variante_id: str, c: Contenuti, llm, sezione_id: str = "", max_caratteri: int = MAX_TESTO
) -> dict:
    """Dati per precompilare il form dello schema, con gli avvisi su ciò che manca."""
    _controlla_lunghezza(c, max_caratteri)
    schema = get_schema(schema_id)
    if schema is None:
        raise AnalisiNonRiuscita("Schema non previsto")
    variante = schema.variante(variante_id) if variante_id else None

    async def genera(prompt: str, schema_risposta: dict) -> dict:
        return await llm.dati_json(SISTEMA_ESTRAZIONE, f"{prompt}\n\n{c.testo}", json_schema(schema_risposta))

    risultato = await estrai(schema, variante, genera, sezione_id)
    if c.non_letti:
        risultato["avvisi"] = [*(f"Documento collegato non letto: {x}" for x in c.non_letti), *risultato.get("avvisi", [])]
    return risultato
