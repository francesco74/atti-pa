"""Servizio interno di conversione documenti (Flask), sulla libreria pa-common.

- `/converti`: documenti delle bozze in PDF, PDF/A, ODT o DOCX con LibreOffice headless, e
  in HTML il modello del verbale della trasparenza caricato dall'ente;
- `/markdown`: testo dei documenti in Markdown per l'LLM (PDF, ODT, DOC/DOCX/RTF, fogli di
  calcolo), usato dalla trasparenza;
- `/editabile`: PDF in documento modificabile (DOCX o ODT) con immagini, intestazione e piè
  di pagina (editabile.py), per lo strumento chiamato dal worker.

Il converter non ha un OCR: le pagine scansionate e le immagini le legge l'OCR del RAG
dell'ente, che il worker chiama (common/scansioni.py). Qui un documento con pagine
scansionate riceve 422 con `codice: "pagine_scansionate"` (e, per `/editabile`, l'elenco
`pagine`); il worker le fa trascrivere e, per `/editabile`, le ripassa in `trascrizioni`.
Con `/markdown?scansioni=blocca` (l'analisi della trasparenza) le scansioni non si leggono:
422 con `codice: "documento_scansionato"`, `pagine` (senza testo), `ricercabili` (con il
testo dell'OCR incorporato) e `totale` (pa-common, `blocca_scansioni`); se le scansioni sono
tutte ricercabili, il testo con `ricercabili` e `totale`.

Usato dall'API (e dal worker) nel namespace. La configurazione arriva dalle variabili
d'ambiente (vedi `Settings`).

In produzione: `gunicorn -c python:gunicorn_conf "main:create_app()"`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
from http import HTTPStatus
from pathlib import Path
from typing import Literal

from flask import Flask, request
from pa_common.conversione import FORMATI as FORMATI_MARKDOWN
from pa_common.conversione import Statistiche, Tempi, in_markdown_sync
from pa_common.conversione.libreoffice import FILTRI, INGRESSI, LibreOffice, Occupato
from pa_common.errori import (
    ConversioneNonRiuscita, DocumentoScansionato, FileNonValido, OcrNonDisponibile, TempoScaduto,
)
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from werkzeug.exceptions import HTTPException

import editabile

log = logging.getLogger("documenti")

ESTENSIONI_AMMESSE = INGRESSI
MIME = {
    "pdf": "application/pdf",
    "pdfa": "application/pdf",
    "odt": "application/vnd.oasis.opendocument.text",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "html": "text/html; charset=utf-8",  # con le immagini incorporate (modello del verbale)
}


# .env della radice del repository (in sviluppo: converter/src/../../.env) e della cartella
# di avvio; nell'immagine (/app/main.py) la radice non esiste e resta solo il secondo
_QUI = Path(__file__).resolve()
_FILE_ENV = tuple(
    p for p in ((_QUI.parents[2] / ".env") if len(_QUI.parents) > 2 else None, Path(".env")) if p
)


class Settings(BaseSettings):
    # .env della radice del repository e della cartella di avvio, solo in sviluppo
    # (esclusi dalle immagini Docker); le variabili d'ambiente prevalgono
    model_config = SettingsConfigDict(
        env_file=_FILE_ENV,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    soffice_bin: str = "soffice"
    # Attesa in coda + conversione restano sotto il timeout del client nell'API
    # (DOCUMENTI_TIMEOUT, 150 s): l'API riceve sempre una risposta esplicita
    conversione_timeout: int = 120
    coda_timeout: int = 25
    # Ogni LibreOffice occupa 300-500 MB: due in parallelo stanno nel limite di 1,5 GB del pod
    conversioni_parallele: int = 2
    upload_max_mb: int = 20  # come UPLOAD_MAX_MB dell'API
    max_pagine_pdf: int = 300  # PDF più lunghi rifiutati
    # PDF -> documento modificabile (/editabile, chiamato dal worker): lettura delle pagine
    # con le immagini e LibreOffice; il client del worker aspetta STRUMENTI_TIMEOUT (1800 s)
    editabile_timeout: int = 900
    # Consumatore della coda di conversione (consumatore.py): stessi valori di API e worker
    rabbitmq_url: str = "amqp://guest:guest@localhost:5672/"
    rabbitmq_prefisso: str = "atti-pa"
    archivio_dir: str = "/var/lib/atti-pa/archivio"  # in sola lettura per il converter
    # DEBUG (diagnostica dettagliata), INFO (normale), WARNING (solo anomalie), ERROR
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    @field_validator("log_level", mode="before")
    @classmethod
    def _livello_maiuscolo(cls, valore: object) -> object:
        return valore.strip().upper() if isinstance(valore, str) else valore


# Risposta 422 di un documento con pagine scansionate: le legge il RAG (vedi sopra)
PAGINE_SCANSIONATE = "pagine_scansionate"
# Risposta 422 di `/markdown?scansioni=blocca` a un documento scansionato
DOCUMENTO_SCANSIONATO = "documento_scansionato"


class ErroreConversione(Exception):
    def __init__(self, stato: int, messaggio: str, **dettagli):
        super().__init__(messaggio)
        self.stato = stato
        self.messaggio = messaggio
        self.dettagli = dettagli  # campi in più nella risposta (codice, pagine)


def configura_logging(livello: str) -> None:
    """Stesso formato degli altri componenti (common.log)."""
    logging.basicConfig(
        level=livello, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s", force=True
    )
    logging.getLogger("werkzeug").setLevel(logging.INFO if livello == "DEBUG" else logging.WARNING)
    for nome in ("gunicorn.error", "gunicorn.access"):
        logger = logging.getLogger(nome)
        logger.handlers.clear()
        logger.propagate = True
        logger.setLevel(logging.INFO if livello == "DEBUG" else livello)


def crea_libreoffice(settings: Settings) -> LibreOffice:
    return LibreOffice(
        settings.soffice_bin,
        timeout=settings.conversione_timeout,
        parallele=settings.conversioni_parallele,
        attesa=settings.coda_timeout,
    )


def converti_in_markdown(
    contenuto: bytes,
    nome_file: str,
    *,
    libreoffice: LibreOffice,
    settings: Settings,
    tempi: Tempi | None = None,
    blocca_scansioni: bool = False,
    statistiche: Statistiche | None = None,
) -> str:
    """Testo di un documento in Markdown (pa-common): sbusta le firme .p7m. Solleva
    `OcrNonDisponibile` se ha pagine scansionate (o è un'immagine), o con `blocca_scansioni`
    `DocumentoScansionato` se è una scansione; `ConversioneNonRiuscita` o `FileNonValido`.
    `statistiche`: pagine del documento e, con `blocca_scansioni`, quelle ricercabili."""
    return in_markdown_sync(
        contenuto,
        nome_file,
        libreoffice=libreoffice,
        max_pagine=settings.max_pagine_pdf,
        tempi=tempi,
        blocca_scansioni=blocca_scansioni,
        statistiche=statistiche,
    )


def create_app(settings: Settings | None = None) -> Flask:
    if settings is None:
        settings = Settings()
        configura_logging(settings.log_level)
    libreoffice = crea_libreoffice(settings)
    # l'API aspetta al massimo DOCUMENTI_TIMEOUT (150 s): i livelli dell'estrazione dei PDF
    # restano sotto
    tempi = Tempi(
        layout_ai=settings.conversione_timeout,
        semplice=settings.conversione_timeout / 2,
        rasterizza=settings.conversione_timeout / 2,
    )

    app = Flask("documenti")
    app.config["MAX_CONTENT_LENGTH"] = (settings.upload_max_mb + 1) * 1024 * 1024

    @app.errorhandler(ErroreConversione)
    def errore_conversione(e: ErroreConversione):
        return {"detail": e.messaggio, **e.dettagli}, e.stato

    @app.errorhandler(HTTPException)
    def errore_http(e: HTTPException):
        messaggio = "File troppo grande" if e.code == 413 else e.name
        return {"detail": messaggio}, e.code

    @app.get("/health")
    def health() -> dict:
        return {
            "status": "ok",
            "libreoffice": shutil.which(settings.soffice_bin) is not None,
        }

    @app.post("/converti")
    def converti_file():
        formato = request.args.get("formato", "pdf")
        if formato not in FILTRI:
            raise ErroreConversione(HTTPStatus.UNPROCESSABLE_ENTITY, "Formato di uscita non valido")
        file = request.files.get("file")
        if file is None:
            raise ErroreConversione(HTTPStatus.UNPROCESSABLE_ENTITY, "File mancante")
        estensione = Path(file.filename or "").suffix.lower()
        if estensione not in ESTENSIONI_AMMESSE:
            log.warning("File %r rifiutato: formato non supportato", file.filename)
            raise ErroreConversione(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Formato non supportato")
        limite = settings.upload_max_mb * 1024 * 1024
        contenuto = file.read(limite + 1)
        if len(contenuto) > limite:
            log.warning("File %r rifiutato: oltre %d MB", file.filename, settings.upload_max_mb)
            raise ErroreConversione(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "File troppo grande")
        try:
            risultato = libreoffice.converti(contenuto, estensione, formato)
        except Occupato as e:
            raise ErroreConversione(HTTPStatus.SERVICE_UNAVAILABLE, str(e)) from e
        except TempoScaduto as e:
            raise ErroreConversione(HTTPStatus.GATEWAY_TIMEOUT, str(e)) from e
        except ConversioneNonRiuscita as e:
            raise ErroreConversione(HTTPStatus.UNPROCESSABLE_ENTITY, str(e)) from e
        return app.response_class(risultato, mimetype=MIME[formato])

    @app.post("/editabile")
    def editabile_file():
        """PDF in documento modificabile (DOCX o ODT) con immagini, intestazione e piè di
        pagina (editabile.py). Lo chiama il worker per lo strumento "Da PDF a documento
        modificabile"; può durare minuti. Statistiche nelle intestazioni X-Pagine...

        Campo facoltativo `trascrizioni`: JSON {"numero di pagina": "testo"} delle pagine
        scansionate, trascritte dal RAG. Se ne manca qualcuna: 422 con `codice` e `pagine`."""
        formato = request.args.get("formato", "docx")
        if formato not in ("docx", "odt"):
            raise ErroreConversione(HTTPStatus.UNPROCESSABLE_ENTITY, "Formato di uscita non valido")
        file = request.files.get("file")
        if file is None:
            raise ErroreConversione(HTTPStatus.UNPROCESSABLE_ENTITY, "File mancante")
        if Path(file.filename or "").suffix.lower() != ".pdf":
            raise ErroreConversione(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Formato non supportato: serve un PDF")
        limite = settings.upload_max_mb * 1024 * 1024
        contenuto = file.read(limite + 1)
        if len(contenuto) > limite:
            raise ErroreConversione(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "File troppo grande")
        try:
            trascrizioni = {int(n): str(t) for n, t in json.loads(request.form.get("trascrizioni") or "{}").items()}
        except (ValueError, AttributeError) as e:
            raise ErroreConversione(HTTPStatus.UNPROCESSABLE_ENTITY, "Trascrizioni non valide") from e
        statistiche = editabile.Statistiche()
        try:
            pagina = asyncio.run(editabile.pdf_in_html(
                contenuto, trascrizioni=trascrizioni, max_pagine=settings.max_pagine_pdf, timeout=settings.editabile_timeout,
                titolo=Path(file.filename or "").stem, statistiche=statistiche,
            ))  # fmt: skip
            risultato = libreoffice.converti(pagina.encode(), ".html", formato)
        except editabile.PagineDaTrascrivere as e:
            raise ErroreConversione(
                HTTPStatus.UNPROCESSABLE_ENTITY, str(e), codice=PAGINE_SCANSIONATE, pagine=e.pagine
            ) from e
        except Occupato as e:
            raise ErroreConversione(HTTPStatus.SERVICE_UNAVAILABLE, str(e)) from e
        except TempoScaduto as e:
            raise ErroreConversione(HTTPStatus.GATEWAY_TIMEOUT, str(e)) from e
        except (ConversioneNonRiuscita, FileNonValido) as e:
            raise ErroreConversione(HTTPStatus.UNPROCESSABLE_ENTITY, str(e)) from e
        log.info(
            "PDF %r convertito in %s: %d pagine (%d con OCR), %d immagini",
            file.filename, formato, statistiche.pagine, statistiche.pagine_ocr, statistiche.immagini,
        )  # fmt: skip
        risposta = app.response_class(risultato, mimetype=MIME[formato])
        risposta.headers["X-Pagine"] = str(statistiche.pagine)
        risposta.headers["X-Pagine-Ocr"] = str(statistiche.pagine_ocr)
        risposta.headers["X-Immagini"] = str(statistiche.immagini)
        return risposta

    @app.post("/markdown")
    def markdown_file():
        """Testo del documento in Markdown (usato dal modulo trasparenza). `scansioni=blocca`:
        un documento con pagine scansionate senza testo non si legge (422
        DOCUMENTO_SCANSIONATO); le pagine ricercabili si leggono e si elencano in `ricercabili`."""
        file = request.files.get("file")
        if file is None:
            raise ErroreConversione(HTTPStatus.UNPROCESSABLE_ENTITY, "File mancante")
        if Path(file.filename or "").suffix.lower() not in FORMATI_MARKDOWN | {".p7m", ".jpeg", ".tiff"}:
            raise ErroreConversione(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Formato non supportato")
        limite = settings.upload_max_mb * 1024 * 1024
        contenuto = file.read(limite + 1)
        if len(contenuto) > limite:
            raise ErroreConversione(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "File troppo grande")
        blocca = request.args.get("scansioni") == "blocca"
        statistiche = Statistiche()
        try:
            testo = converti_in_markdown(
                contenuto, file.filename or "", libreoffice=libreoffice, settings=settings, tempi=tempi,
                blocca_scansioni=blocca, statistiche=statistiche,
            )  # fmt: skip
        except DocumentoScansionato as e:
            raise ErroreConversione(
                HTTPStatus.UNPROCESSABLE_ENTITY, str(e), codice=DOCUMENTO_SCANSIONATO, pagine=e.pagine,
                ricercabili=e.ricercabili, totale=e.totale,
            ) from e  # fmt: skip
        except OcrNonDisponibile as e:  # da leggere con l'OCR del RAG
            raise ErroreConversione(HTTPStatus.UNPROCESSABLE_ENTITY, str(e), codice=PAGINE_SCANSIONATE) from e
        except Occupato as e:
            raise ErroreConversione(HTTPStatus.SERVICE_UNAVAILABLE, str(e)) from e
        except TempoScaduto as e:
            raise ErroreConversione(HTTPStatus.GATEWAY_TIMEOUT, str(e)) from e
        except (ConversioneNonRiuscita, FileNonValido) as e:
            raise ErroreConversione(HTTPStatus.UNPROCESSABLE_ENTITY, str(e)) from e
        if blocca:
            return {"markdown": testo, "ricercabili": statistiche.pagine_ricercabili, "totale": statistiche.pagine}
        return {"markdown": testo}

    log.info(
        "Servizio documenti: %s, %d conversioni parallele, timeout %d s, log %s",
        settings.soffice_bin,
        settings.conversioni_parallele,
        settings.conversione_timeout,
        settings.log_level,
    )
    return app
