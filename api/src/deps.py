"""Risorse condivise, sessione del database e autenticazione delle viste Flask."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from functools import wraps
from http import HTTPStatus
from typing import Any

from flask import current_app, g, request
from pa_common import ingresso
from pa_common.errori import FileNonValido
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from auth.ldap import LdapAuthenticator
from auth.token import COOKIE, decodifica_token
from web import ErroreApi
from common import archivio
from common.posta import invia as invia_email
from common.config import Settings
from common.models import AuditLog, Ente, EnteDominio, Modulo, Ruolo, User

log = logging.getLogger("atti_api.auth")


@dataclass
class Risorse:
    """Oggetti creati all'avvio e condivisi da tutte le richieste (`app.state`)."""

    settings: Settings
    authenticator: type[LdapAuthenticator]  # costruito con la configurazione AD dell'ente
    engine: AsyncEngine | None = None
    sessionmaker: async_sessionmaker[AsyncSession] | None = None
    normattiva: Any = None
    llm: Any = None
    documenti: Any = None
    coda: Any = None  # common.coda.Coda
    rag_http: Any = None  # httpx.AsyncClient per le API del RAG degli enti
    embedding: Any = None  # common.embedding.ClientEmbedding, None = ricerca solo lessicale
    posta_invio: Any = invia_email  # invio immediato (prova della posta); sostituibile nei test


def risorse() -> Risorse:
    return current_app.state


async def notifica(coda: str, dati: dict) -> None:
    """Pubblica un messaggio dopo il commit; se RabbitMQ non risponde lo stato resta nel
    database e il worker reinvierà il lavoro (WORKER_REINVIO_MINUTI)."""
    try:
        await risorse().coda.pubblica(coda, dati)
    except Exception as e:  # noqa: BLE001 - qualunque errore di rete o del broker
        logging.getLogger("atti_api.coda").warning(
            "Invio sulla coda %s non riuscito, verrà reinviato: %s", coda, e
        )


MIME_ATTI = {
    ".pdf": "application/pdf",
    ".odt": "application/vnd.oasis.opendocument.text",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".doc": "application/msword",
}


async def archivia_caricato(file) -> tuple[str, str, archivio.FileArchiviato]:
    """Salva nell'archivio un atto caricato (PDF, ODT, DOCX, DOC, anche firmati .p7m):
    nome, MIME, archiviato. Le firme si sbustano e si archivia il documento; il contenuto deve
    corrispondere all'estensione (pa_common.ingresso)."""
    nome = file.filename or "documento"
    estensione = ingresso.estensione(nome)
    if estensione not in MIME_ATTI and estensione != ".p7m":
        raise ErroreApi(
            HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Formato non supportato: PDF, ODT, DOCX o DOC, anche firmati (.p7m)"
        )
    limite = impostazioni().upload_max_mb * 1024 * 1024
    contenuto = file.read(limite + 1)
    if len(contenuto) > limite:
        raise ErroreApi(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "File troppo grande")
    try:
        f = await asyncio.to_thread(ingresso.verifica, contenuto, nome, set(MIME_ATTI))
    except FileNonValido as e:
        raise ErroreApi(HTTPStatus.UNPROCESSABLE_ENTITY, str(e)) from e
    archiviato = await asyncio.to_thread(
        archivio.salva, impostazioni().archivio_dir, f.contenuto, f.nome
    )
    return f.nome, MIME_ATTI[f.estensione], archiviato


def impostazioni() -> Settings:
    return risorse().settings


def db() -> AsyncSession:
    """Sessione del database della richiesta, chiusa a fine richiesta."""
    if "db" not in g:
        g.db = risorse().sessionmaker()
    return g.db


async def chiudi_db(_errore: BaseException | None = None) -> None:
    sessione = g.pop("db", None)
    if sessione is not None:
        await sessione.close()


_NON_AUTENTICATO = ErroreApi(
    HTTPStatus.UNAUTHORIZED, "Autenticazione richiesta", headers={"WWW-Authenticate": "Bearer"}
)


def _token_richiesta() -> str | None:
    intestazione = request.headers.get("Authorization", "")
    if intestazione.lower().startswith("bearer "):
        return intestazione[7:].strip()
    return request.cookies.get(COOKIE)


def dominio_richiesta() -> str:
    """Host della richiesta senza porta (dopo X-Forwarded-Host dell'Ingress)."""
    return request.host.split(":")[0].strip().lower()


async def ente_richiesta() -> Ente | None:
    """Ente del dominio della richiesta (None se il dominio non è registrato o l'ente è
    disattivato). Serve prima dell'accesso: pagina di login, configurazione pubblica. Dopo
    l'accesso i dati si filtrano per l'ente scritto nel token."""
    if "ente_dominio" in g:
        return g.ente_dominio
    sessione = db()
    ente = None
    dominio = await sessione.get(EnteDominio, dominio_richiesta())
    if dominio is not None:
        ente = await sessione.get(Ente, dominio.ente_id)
    if ente is not None and not ente.attivo:
        ente = None
    g.ente_dominio = ente
    return ente


