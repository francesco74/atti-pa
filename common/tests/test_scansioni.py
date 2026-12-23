"""Pagine scansionate lette dal RAG dell'ente (common/scansioni.py): testo pagina per pagina,
busta di firma tolta prima di mandarlo, RAG non collegato, conversione non riuscita, RAG non
raggiungibile (si riprova) e documenti della trasparenza letti dal converter o, se
scansionati, dal RAG.
    python -m unittest common.tests.test_scansioni
"""

from __future__ import annotations

import asyncio
import unittest

from common import scansioni
from common.documenti import PAGINE_SCANSIONATE, DocumentiError
from common.rag import RagError

PDF = b"%PDF-1.4\n%prova\n"


class RagFinto:
    def __init__(self, *stati, errore: RagError | None = None):
        self.stati = list(stati)  # risposte di GET /convert/<id>, in ordine
        self.errore = errore
        self.inviati: list[tuple[bytes, str]] = []

    async def avvia_conversione(self, contenuto, nome, formato="markdown"):
        if self.errore:
            raise self.errore
        self.inviati.append((contenuto, nome))
        return "a" * 32

    async def conversione(self, job_id):
        return self.stati.pop(0)


class ConverterFinto:
    def __init__(self, scansionato: bool):
        self.scansionato = scansionato

    async def markdown(self, contenuto, nome_file):
        if self.scansionato:
            raise DocumentiError("1 pagine su 1 sono scansionate", 422, PAGINE_SCANSIONATE)
        return "testo dal converter"


def esegui(coroutine):
    return asyncio.run(coroutine)


class Scansioni(unittest.TestCase):
    def setUp(self):
        self.intervallo, scansioni.INTERVALLO = scansioni.INTERVALLO, 0.0

    def tearDown(self):
        scansioni.INTERVALLO = self.intervallo

    def test_pagine_dal_rag(self):
        rag = RagFinto({"status": "queued"}, {"status": "running"},
                       {"status": "completed", "content": "uno\n\n---\n\ndue", "pages": ["uno", "due"]})  # fmt: skip
        self.assertEqual(esegui(scansioni.pagine_dal_rag(rag, PDF, "atto.pdf", timeout=60)), ["uno", "due"])
        self.assertEqual(rag.inviati, [(PDF, "atto.pdf")])
        # RAG che non restituisce ancora le pagine: il testo intero come unica pagina
        rag = RagFinto({"status": "completed", "content": "tutto"})
        self.assertEqual(esegui(scansioni.testo_dal_rag(rag, PDF, "atto.pdf", timeout=60)), "tutto\n")

    def test_busta_di_firma_tolta(self):
        from asn1crypto import cms

        busta = cms.ContentInfo({
            "content_type": "signed_data",
            "content": cms.SignedData({
                "version": "v1", "digest_algorithms": [], "certificates": [], "signer_infos": [],
                "encap_content_info": {"content_type": "data", "content": PDF},
            }),
        }).dump()  # fmt: skip
        rag = RagFinto({"status": "completed", "content": "x", "pages": ["x"]})
        esegui(scansioni.pagine_dal_rag(rag, busta, "atto.pdf.p7m", timeout=60))
        self.assertEqual(rag.inviati, [(PDF, "atto.pdf")])

    def test_errori(self):
        with self.assertRaises(scansioni.ScansioneNonLetta) as e:
            esegui(scansioni.pagine_dal_rag(None, PDF, "atto.pdf", timeout=60))
        self.assertIn("collegamento al RAG", str(e.exception))
        self.assertFalse(e.exception.temporaneo)
        with self.assertRaises(scansioni.ScansioneNonLetta) as e:
            esegui(scansioni.pagine_dal_rag(RagFinto({"status": "failed", "error": "OCR rifiutato"}), PDF, "atto.pdf",
                                            timeout=60))  # fmt: skip
        self.assertIn("OCR rifiutato", str(e.exception))
        self.assertFalse(e.exception.temporaneo)
        with self.assertRaises(scansioni.ScansioneNonLetta) as e:
            esegui(scansioni.pagine_dal_rag(RagFinto(errore=RagError("RAG non raggiungibile")), PDF, "atto.pdf", timeout=60))
        self.assertTrue(e.exception.temporaneo)
        with self.assertRaises(scansioni.ScansioneNonLetta) as e:
            esegui(scansioni.pagine_dal_rag(RagFinto({"status": "running"}), PDF, "atto.pdf", timeout=0))
        self.assertTrue(e.exception.temporaneo)  # oltre l'attesa massima
        with self.assertRaises(scansioni.ScansioneNonLetta) as e:  # formato che il RAG non legge
            esegui(scansioni.pagine_dal_rag(RagFinto(), b"Nome;Cognome\n", "elenco.csv", timeout=60))
        self.assertIn(".csv", str(e.exception))

    def test_documenti_della_trasparenza(self):
        rag = RagFinto({"status": "completed", "content": "dal RAG", "pages": ["dal RAG"]})
        self.assertEqual(esegui(scansioni.DocumentiConRag(ConverterFinto(False), rag, 60).markdown(PDF, "a.pdf")),
                         "testo dal converter")  # fmt: skip
        self.assertEqual(rag.inviati, [])
        self.assertEqual(esegui(scansioni.DocumentiConRag(ConverterFinto(True), rag, 60).markdown(PDF, "a.pdf")),
                         "dal RAG\n")  # fmt: skip
        with self.assertRaisesRegex(ValueError, "a.pdf: .*collegamento al RAG"):  # definitivo per il lavoro
            esegui(scansioni.DocumentiConRag(ConverterFinto(True), None, 60).markdown(PDF, "a.pdf"))


if __name__ == "__main__":
    unittest.main()
