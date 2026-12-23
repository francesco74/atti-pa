# Modulo Trasparenza — analisi di PApuntozeroIA e piano di integrazione

Stato: **backend e app fatti** (passi 1-4); la migrazione dei dati si fa a mano (§3). Decisioni al §5. Fonte: `private_zone/PApuntozeroIA`
(commit `ed245a5`, 20/10/2026).

## 1. Cosa fa oggi

PApuntozeroIA aiuta l'ente a pubblicare e verificare i dati di **Amministrazione Trasparente**
secondo gli schemi ANAC (delibere 495/2024, 481/2025, 497/2025). L'app ha tre schede.

| Scheda | Funzione | Endpoint |
|---|---|---|
| **Analisi IA** | verifica con l'LLM una pagina pubblicata (URL) o uno o più file (PDF, DOC/DOCX/ODT, XLS/XLSX/ODS, CSV, XML, JSON) rispetto a uno schema o a un suo controllo; produce un report HTML con analisi, livello Open Data, **esito di validazione** (Pubblicabile / Pubblicabile provvisoriamente / Non pubblicabile) e tabella dei rilievi | `POST /ai_analyze` |
| **Generatore** | form guidato costruito dallo schema (parametri, sezioni, campi, elenchi, condizioni di visibilità); validazione dei dati sul server; genera il documento HTML da pubblicare. Il form si può **precompilare** estraendo i dati da una pagina o da documenti con l'LLM (risposta JSON con struttura imposta, normalizzata nei formati dello schema) | `GET /schemi`, `POST /doc_create`, `POST /estrai_dati` |
| **Risultato** | editor HTML (html_editor_enhanced) del report o del documento; salvataggio nell'archivio personale; **verbale di validazione** (modello fisso + documenti scelti); esportazione PDF (LibreOffice) e DOCX (pandoc, con `custom-reference.docx`) | `POST /save_document`, `GET /load_documents`, `POST /load_document`, `POST /delete_document`, `POST /crea_verbale`, `POST /html2pdf`, `POST /html2docx` |

Inoltre: `POST /auth`, `POST /change_password`, `GET /status`.

### Componenti del backend (≈ 3.700 righe Python)

- `app.py` (2.100): endpoint, scraping, chiamate a Gemini, conversioni, archivio documenti.
- `schema_registry.py` (1.070): modello pydantic degli schemi YAML, validazione dei dati,
  generazione del documento HTML e dei **prompt** di audit (anche per sezione).
- `estrazione.py` (360): estrazione strutturata per precompilare il form.
- `security.py` (225): sanificazione HTML (nh3), protezione SSRF (`get_sicuro`, `verifica_url`),
  percorsi sicuri.
- `schemi/ART_*.yaml`: **19 schemi** (artt. 4-bis, 12, 13, 14, 15, 15-bis, 15-ter, 20, 23,
  26-27, 29, 31, 32, 33, 35, 36, 39, 41, 42).
- `templates/SCHEMA`, `templates/VERBALEDIVALIDAZIONE`: HTML con segnaposto `_xxx_`.

### Frontend (≈ 7.100 righe Dart)

Login, tre schede, form dinamico dagli schemi (`schema_form.dart`, 1.000 righe), editor dei
risultati (`result_tab.dart`, 1.580 righe), selettore dello schema, precompilazione da fonte.

### Database

| Tabella | Contenuto |
|---|---|
| `offices` | ente: `name`, `description` (usata nei prompt come nome del cliente), `logo` (percorso di un'immagine in `static/sc`), `authority_features` (caratteristiche dell'amministrazione, testo libero per i prompt) |
| `users` | `username` (unico globale), `password_hash` bcrypt, `description`, `office_id` |
| `user_documents` | documenti salvati, **privati dell'utente**: `description`, `html_content`, `esito`, `dati_schema` (JSON del form, per rigenerare) |

### Uso dell'LLM