async def utente_corrente() -> User:
    """Utente della sessione; imposta g.ente (l'ente su cui lavora la richiesta)."""
    settings = impostazioni()
    sessione = db()
    token = _token_richiesta()
    if not token:
        log.debug("%s: nessun token (cookie o Authorization)", request.path)
        raise _NON_AUTENTICATO
    payload = decodifica_token(token, settings)
    if not payload:
        log.debug("%s: token non valido o scaduto", request.path)
        raise _NON_AUTENTICATO
    user = await sessione.get(User, payload["sub"])
    if user is None or not user.attivo or payload.get("tv", 0) != (user.token_version or 0):
        log.debug("%s: utente %s inesistente, disattivato o sessione revocata", request.path, payload["sub"])
        raise _NON_AUTENTICATO
    ente_dominio = await ente_richiesta()
    # il token vale solo sul dominio del suo ente: un Host falsificato non apre altri enti
    if ente_dominio is None or user.ente_id != ente_dominio.id or payload.get("ente") != user.ente_id:
        log.debug("%s: utente %s fuori dal dominio del suo ente", request.path, user.username)
        raise _NON_AUTENTICATO
    g.ente = ente_dominio
    return user


def utente() -> User:
    """Utente autenticato della richiesta (impostato da `autenticato`)."""
    return g.utente


def ente() -> Ente:
    """Ente su cui lavora la richiesta autenticata."""
    if g.get("ente") is None:
        raise ErroreApi(HTTPStatus.NOT_FOUND, "Nessun ente per questo dominio")
    return g.ente


def ente_id() -> str:
    return ente().id


# viste ammesse finché l'utente non ha cambiato la password iniziale
_CON_PASSWORD_DA_CAMBIARE = {"auth.me", "auth.cambia_password"}


# moduli per tutti gli utenti dell'ente, anche senza ruoli (ConfigLdap.senza_gruppi)
_MODULI_PER_TUTTI = {Modulo.ASSISTENTE}


def autenticato(*ruoli: str, modulo: str | None = Modulo.REDAZIONE):
    """Decoratore: richiede un utente autenticato, se indicati uno dei ruoli (ADMIN è sempre
    ammesso) e il modulo abilitato per l'ente. Chi non ha nessun ruolo usa solo ciò che non
    dipende da un modulo (es. gli strumenti) e i moduli per tutti. Con la password da cambiare l'utente può solo
    leggere i propri dati e cambiarla."""

    def decoratore(vista):
        @wraps(vista)
        async def protetta(*args, **kwargs):
            user = await utente_corrente()
            if user.cambio_password and request.endpoint not in _CON_PASSWORD_DA_CAMBIARE:
                raise ErroreApi(HTTPStatus.FORBIDDEN, "Cambia la password prima di continuare")
            if ruoli and not user.ha_ruolo(Ruolo.ADMIN, *ruoli):
                log.debug("Utente %s senza i ruoli richiesti %s", user.username, ruoli)
                raise ErroreApi(HTTPStatus.FORBIDDEN, "Operazione non consentita")
            if modulo is not None:
                if not user.ruoli and modulo not in _MODULI_PER_TUTTI:
                    log.debug("Utente %s senza ruoli: modulo %s non consentito", user.username, modulo)
                    raise ErroreApi(HTTPStatus.FORBIDDEN, "Operazione non consentita")
                if not ente().modulo_attivo(modulo):
                    raise ErroreApi(HTTPStatus.FORBIDDEN, "Modulo non abilitato per l'ente")
            g.utente = user
            return await vista(*args, **kwargs)

        return protetta

    return decoratore


solo_admin = autenticato(Ruolo.ADMIN)
redattore = autenticato(Ruolo.REDATTORE)
controllore = autenticato(Ruolo.CONTROLLORE)
gestore_modelli = autenticato(Ruolo.GESTORE_MODELLI)
# amministrazione dell'ente (utenti, accessi, dati): non dipende dai moduli
amministratore_ente = autenticato(Ruolo.ADMIN, modulo=None)


def audit(
    sessione: AsyncSession,
    user: User | None,
    entita: str,
    entita_id: str,
    azione: str,
    dettaglio: dict | None = None,
) -> None:
    sessione.add(
        AuditLog(
            ente_id=g.ente.id if g.get("ente") is not None else (user.ente_id if user else None),
            user_id=user.id if user else None,
            entita=entita,
            entita_id=str(entita_id),
            azione=azione,
            dettaglio=dettaglio,
        )
    )
