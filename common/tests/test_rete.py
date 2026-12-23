"""Richieste HTTP della trasparenza verso server TLS configurati male: intermedio mancante
recuperato dall'indirizzo "CA Issuers" del certificato, come fanno i browser, senza fidarsi di
una catena che non arriva a una radice.

Server locali (TLS e HTTP su 127.0.0.1) con una CA di prova; i controlli SSRF sugli indirizzi
locali sono disattivati solo qui.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import http.server
import ssl
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import AuthorityInformationAccessOID, NameOID

from common.trasparenza import rete


def _nome(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _certificato(cn, chiave, emittente=None, chiave_emittente=None, *, ca, aia=None, host=None):
    adesso = dt.datetime.now(dt.timezone.utc)
    b = (
        x509.CertificateBuilder()
        .subject_name(_nome(cn))
        .issuer_name(emittente.subject if emittente else _nome(cn))
        .public_key(chiave.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(adesso - dt.timedelta(days=1))
        .not_valid_after(adesso + dt.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        # identificativi delle chiavi: la verifica stretta di Python 3.13 li richiede
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(chiave.public_key()), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key((chiave_emittente or chiave).public_key()),
            critical=False,
        )
    )
    if ca:
        b = b.add_extension(
            x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True
        )
    if aia:
        b = b.add_extension(
            x509.AuthorityInformationAccess(
                [x509.AccessDescription(AuthorityInformationAccessOID.CA_ISSUERS, x509.UniformResourceIdentifier(aia))]
            ),
            critical=False,
        )
    if host:
        b = b.add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
    return b.sign(chiave_emittente or chiave, hashes.SHA256())


def _chiave():
    return ec.generate_private_key(ec.SECP256R1())


def _der(c: x509.Certificate) -> bytes:
    return c.public_bytes(serialization.Encoding.DER)


class _Servizio:
    """Server su 127.0.0.1 in un thread: HTTP semplice o TLS con il solo certificato foglia."""

    def __init__(self, risposte: dict[str, bytes], tls: tuple | None = None):
        class Gestore(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - nome imposto da http.server
                corpo = risposte.get(self.path)
                self.send_response(200 if corpo is not None else 404)
                self.send_header("Content-Type", "text/html" if self.path == "/" else "application/pkix-cert")
                self.end_headers()
                self.wfile.write(corpo or b"")

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Gestore)
        if tls:
            certificato, chiave = tls
            cartella = Path(tempfile.mkdtemp())
            (cartella / "c.pem").write_bytes(certificato.public_bytes(serialization.Encoding.PEM))
            (cartella / "k.pem").write_bytes(
                chiave.private_bytes(
                    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
                )
            )
            contesto = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            contesto.load_cert_chain(cartella / "c.pem", cartella / "k.pem")
            self.server.socket = contesto.wrap_socket(self.server.socket, server_side=True)
        self.porta = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def chiudi(self):
        self.server.shutdown()
        self.server.server_close()


class IntermedioMancante(unittest.TestCase):
    def setUp(self):
        # niente controlli SSRF sugli indirizzi locali dei server di prova
        for nome in ("_ip_pubblico", "_host_pubblico"):
            p = mock.patch.object(rete, nome, return_value=True)
            p.start()
            self.addCleanup(p.stop)
        self.k_radice, self.k_intermedia, self.k_foglia = _chiave(), _chiave(), _chiave()
        self.radice = _certificato("Radice di prova", self.k_radice, ca=True)
        self.intermedia = _certificato("Intermedia di prova", self.k_intermedia, self.radice, self.k_radice, ca=True)
        # contesto con la sola radice di prova e nessun intermedio già recuperato
        for nome, valore in (("_contesto", rete._nuovo_contesto(cadata=_der(self.radice))), ("_intermedi", set())):
            p = mock.patch.object(rete, nome, valore)
            p.start()
            self.addCleanup(p.stop)

    def _servizi(self, intermedio: bytes | None, emittente=None, chiave_emittente=None):
        aia = _Servizio({"/ca.crt": intermedio} if intermedio else {})
        self.addCleanup(aia.chiudi)
        foglia = _certificato(
            "localhost", self.k_foglia, emittente or self.intermedia, chiave_emittente or self.k_intermedia,
            ca=False, aia=f"http://127.0.0.1:{aia.porta}/ca.crt", host="localhost",
        )  # fmt: skip
        sito = _Servizio({"/": b"<html><body>Amministrazione trasparente</body></html>"}, tls=(foglia, self.k_foglia))
        self.addCleanup(sito.chiudi)
        return f"https://localhost:{sito.porta}/"

    def _scarica(self, url: str) -> rete.Scaricato:
        async def esegui():
            async with rete.nuovo_client() as client:
                return await rete.scarica(client, url, timeout=5)

        return asyncio.run(esegui())

    def test_intermedio_recuperato_dal_certificato(self):
        url = self._servizi(_der(self.intermedia))
        r = self._scarica(url)
        self.assertEqual((r.stato, r.contenuto), (200, b"<html><body>Amministrazione trasparente</body></html>"))
        self.assertEqual(rete._intermedi, {_der(self.intermedia)})
        # la seconda volta l'intermedio è già nel contesto
        self.assertEqual(self._scarica(url).stato, 200)

    def test_intermedio_in_pem(self):
        url = self._servizi(self.intermedia.public_bytes(serialization.Encoding.PEM))
        self.assertEqual(self._scarica(url).stato, 200)

    def test_intermedio_non_scaricabile(self):
        url = self._servizi(None)
        with self.assertRaises(rete.TlsNonValido) as e:
            self._scarica(url)
        self.assertIn("localhost", str(e.exception))
        self.assertIsInstance(e.exception, rete.UrlNonConsentito)  # errore definitivo per il worker

    def test_catena_che_non_arriva_a_una_radice(self):
        # intermedia firmata da una radice estranea: recuperarla non la rende fidata
        k_estranea, k_falsa = _chiave(), _chiave()
        estranea = _certificato("Radice estranea", k_estranea, ca=True)
        falsa = _certificato("Intermedia di prova", k_falsa, estranea, k_estranea, ca=True)
        url = self._servizi(_der(falsa), emittente=falsa, chiave_emittente=k_falsa)
        with self.assertRaises(rete.TlsNonValido):
            self._scarica(url)

    def test_ca_autofirmata_non_accettata(self):
        # una CA autofirmata nell'indirizzo "CA Issuers" sarebbe una radice nuova: si scarta
        k_auto = _chiave()
        auto = _certificato("Intermedia di prova", k_auto, ca=True)
        url = self._servizi(_der(auto), emittente=auto, chiave_emittente=k_auto)
        with self.assertRaises(rete.TlsNonValido):
            self._scarica(url)
        self.assertEqual(rete._intermedi, set())


class Cifrari(unittest.TestCase):
    def test_niente_dhe_e_rsa_dopo_ecdhe(self):
        nomi = [c["name"] for c in rete.contesto_tls().get_ciphers()]
        self.assertFalse([n for n in nomi if n.startswith("DHE-")])
        self.assertIn("AES256-GCM-SHA384", nomi)  # scambio RSA, per i server che hanno solo quello
        tls12 = [n for n in nomi if not n.startswith("TLS_")]
        self.assertLess(tls12.index("ECDHE-RSA-AES128-GCM-SHA256"), tls12.index("AES128-GCM-SHA256"))
        self.assertEqual(rete.contesto_tls().verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(rete.contesto_tls().check_hostname)


if __name__ == "__main__":
    unittest.main()
