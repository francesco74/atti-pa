"""Richieste HTTP in uscita del modulo trasparenza, protette da SSRF: solo http/https verso
indirizzi pubblici, ogni redirect verificato, IP effettivamente contattato controllato
(difesa dal DNS rebinding), dimensione massima. Impediscono di usare il worker per
raggiungere la rete interna (database, servizi del cluster, metadata del cloud).
Su httpx asincrono.

TLS come un browser, senza rinunciare alla verifica: i siti delle PA hanno spesso server
configurati male (es. Gazzetta Amministrativa). Il certificato intermedio che il server non
manda si recupera dall'indirizzo "CA Issuers" del certificato, come fanno i browser, e lo
scambio di chiavi RSA è ammesso dopo ECDHE al posto di DHE, che quei server offrono con chiavi
troppo corte.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
import ssl
import warnings
from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import urljoin, urlparse

import certifi
import httpx
from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding, pkcs7
from cryptography.x509.oid import AuthorityInformationAccessOID, ExtensionOID

log = logging.getLogger("common.trasparenza.rete")

MAX_BYTE = 25 * 1024 * 1024
MAX_REDIRECT = 5
INTESTAZIONI = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/125.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "it-IT,it;q=0.9,en;q=0.8",
}


class UrlNonConsentito(ValueError):
    """URL con schema non ammesso, verso un indirizzo non pubblico, o risorsa troppo grande."""


class TlsNonValido(UrlNonConsentito):
    """Sito con un certificato o una configurazione TLS che non si possono verificare."""


# ECDHE prima di tutto (e TLS 1.3, che ha i suoi cifrari), poi RSA con AES-GCM; niente DHE
CIFRARI = "@SECLEVEL=2:ECDHE+AESGCM:ECDHE+CHACHA20:ECDHE+AES:RSA+AESGCM:!aNULL:!eNULL:!MD5:!DSS:!PSK:!SHA1:!AESCCM"
MAX_INTERMEDI = 200  # intermedi recuperati tenuti in memoria
MAX_BYTE_CERTIFICATO = 64 * 1024

_contesto: ssl.SSLContext | None = None
_intermedi: set[bytes] = set()  # DER degli intermedi già aggiunti al contesto


def _nuovo_contesto(cafile: str | None = None, cadata: bytes | None = None) -> ssl.SSLContext:
    contesto = ssl.create_default_context(cafile=cafile, cadata=cadata)
    contesto.set_ciphers(CIFRARI)
    # un intermedio recuperato non diventa un'ancora di fiducia: la catena deve arrivare a una
    # radice (Python 3.13 attiva PARTIAL_CHAIN nel contesto di base)
    contesto.verify_flags &= ~getattr(ssl, "VERIFY_X509_PARTIAL_CHAIN", 0)
    return contesto


def contesto_tls() -> ssl.SSLContext:
    """Contesto TLS dei client della trasparenza: radici di certifi, verifica sempre attiva,
    intermedi recuperati aggiunti man mano."""
    global _contesto
    if _contesto is None:
        _contesto = _nuovo_contesto(cafile=certifi.where())
    return _contesto


def nuovo_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(verify=contesto_tls())


def _manca_intermedio(e: BaseException) -> bool:
    """Verifica fallita perché manca l'emittente nella catena mandata dal server."""
    while e is not None:
        if isinstance(e, ssl.SSLCertVerificationError):
            # 2: unable to get issuer certificate; 20: unable to get local issuer certificate;
            # 21: unable to verify the first certificate
            return e.verify_code in (2, 20, 21)
        e = e.__cause__ or e.__context__
    return False


def _errore_tls(e: BaseException) -> bool:
    while e is not None:
        if isinstance(e, ssl.SSLError):
            return True
        e = e.__cause__ or e.__context__
    return False


async def _certificato_server(host: str, porta: int, timeout: float) -> x509.Certificate:
    """Certificato del server, letto senza verificarlo (serve solo l'indirizzo del suo emittente)."""
    contesto = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    contesto.check_hostname = False
    contesto.verify_mode = ssl.CERT_NONE
    contesto.set_ciphers(CIFRARI)
    _, writer = await asyncio.wait_for(
        asyncio.open_connection(host, porta, ssl=contesto, server_hostname=host), timeout
    )
    try:
        ip = writer.get_extra_info("peername")[0]
        if not _ip_pubblico(ip):
            raise UrlNonConsentito(f"Connessione a un indirizzo non pubblico: {ip}")
        der = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
    finally:
        writer.close()
    return x509.load_der_x509_certificate(der)