Solo Gemini, con l'SDK `google.generativeai` (deprecato). Usa due funzioni specifiche di Gemini:
1. **PDF inviati come file** (multimodale, `upload_file`): il modello legge il PDF con
   l'impaginazione, anche se è una scansione;
2. **output JSON con schema imposto** (`response_schema`) per l'estrazione.

Le chiamate sono **sincrone** nella richiesta HTTP (anche minuti).

## 2. Come entra in atti-pa

Stesso backend (API Flask), stessa app Flutter, stesso database e stessa installazione: il
modulo si chiama `trasparenza` e si attiva per ente con `enti.py moduli CODICE ...,trasparenza`.

| Aspetto | PApuntozeroIA | Nel sistema integrato |
|---|---|---|
| Enti | `offices` | `enti`: il nome dall'ente; logo e caratteristiche dell'amministrazione nei **dati dell'ente** (Amministrazione → Dati dell'ente), usati da tutti i moduli |
| Utenti | locali bcrypt, username unico globale | `users` dell'ente (locali o AD); gli hash bcrypt sono già accettati e rigenerati al login |
| Accesso | JWT in localStorage | cookie HttpOnly, ente dal dominio, ruoli |
| Rotte | `/ai_analyze`, `/doc_create`... | `/api/v1/trasparenza/...`, solo con il modulo attivo |
| Codice | `app.py` unico | `moduli/trasparenza/` (vedi §4): schemi, registro, estrazione, prompt, viste |
| LLM | SDK Gemini | client LLM comune (`common/llm`), quindi qualunque provider configurato |
| Conversioni | `soffice` e `pandoc` nel container dell'API | servizio `converter` già esistente (LibreOffice), con in più HTML → PDF/DOCX |
| Lavori lunghi | sincroni | **in coda** (RabbitMQ) come le verifiche degli atti: l'app crea il lavoro e lo segue nella scheda "Analisi avviate", senza bloccare la pagina |
| Report dell'analisi | HTML completo scritto dal modello | il modello risponde con un **JSON** (analisi, rilievi, esiti) e il report HTML lo compone il server: meno token generati, badge e tabella sempre uguali |
| Scraping | `requests` + Playwright nel container dell'API | nel **worker**, che ha il browser; l'immagine dell'API resta leggera |
| Sicurezza | `security.py` | ripreso così com'è (nh3, SSRF) |
| Editor dei risultati | `html_editor_enhanced` (Summernote in un iframe `srcdoc` con script inline) | Summernote servito come pagina statica (`frontend/src/web/editor`), in un iframe della stessa origine con una CSP propria senza script inline; l'app gli parla con `postMessage`. Così la CSP dell'app resta senza `'unsafe-inline'` |
| Documenti salvati | `user_documents` | `trasparenza_documenti` con `ente_id` |

### Tabelle nuove (`deploy/k8s/sql/0002_trasparenza.sql`)

- `trasparenza_documenti`: `id`, `ente_id`, `utente_id`, `tipo` (ANALISI / SCHEDA / VERBALE),
  `schema_id`, `descrizione`, `html`, `esito`, `dati_schema` (JSON), date.
- `trasparenza_lavori`: analisi ed estrazioni in coda (`tipo`, `stato`, richiesta, risultato,
  errore, durata), come `verifiche` per gli atti.
- File caricati per un'analisi: nell'archivio comune (`archivio_dir`), cancellati a lavoro finito.

### Endpoint nuovi

