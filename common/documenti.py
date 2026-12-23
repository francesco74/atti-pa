"""Client del servizio interno di conversione documenti (converter): conversione di formato
con LibreOffice, testo in Markdown di un documento (PDF, ODT, DOCX, DOC, RTF) e PDF in
documento modificabile (strumenti).

Il converter non ha un OCR: per un documento con pagine scansionate risponde 422 con
`codice` PAGINE_SCANSIONATE (DocumentiError.scansionato) e le pagine le legge il RAG
dell'ente (common/scansioni.py). L'analisi della trasparenza invece usa `markdown_audit`: le
scansioni senza testo non si leggono (codice DOCUMENTO_SCANSIONATO) e quelle ricercabili, con
il testo dell'OCR incorporato, si leggono ma si elencano; sono una criticità sul formato."""

import json
import logging
import time
from dataclasses import dataclass, field

import httpx

log = logging.getLogger("common.documenti")

PAGINE_SCANSIONATE = "pagine_scansionate"  # come converter/src/main.py
DOCUMENTO_SCANSIONATO = "documento_scansionato"


class DocumentiError(Exception):
    """`stato`: codice HTTP del converter (None se non raggiungibile). 4xx: il documento non
    si può convertire, ritentare non serve; 5xx o None: errore temporaneo. `codice` e
    `pagine` (numerate da 1): pagine scansionate da far leggere al RAG, o che fanno del
    documento una scansione (DOCUMENTO_SCANSIONATO, con `ricercabili` le altre pagine
    scansionate, con il testo dell'OCR, e `totale` le pagine del documento)."""

    def __init__(self, messaggio: str, stato: int | None = None, codice: str | None = None,
                 pagine: list[int] | None = None, totale: int = 0,
                 ricercabili: list[int] | None = None):  # fmt: skip
        super().__init__(messaggio)
        self.stato = stato
        self.codice = codice
        self.pagine = pagine or []
        self.totale = totale
        self.ricercabili = ricercabili or []

    @property
    def definitivo(self) -> bool:
        return self.stato is not None and 400 <= self.stato < 500

    @property
    def scansionato(self) -> bool:
        return self.codice == PAGINE_SCANSIONATE


def _errore(r: httpx.Response) -> DocumentiError:
    try:
        dati = r.json()
    except ValueError:
        return DocumentiError(r.text[:300], r.status_code)
    return DocumentiError(
        str(dati.get("detail") or r.text)[:300], r.status_code, dati.get("codice"), dati.get("pagine"),
        int(dati.get("totale") or 0), dati.get("ricercabili"),
    )


@dataclass
class TestoAudit:
    """Testo di un documento per l'analisi: `ricercabili` le pagine scansionate con il testo
    dell'OCR incorporato (numerate da 1), `totale` le pagine del documento."""

    testo: str
    ricercabili: list[int] = field(default_factory=list)
    totale: int = 0


class DocumentiClient:
    def __init__(self, base_url: str, timeout: float = 150.0):
        self._http = httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=timeout)

    async def close(self) -> None:
        await self._http.aclose()

    async def converti(self, contenuto: bytes, nome_file: str, formato: str) -> bytes:
        log.debug("Conversione di %s (%d byte) in %s", nome_file, len(contenuto), formato)
        inizio = time.perf_counter()
        try:
            r = await self._http.post(
                "/converti", params={"formato": formato}, files={"file": (nome_file, contenuto)}
            )
        except httpx.HTTPError as e:
            raise DocumentiError(f"Servizio documenti non raggiungibile: {e}") from e
        if r.status_code != 200:
            raise DocumentiError(f"Conversione non riuscita ({r.status_code}): {r.text[:200]}")
        log.debug(
            "Conversione di %s completata in %.1f s (%d byte)",
            nome_file,
            time.perf_counter() - inizio,
            len(r.content),
        )
        return r.content

    async def markdown(self, contenuto: bytes, nome_file: str) -> str:
        """Testo del documento in Markdown (per l'LLM). Pagine scansionate: DocumentiError
        con `scansionato`."""
        return (await self._markdown(contenuto, nome_file, None))["markdown"]

    async def markdown_audit(self, contenuto: bytes, nome_file: str) -> TestoAudit:
        """Testo per l'analisi della trasparenza: le scansioni non vanno all'OCR. Pagine
        scansionate senza testo: DocumentiError con codice DOCUMENTO_SCANSIONATO; le pagine
        ricercabili si leggono e si elencano."""
        dati = await self._markdown(contenuto, nome_file, {"scansioni": "blocca"})
        return TestoAudit(dati["markdown"], list(dati.get("ricercabili") or []), int(dati.get("totale") or 0))

    async def _markdown(self, contenuto: bytes, nome_file: str, params: dict | None) -> dict:
        try:
            r = await self._http.post("/markdown", params=params, files={"file": (nome_file, contenuto)})
        except httpx.HTTPError as e:
            raise DocumentiError(f"Servizio documenti non raggiungibile: {e}") from e
        if r.status_code != 200:
            errore = _errore(r)
            if errore.codice is None:
                errore.args = (f"Testo di {nome_file} non estratto ({r.status_code}): {errore}",)
            raise errore
        return r.json()

    async def editabile(
        self, contenuto: bytes, nome_file: str, formato: str, timeout: float, trascrizioni: dict[int, str] | None = None
    ) -> tuple[bytes, dict]:
        """PDF in documento modificabile (docx o odt) con immagini, intestazione e piè di
        pagina: (contenuto, statistiche {"pagine", "pagine_ocr", "immagini"}). Può durare
        minuti: `timeout` vale per questa sola chiamata. `trascrizioni`: testo delle pagine
        scansionate (numerate da 1); se ne mancano, DocumentiError con `scansionato` e `pagine`."""
        inizio = time.perf_counter()
        dati = {"trascrizioni": json.dumps({str(n): t for n, t in trascrizioni.items()})} if trascrizioni else None
        try:
            r = await self._http.post(
                "/editabile", params={"formato": formato}, files={"file": (nome_file, contenuto)}, data=dati,
                timeout=timeout,
            )  # fmt: skip
        except httpx.HTTPError as e:
            raise DocumentiError(f"Servizio documenti non raggiungibile: {e or type(e).__name__}") from e
        if r.status_code != 200:
            raise _errore(r)
        statistiche = {
            "pagine": int(r.headers.get("X-Pagine") or 0),
            "pagine_ocr": int(r.headers.get("X-Pagine-Ocr") or 0),
            "immagini": int(r.headers.get("X-Immagini") or 0),
        }
        log.debug("PDF %s reso modificabile in %.1f s (%s)", nome_file, time.perf_counter() - inizio, statistiche)
        return r.content, statistiche