def _indirizzi_emittente(certificato: x509.Certificate) -> list[str]:
    try:
        aia = certificato.extensions.get_extension_for_oid(ExtensionOID.AUTHORITY_INFORMATION_ACCESS).value
    except x509.ExtensionNotFound:
        return []
    return [
        d.access_location.value
        for d in aia
        if d.access_method == AuthorityInformationAccessOID.CA_ISSUERS
        and isinstance(d.access_location, x509.UniformResourceIdentifier)
    ]


def _certificati(dati: bytes) -> list[x509.Certificate]:
    """Certificati di un file .crt/.cer (DER o PEM) o .p7c (PKCS#7)."""
    for leggi in (
        lambda d: [x509.load_der_x509_certificate(d)],
        lambda d: [x509.load_pem_x509_certificate(d)],
        pkcs7.load_der_pkcs7_certificates,
        pkcs7.load_pem_pkcs7_certificates,
    ):
        try:
            return list(leggi(dati))
        except ValueError:
            continue
    return []


def _ca_intermedia(c: x509.Certificate) -> bool:
    try:
        vincoli = c.extensions.get_extension_for_oid(ExtensionOID.BASIC_CONSTRAINTS).value
    except x509.ExtensionNotFound:
        return False
    # un certificato autofirmato sarebbe una radice: le radici sono solo quelle di certifi
    return vincoli.ca and c.subject != c.issuer


def _soggetti(contesto: ssl.SSLContext) -> set[x509.Name]:
    """Soggetti dei certificati del contesto (radici e intermedi già aggiunti)."""
    with warnings.catch_warnings():
        # qualche radice di certifi ha un numero di serie non conforme alla RFC 5280
        warnings.simplefilter("ignore")
        return {x509.load_der_x509_certificate(d).subject for d in contesto.get_ca_certs(binary_form=True)}


MAX_LIVELLI = 3  # intermedi recuperati uno sopra l'altro, prima di arrivare a una radice


async def _emittente(
    client: httpx.AsyncClient, certificato: x509.Certificate, timeout: float
) -> x509.Certificate | None:
    """Emittente di `certificato` scaricato dal suo indirizzo "CA Issuers", se è una CA intermedia."""
    for indirizzo in _indirizzi_emittente(certificato)[:2]:
        try:
            r = await scarica(
                client, indirizzo, timeout=timeout, max_byte=MAX_BYTE_CERTIFICATO, recupera_intermedi=False
            )
        except (httpx.HTTPError, UrlNonConsentito) as e:
            log.warning("Intermedio %s non scaricato: %s", indirizzo, e)
            continue
        if r.stato != 200:
            continue
        for c in _certificati(r.contenuto):
            if c.subject == certificato.issuer and _ca_intermedia(c):
                return c
    return None


async def _recupera_intermedio(client: httpx.AsyncClient, url: str, timeout: float) -> bool:
    """Scarica gli emittenti mancanti del certificato del server di `url`, risalendo finché
    l'emittente è una radice del contesto, e li aggiunge al contesto TLS. False se non c'è
    niente di nuovo da aggiungere."""
    parsed = urlparse(url)
    certificato = await _certificato_server(parsed.hostname, parsed.port or 443, timeout)
    contesto = contesto_tls()
    noti = _soggetti(contesto)
    aggiunto = False
    for _ in range(MAX_LIVELLI):
        if certificato.issuer in noti:
            break
        c = await _emittente(client, certificato, timeout)
        if c is None:
            break
        der = c.public_bytes(Encoding.DER)
        if der not in _intermedi:
            if len(_intermedi) >= MAX_INTERMEDI:
                log.warning("Troppi intermedi recuperati: %s non aggiunto", c.subject.rfc4514_string())
                break
            contesto.load_verify_locations(cadata=der)
            _intermedi.add(der)
            aggiunto = True
            log.info("Intermedio recuperato per %s: %s", parsed.hostname, c.subject.rfc4514_string())
        noti.add(c.subject)
        certificato = c
    return aggiunto


def _ip_pubblico(ip: str) -> bool:
    indirizzo = ipaddress.ip_address(ip)
    if isinstance(indirizzo, ipaddress.IPv6Address) and indirizzo.ipv4_mapped:
        indirizzo = indirizzo.ipv4_mapped
    return indirizzo.is_global and not indirizzo.is_multicast