| Metodo e percorso | Sostituisce |
|---|---|
| `GET /api/v1/trasparenza/schemi` | `/schemi` |
| `POST /api/v1/trasparenza/schede` (genera dal form) | `/doc_create` |
| `POST /api/v1/trasparenza/analisi` (URL o file) → lavoro | `/ai_analyze` |
| `POST /api/v1/trasparenza/estrazioni` (URL o file) → lavoro | `/estrai_dati` |
| `GET /api/v1/trasparenza/lavori/<id>` | — (stato e risultato) |
| `GET /api/v1/trasparenza/lavori`, `DELETE /api/v1/trasparenza/lavori/<id>` | — (analisi avviate degli ultimi 30 giorni, scheda "Analisi avviate"; si toglie un lavoro concluso o si annulla uno in coda) |
| `GET/POST/PUT/DELETE /api/v1/trasparenza/documenti[/<id>]` | `load_documents`, `load_document`, `save_document`, `delete_document` |
| `POST /api/v1/trasparenza/verbale` | `/crea_verbale` |
| `GET/PUT/DELETE /api/v1/trasparenza/modello-verbale`, `POST …/modello-verbale/importa` (amministratore) | — (modello del verbale proprio dell'ente: importato da Word/ODT con il converter, ritoccato nell'editor; segnaposto `_logo_`, `_ente_`, `_data_`, `_documenti_`; senza, il predefinito) |
| `POST /api/v1/trasparenza/esporta?formato=pdf\|docx` | `/html2pdf`, `/html2docx` |
| `POST /api/v1/trasparenza/schede/esporta?formato=json\|xml\|csv` (dati del form della scheda) | — |

`/auth`, `/change_password` e `/status` sono già nel nucleo.

## 3. Migrazione dei dati di produzione

Manuale, senza procedura automatica: corrispondenze e differenze da gestire (id, tipologia
dell'ente nelle caratteristiche, utenti, tipo dei documenti, logo nei documenti) sono in
[migrazione_trasparenza.md](migrazione_trasparenza.md).

## 4. Organizzazione del codice

Con il secondo modulo si separa il nucleo dai moduli (passo a sé, senza cambiare funzioni):

```
nucleo/            (oggi common/ e la parte comune di api/src)
  modelli enti/utenti, accesso, LLM, documenti, coda, archivio, audit
moduli/
  redazione/       redazione e controllo degli atti (oggi il resto di atti-pa)
  trasparenza/
    schemi/ART_*.yaml   registro.py   estrazione.py   sicurezza.py   prompt/
    viste.py (blueprint)   lavori.py (worker)   modelli.py (ORM)
api/               avvio Flask: registra i blueprint dei moduli
worker/            un solo worker per le code di tutti i moduli (con Playwright)
frontend/src/lib/moduli/trasparenza/   pagine dell'app
```

## 5. Decisioni

1. **Ruoli**: nuovo ruolo `TRASPARENZA` (analisi, schede, verbali); ADMIN può tutto.
2. **Documenti salvati**: privati dell'utente; l'amministratore dell'ente li vede tutti.
3. **Schemi ANAC**: catalogo unico nel codice del modulo, uguale per tutti gli enti (le linee
   guida sono nazionali), aggiornato con le versioni; le specificità dell'ente passano dalle
   "caratteristiche dell'amministrazione".
4. **PDF all'LLM**: i file vanno all'LLM come testo estratto dal converter: funziona con tutti
   i provider. Le scansioni le legge l'OCR del RAG dell'ente (`common/scansioni.py`); nell'analisi
   sono anche una criticità bloccante sul formato (decisione 13).
5. **Output JSON con schema imposto**: aggiunto al client LLM comune per i provider che lo
   supportano; per gli altri JSON libero, validato.
6. **Playwright**: resta, nel worker.
7. **DOCX**: con LibreOffice del converter al posto di pandoc; da verificare la resa delle
   tabelle.
8. **Formati letti** (10/11/2026): oltre a PDF, documenti d'ufficio, fogli di calcolo e CSV,
   anche XML e JSON, passati all'LLM come testo compattato (XML senza spazi tra i tag, JSON
   senza indentazione); l'XML non si interpreta, quindi niente entità esterne.
