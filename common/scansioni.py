"""Pagine scansionate lette dall'OCR del RAG dell'ente.

atti-pa non ha un OCR suo: il converter legge il testo dei documenti e, se trova pagine
scansionate (o un'immagine), lo dice (codice PAGINE_SCANSIONATE, common/documenti.py). Il
worker allora manda il documento alla conversione del RAG dell'ente (POST
/external/v1/convert, common/rag.py), con l'OCR e i limiti configurati lì, e ne riceve il
testo pagina per pagina. Il ripiego sull'OCR esterno e su Google Vision resta nel RAG, solo su
richiesta del revisore: da qui non si chiede.

Usi: il testo degli atti e delle norme caricati (coda "convertiti"), i documenti delle
estrazioni e delle importazioni della trasparenza (`DocumentiConRag`; nell'analisi una
scansione è una criticità bloccante sul formato, ma il contenuto si legge lo stesso con
`DocumentiConRag.ocr`), le pagine scansionate dello strumento "Da PDF a documento
modificabile" (le trascrizioni tornano al converter, ognuna al suo posto).
"""

from __future__ import annotations

import asyncio
import logging
import time

from pa_common import ingresso
from pa_common.errori import FileNonValido

from common.documenti import DocumentiError
from common.rag import FORMATI_CONVERSIONE, RagClient, RagError

log = logging.getLogger("common.scansioni")

INTERVALLO = 3.0  # secondi tra le prime richieste di stato al RAG (poi crescono fino a 30)

SENZA_RAG = (
    "Il documento ha pagine scansionate: per leggerle serve il collegamento al RAG "
    "(Amministrazione, Collegamento al RAG)"
)


class ScansioneNonLetta(Exception):
    """Pagine scansionate non lette. `temporaneo`: RAG non raggiungibile o in ritardo, si
    può riprovare; altrimenti il documento non si legge (RAG non collegato, conversione
    non riuscita, formato che il RAG non accetta)."""

    def __init__(self, messaggio: str, temporaneo: bool = False):
        super().__init__(messaggio)
        self.temporaneo = temporaneo


def _per_il_rag(contenuto: bytes, nome: str) -> tuple[bytes, str]:
    """Il documento come lo accetta il RAG: senza busta di firma (.p7m) e con l'estensione
    del contenuto reale."""
    try:
        f = ingresso.verifica(contenuto, nome)
    except FileNonValido as e:
        raise ScansioneNonLetta(str(e)) from e
    if f.estensione.lstrip(".") not in FORMATI_CONVERSIONE:
        raise ScansioneNonLetta(f"Il RAG non legge i file {f.estensione}: caricare un PDF o un'immagine PNG o JPG")
    return f.contenuto, f.nome


def rag_dell_ente(http, ente, segreto: str) -> RagClient | None:
    """Il client del RAG dell'ente, None se non è collegato o la chiave non si decifra."""
    if ente is None:
        return None
    try:
        return RagClient.dell_ente(http, ente.rag_json, segreto)
    except RagError as e:
        log.warning("Ente %s: collegamento al RAG non utilizzabile: %s", ente.id, e)
        return None


def _rag_temporaneo(e: RagError) -> bool:
    # rete, tempo scaduto o errore del server; 404: il lavoro si è perso, si rifà
    return e.stato_http is None or e.stato_http >= 500 or e.stato_http in (404, 429)


async def pagine_dal_rag(
    rag: RagClient | None, contenuto: bytes, nome: str, *, timeout: float
) -> list[str]:
    """Testo Markdown del documento pagina per pagina, dalla conversione del RAG (con l'OCR
    delle pagine scansionate). Aspetta al massimo `timeout` secondi. Solleva `ScansioneNonLetta`."""
    if rag is None:
        raise ScansioneNonLetta(SENZA_RAG)
    contenuto, nome = _per_il_rag(contenuto, nome)
    inizio, intervallo = time.monotonic(), INTERVALLO
    try:
        job_id = await rag.avvia_conversione(contenuto, nome)
        log.info("%s: pagine scansionate, conversione %s avviata nel RAG", nome, job_id)
        while True:
            await asyncio.sleep(intervallo)
            stato = await rag.conversione(job_id)
            if stato.get("status") == "completed":
                pagine = stato.get("pages")
                if pagine is None:  # RAG che non restituisce ancora le pagine
                    pagine = [stato.get("content") or ""]
                log.info("%s: letto dal RAG in %.0f s (%d pagine)", nome, time.monotonic() - inizio, len(pagine))
                return pagine
            if stato.get("status") == "failed":
                raise ScansioneNonLetta(f"Il RAG non ha letto le pagine scansionate: {stato.get('error') or 'errore'}")
            if time.monotonic() - inizio > timeout:
                raise ScansioneNonLetta(
                    f"Il RAG non ha letto le pagine scansionate entro {timeout / 60:.0f} minuti", temporaneo=True
                )
            intervallo = min(intervallo * 1.5, 30.0)
    except RagError as e:
        raise ScansioneNonLetta(f"Pagine scansionate non lette: {e}", temporaneo=_rag_temporaneo(e)) from e


async def testo_dal_rag(rag: RagClient | None, contenuto: bytes, nome: str, *, timeout: float) -> str:
    """Testo Markdown dell'intero documento, dalla conversione del RAG."""
    testo = "\n\n".join(p.strip() for p in await pagine_dal_rag(rag, contenuto, nome, timeout=timeout) if p.strip())
    if not testo:
        raise ScansioneNonLetta("Il RAG non ha trovato testo nel documento")
    return testo + "\n"


class DocumentiConRag:
    """Il client del converter per la trasparenza (`markdown`), con le pagine scansionate
    lette dal RAG dell'ente. Nell'analisi (`markdown_audit`) il RAG non si chiama: il converter
    dice quali pagine sono scansioni, e il testo si chiede poi con `ocr`. Errori definitivi:
    `ValueError` (ScansioneNonLetta lo diventa), che chiude il lavoro senza nuovi tentativi."""

    def __init__(self, documenti, rag: RagClient | None, timeout: float):
        self.documenti = documenti
        self.rag = rag
        self.timeout = timeout

    async def markdown(self, contenuto: bytes, nome_file: str) -> str:
        try:
            return await self.documenti.markdown(contenuto, nome_file)
        except DocumentiError as e:
            if not e.scansionato:
                raise
        return await self.ocr(contenuto, nome_file)

    async def markdown_audit(self, contenuto: bytes, nome_file: str):
        return await self.documenti.markdown_audit(contenuto, nome_file)

    async def ocr(self, contenuto: bytes, nome_file: str) -> str:
        """Testo dell'intero documento letto dal RAG dell'ente, con l'OCR delle pagine scansionate."""
        try:
            return await testo_dal_rag(self.rag, contenuto, nome_file, timeout=self.timeout)
        except ScansioneNonLetta as e:
            if e.temporaneo:
                raise
            raise ValueError(f"{nome_file}: {e}") from e