@lru_cache(maxsize=512)
def _host_pubblico(host: str, porta: int) -> bool:
    try:
        risultati = socket.getaddrinfo(host, porta, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        return False
    indirizzi = {r[4][0] for r in risultati}
    return bool(indirizzi) and all(_ip_pubblico(ip) for ip in indirizzi)


def verifica_url(url: str) -> str:
    """Solleva UrlNonConsentito se l'URL non è http/https o se l'host risolve (anche solo
    in parte) su indirizzi privati, di loopback, link-local... Bloccante (risoluzione DNS)."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise UrlNonConsentito(f"Schema non ammesso: {parsed.scheme or 'assente'}")
    if not parsed.hostname:
        raise UrlNonConsentito("URL senza host")
    porta = parsed.port or (443 if parsed.scheme == "https" else 80)
    if not _host_pubblico(parsed.hostname.lower(), porta):
        raise UrlNonConsentito(f"Host non consentito: {parsed.hostname}")
    return url


def url_consentito(url: str) -> bool:
    try:
        verifica_url(url)
        return True
    except UrlNonConsentito:
        return False


@dataclass
class Scaricato:
    url: str  # dopo i redirect
    stato: int
    tipo: str  # Content-Type senza parametri
    contenuto: bytes
    disposizione: str = ""  # Content-Disposition (nome del file scaricato)


def _ip_connesso(risposta: httpx.Response) -> str | None:
    flusso = risposta.extensions.get("network_stream")
    try:
        return flusso.get_extra_info("server_addr")[0] if flusso else None
    except Exception:  # noqa: BLE001 - informazione non disponibile
        return None


async def scarica(
    client: httpx.AsyncClient,
    url: str,
    *,
    timeout: float = 15,
    max_byte: int = MAX_BYTE,
    recupera_intermedi: bool = True,
) -> Scaricato:
    """GET con la protezione SSRF; i redirect si seguono a mano, verificandoli uno per uno.
    Se il server non manda il certificato intermedio lo si recupera e si ritenta (una volta per
    richiesta); gli altri errori TLS diventano TlsNonValido."""
    attuale = url
    redirect = 0
    while True:
        try:
            r = await _get(client, attuale, timeout, max_byte)
        except httpx.ConnectError as e:
            if not _errore_tls(e):
                raise
            if recupera_intermedi and _manca_intermedio(e):
                recupera_intermedi = False
                try:
                    if await _recupera_intermedio(client, attuale, timeout):
                        continue
                except (OSError, asyncio.TimeoutError, ssl.SSLError, ValueError) as errore:
                    log.warning("Intermedio per %s non recuperato: %s", attuale, errore)
            host = urlparse(attuale).hostname
            log.warning("TLS non valido per %s: %s", attuale, e)
            raise TlsNonValido(
                f"Il sito {host} ha un certificato o una configurazione TLS che non si possono verificare ({e})"
            ) from e
        if isinstance(r, Scaricato):
            return r
        redirect += 1
        if redirect > MAX_REDIRECT:
            raise UrlNonConsentito("Troppi redirect")
        attuale = r


async def _get(client: httpx.AsyncClient, attuale: str, timeout: float, max_byte: int) -> Scaricato | str:
    """Una sola GET con i controlli SSRF: la risorsa, o l'indirizzo a cui rimanda il redirect."""
    await asyncio.to_thread(verifica_url, attuale)
    async with client.stream(
        "GET", attuale, headers=INTESTAZIONI, timeout=timeout, follow_redirects=False
    ) as risposta:
        ip = _ip_connesso(risposta)
        if ip and not _ip_pubblico(ip):
            raise UrlNonConsentito(f"Connessione a un indirizzo non pubblico: {ip}")
        if risposta.is_redirect:
            return urljoin(attuale, risposta.headers.get("Location", ""))
        lunghezza = risposta.headers.get("Content-Length", "")
        if lunghezza.isdigit() and int(lunghezza) > max_byte:
            raise UrlNonConsentito(f"Risorsa troppo grande ({lunghezza} byte)")
        contenuto = bytearray()
        async for blocco in risposta.aiter_bytes():
            contenuto.extend(blocco)
            if len(contenuto) > max_byte:
                raise UrlNonConsentito(f"Risorsa oltre il limite di {max_byte} byte")
        tipo = risposta.headers.get("Content-Type", "").split(";")[0].strip().lower()
        disposizione = risposta.headers.get("Content-Disposition", "")
        return Scaricato(attuale, risposta.status_code, tipo, bytes(contenuto), disposizione)