9. **Documenti collegati alla pagina** (10/11/2026): con "Analizza anche i documenti
   collegati" si leggono i link a tutti i formati ammessi, non solo ai PDF, e quelli da
   download senza estensione (attributo `download` o indirizzo con download/allegato/
   attachment/scarica/getfile, fuori dalla navigazione): il formato si ricava dal
   `Content-Disposition` o dal `Content-Type`, e se il link porta a una pagina si ignora.
   Il numero si sceglie come per i link: 5 predefiniti, al massimo 10 (`max_documenti`); i
   tentativi sono limitati al doppio. I documenti che non si leggono (errore di scaricamento,
   nessun testo, conversione non riuscita) sono elencati nel report dell'analisi ("Documenti
   collegati non letti") e negli avvisi dell'estrazione, non solo nel log.
10. **Dati delle schede in formato aperto** (10/11/2026): JSON, XML e CSV si generano dai dati
    del form (`dati_schema`), non dall'HTML: le modifiche fatte nell'editor non ci sono, e il
    menu lo dice. Chiavi = id dei campi dello schema, etichette nel dizionario `campi`; date in
    ISO 8601, importi e numeri come numeri; campi vuoti a null (assenti in XML), campi
    nascosti dalle condizioni assenti. Il CSV ha un elemento per riga con le etichette come
    intestazioni, virgola come separatore e BOM UTF-8 (Excel); gli elenchi annidati stanno in
    una cella ("Etichetta: valore; …", elementi separati da " | "). Solo per i documenti
    generati dal form (le schede), non per analisi e verbali (`common/trasparenza/esportazione.py`).
11. **Art. 14 per dirigenti ed EQ** (19/11/2026, delibera ANAC 442/2026): per i dirigenti
    non di vertice (diversi da quelli dell'art. 19, co. 3 e 4, d.lgs. 165/2001) e per le EQ con
    deleghe o funzioni dirigenziali non sono più sospese le lett. da a) a e) dell'art. 14,
    co. 1 (atto di nomina e durata, CV, compensi, viaggi e missioni, altre cariche, altri
    incarichi): nello schema `ART_14` diventano campi obbligatori e nei controlli dell'analisi
    IA la loro assenza è un rilievo. Resta sospesa la lett. f) (dichiarazioni patrimoniali e
    reddituali), dovuta solo da politici, amministrazione e dirigenti di vertice; resta
    sospeso anche il CV delle EQ senza deleghe, di cui la delibera non parla.
12. **Niente schema sanitario** (19/11/2026): tolto lo schema dell'art. 41 (Servizio
    sanitario nazionale), perché il sistema non gestisce gli enti sanitari (né
    nell'anticorruzione, né negli atti, né nella performance). Restano 18 schemi.
13. **Scansioni: criticità bloccante sul formato** (26/11/2026, rivista il 23/12/2026): nell'analisi
    IA un documento scansionato, anche solo in parte (caricato o collegato alla pagina), non è
    accessibile (L. 4/2004) né in formato aperto e riutilizzabile (art. 7 d.lgs. 33/2013), quindi
    va ripubblicato nativo. Il contenuto però si analizza lo stesso, perché l'ente può decidere di
    pubblicare comunque e darne conto nel verbale di validazione: il testo lo legge l'OCR del RAG
    dell'ente e il report ha in testa un riquadro fisso (scritto dal sistema, non dal modello)
    con i documenti, le pagine scansionate, la norma, il rimedio e l'avviso di verificare
    sull'originale cifre, importi e date; in tabella c'è il rilievo "Formato dei documenti
    (scansioni)" con esito Negativo. L'esito di validazione non va oltre **"Pubblicabile
    provvisoriamente"** (difformità lieve: si pubblica in attesa del documento nativo) e quello
    globale oltre "Parzialmente conforme"; esiti peggiori del modello restano. Al modello si dice
    quali documenti vengono dall'OCR, di non ripetere la criticità e di dare "Non valutabile" ai
    dati che non si leggono con certezza. Senza RAG collegato, o se l'OCR non legge un documento,
    l'analisi non si fa: il messaggio elenca i documenti scansionati non letti, le pagine e il
    motivo. Una pagina è una scansione se ha meno di 50 caratteri ed è coperta per almeno metà
    da un'immagine che non si ripete in altre pagine (pa-common, `blocca_scansioni` del
    converter): non lo sono l'ultima pagina con la sola firma, le pagine bianche, i disegni
    vettoriali né la carta intestata come sfondo. Le pagine **ricercabili** (scansione con il
    testo dell'OCR incorporato: testo in buona parte invisibile sopra un'immagine che copre la
    pagina, pa-common 0.1.3) sono scansioni anche loro: stessa criticità e stesso tetto
    all'esito. La qualità di quel testo non si giudica in modo affidabile (le parti stampate di
    solito si leggono, quelle scritte a mano, come nomi, date e firme, no), quindi con il RAG
    si usa il suo OCR; senza RAG, se le scansioni sono tutte ricercabili, si analizza il testo
    incorporato e il report lo dice. Estrazione dei dati e importazione degli obiettivi leggono
    le scansioni con l'OCR del RAG, senza criticità.
14. **Fogli di calcolo** (26/11/2026): i fogli nascosti non si leggono (tabelle di appoggio,
    copie dei file collegati, che possono essere molto più grandi del foglio visibile) e sono
    elencati in fondo al testo; nell'ODS i numeri si annotano con il formato solo se il valore
    visualizzato è diverso da quello memorizzato. Il contenuto va al modello per intero: un
    campione non darebbe un audit completo. Il limite è `TRASPARENZA_MAX_CARATTERI` (400.000
    predefinito, da alzare con un modello dal contesto ampio come Gemini); oltre, l'analisi non
    si fa e il messaggio dice righe e caratteri del foglio.
15. **Siti con TLS configurato male** (23/12/2026, es. Gazzetta Amministrativa): le pagine si
    scaricano come farebbe un browser, senza spegnere la verifica (`common/trasparenza/rete.py`).
    Se il server non manda il certificato intermedio, lo si scarica dall'indirizzo "CA Issuers"
    del certificato (fino a tre livelli, con i controlli SSRF) e lo si aggiunge al contesto. Un
    intermedio non è mai un'ancora di fiducia: la catena deve arrivare a una radice di certifi, e
    le CA autofirmate si scartano. Lo scambio di chiavi RSA è ammesso dopo ECDHE, al posto di
    DHE, che quei server offrono con chiavi troppo corte. Gli altri errori TLS (certificato
    scaduto, autofirmato, nome sbagliato) sono un errore definitivo con un messaggio chiaro.

## Procedimenti (07/11/2026, catalogo condiviso dal 09/11/2026)

La scheda Art. 35 (sezione Procedimenti) si può compilare importando i procedimenti dell'ente
(`GET /api/v1/trasparenza/procedimenti-mappatura`, pulsante "Importa dai procedimenti
dell'ente"): gli elementi arrivano già nel formato dello schema, con i recapiti degli uffici
presi dalle strutture organizzative, e restano modificabili; la compilazione da zero resta
possibile. Vedi `anticorruzione.md`, decisione 20.

I procedimenti sono un catalogo condiviso con l'anticorruzione (`common/procedimenti.py`,
`anticorruzione.md` decisione 26). Scheda **Procedimenti** del modulo: con la sola trasparenza
l'operatore li crea, modifica (dati generali e art. 35), importa dal sito o da documenti ed
elimina; con l'anticorruzione attiva si gestiscono nella mappatura, con l'iter del RPCT, e qui si
consultano. In entrambi i casi c'è l'interruttore della pagina pubblica dei procedimenti.
API: `procedimenti` (+ `/<id>`), `procedimenti/importazioni` (+ `/<id>`),
`procedimenti/pubblicazione` (GET con `con_iter`, PUT).

