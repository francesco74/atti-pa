# attiPA

Sistema integrato di supporto al **RPCT** e agli uffici degli enti locali: redazione e
controllo degli atti, trasparenza, anticorruzione, performance e un assistente basato su un
modello linguistico, pensato per girare su Kubernetes (o su un server Docker) all'interno
della rete dell'ente.

| Modulo (`enti.py moduli`) | Utenti (ruoli) | Cosa fa |
| ------------------------- | -------------- | ------- |
| **Redazione** (`redazione`) | redattori, controllori, gestori dei modelli | **Redazione**: percorso guidato in 4 fasi (intestazione, preambolo e motivazione, dispositivo, chiusura) secondo un modello di atto, riferimenti normativi presi da Normattiva e verificati alla data di adozione, controllo rapido, documento ODT/PDF/PDF-A anche con omissis. **Controllo**: controllo successivo (art. 147-bis TUEL) di singoli atti, con l'audit (verifica dei riferimenti e della loro coerenza, checklist, revisione del controllore) e il verbale in PDF, PDF/A o ODT; il sorteggio del campione avviene fuori dal programma. **Libreria normativa** e **modelli e checklist** dell'ente. Nel menu è la voce **Atti**, con una scheda per ognuna di queste parti secondo i ruoli |
| **Trasparenza** (`trasparenza`) | `TRASPARENZA` | Verifica con l'IA dei dati pubblicati in Amministrazione Trasparente (pagina web o file) secondo gli schemi ANAC, con esito di validazione e livello Open Data; schede da pubblicare compilate da un form (anche precompilato dai documenti) ed esportate in JSON, XML e CSV; procedimenti (art. 35) dal catalogo dell'ente ([progettazione/trasparenza.md](progettazione/trasparenza.md)) |
| **Anticorruzione** (`anticorruzione`) | `ANTICORRUZIONE_RPCT`, `ANTICORRUZIONE_REFERENTE` | Mappatura dei processi (attività, rischi, misure) da un catalogo condiviso, valutazione del rischio (anche con il parere dell'IA), proposte dei referenti, monitoraggio delle misure, allegati al PTPCT; mappatura e procedimenti consultabili dai cittadini ([progettazione/anticorruzione.md](progettazione/anticorruzione.md)) |
| **Performance** (`performance`) | `PERFORMANCE_AMMINISTRATORE`, `PERFORMANCE_APPROVATORE`, `PERFORMANCE_RESPONSABILE` | Obiettivi del PIAO per struttura, con azioni, misure, indicatori e avanzamento; importazione degli obiettivi dal PIAO con l'IA ([progettazione/performance.md](progettazione/performance.md)) |
| **Assistente** (`assistente`) | tutti gli utenti dell'ente | Chat con il modello linguistico per il lavoro quotidiano: scrive e rivede testi, riassume, confronta ed estrae dai documenti caricati (letti dal RAG dell'ente); un'alternativa autorizzata ai servizi esterni ([progettazione/assistente_documenti.md](progettazione/assistente_documenti.md)) |
| **Strumenti** (sempre attivi) | tutti gli utenti dell'ente | Da PDF a documento modificabile (DOCX o ODT) con immagini, intestazione e piè di pagina ([progettazione/strumenti.md](progettazione/strumenti.md)) |

Ogni utente trova nella **Home** le cose da fare nei suoi moduli; con l'anticorruzione o la
trasparenza, chi ha il ruolo `ANALISI_RICERCHE` consulta le ricerche degli utenti e dei
cittadini e i loro giudizi (**Ricerche e feedback**). L'amministratore dell'ente (`ADMIN`) ha
tutti i ruoli.

Principi:

- **Normattiva è la fonte di verità**: i testi normativi sono scaricati dalle API OpenData e
  conservati per intervallo di vigenza; ogni atto è verificato rispetto alle norme vigenti
  alla sua data di adozione.
- **LLM a scelta, on-premise per default**: con Ollama o un server compatibile OpenAI
  (vLLM, llama.cpp) nessun dato esce dall'ente. In configurazione si può scegliere un
  servizio esterno (OpenAI ChatGPT, Google Gemini, Anthropic Claude): in quel caso il testo
  degli atti, dati personali compresi, viene inviato al fornitore. Il modello valuta un
  criterio di checklist alla volta e riceve nel prompt il testo vigente delle norme: non
  cita norme a memoria.
- **L'IA propone, la persona decide**: gli esiti automatici sono proposte che il controllore
  conferma o modifica con motivazione.
- **Più enti, accesso per ente**: ogni ente (Provincia, Comune...) ha utenti, moduli attivi,
  configurazione e dati propri e si raggiunge dal suo dominio (es.
  `attipa.provincia.lucca.it`). Si accede con l'Active Directory dell'ente (LDAPS, ruoli
  dai gruppi, password mai salvata) e/o con utenti dell'applicazione. Ogni redattore vede
  solo le proprie bozze.

## Componenti

Ogni componente ha la propria cartella con il `Dockerfile`, il codice in `src/` e il
`requirements.txt` usato per costruire l'immagine (versioni fissate e testate; chi usa la
libreria comune include `../common/requirements.txt`). Le immagini si costruiscono dalla
radice del repository (`docker build -f <componente>/Dockerfile .`).

| Cartella           | In Kubernetes                | Ruolo |
| ------------------ | ---------------------------- | ----- |
| `api/`             | Deployment + Service         | API REST Flask (gunicorn) di tutti i moduli, comprese le pagine pubbliche (mappatura e procedimenti); salva i file caricati nell'archivio |
| `converter/`       | Deployment + Service interno | LibreOffice: servizio HTTP (PDF/PDF-A/DOCX, testo in Markdown, PDF in documento modificabile) e consumatore della coda di conversione degli atti in Markdown |
| `worker/`          | Deployment                   | Lavori dalle code: verifiche degli atti (riferimenti, dati personali, checklist con LLM), analisi/estrazioni della trasparenza (con Chromium per le pagine web), azioni dell'assistente e strumenti (PDF in documento modificabile, fatto dal converter) |
| `normattiva-sync/` | **CronJob** notturno         | Aggiorna i testi normativi modificati su Normattiva |
| `frontend/`        | Deployment + Service         | App Flutter Web servita da nginx |
| `common/`          | — (libreria)                 | Codice condiviso: modelli, code, archivio, client Normattiva, verifica, LLM, prompt, client del RAG; `common/trasparenza/`, `common/anticorruzione/`, `common/performance/` |
| —                  | StatefulSet                  | RabbitMQ: code tra API, converter e worker |
| —                  | StatefulSet                  | MySQL 8: database (schema e migrazioni in `deploy/k8s/sql/`, eseguiti al primo avvio) |
| `deploy/`          | —                            | Manifest Kubernetes (kustomize), installazione Docker (`deploy/docker`), enti (`enti.py`), pacchetto (`pacchetto.py`), script di manutenzione (`deploy/manutenzione/`, anche nell'immagine dell'API) |
| `pacchetto/`       | —                            | Sorgenti del pacchetto standard: modelli di atto, specificità, checklist, processi standard dell'anticorruzione (da cui si crea lo zip) |
| `manuale/`         | —                            | Manuali d'uso e d'installazione |
| `progettazione/`   | —                            | Analisi e decisioni di progetto, modulo per modulo |

Fuori da attiPA, ma collegato per ente: il progetto **RAG**, che legge i documenti
dell'assistente e le pagine scansionate (vedi "Moduli e collegamento al RAG").

```
     Ingress (attipa.provincia.lucca.it)
              /                        \
        /  frontend                /api  api ──── converter (HTTP: PDF delle bozze)
                                    │     │  \
                                    │     │   ├─ Active Directory (LDAPS)
                       archivio file┤     │   └─ RAG dell'ente (assistente) ──┐
                                    │  RabbitMQ ── conversione ──> converter (file -> Markdown)
                                    │     │   <── convertiti ────────┘        │
                                    │     └──── convertiti, verifica,         │
                                    │           trasparenza, assistente,      │
                                    │           strumenti ──> worker ── LLM   │
                                    │                           └── RAG ──────┘
                                    │                         (scansioni, assistente)
     normattiva-sync (CronJob) ──── MySQL
              └──────────── Normattiva
```

**Flusso di un controllo.** L'API salva il file originale nell'archivio (`ARCHIVIO_DIR`,
volume condiviso con il converter), registra atto e verifica nel database e pubblica un
messaggio sulla coda `conversione`; la risposta all'utente è immediata. Gli atti firmati
(`.p7m`) si sbustano al caricamento e si archivia il documento. Il converter trasforma il
file in Markdown con la libreria [pa-common](https://github.com/francesco74/pa-common),
condivisa con il RAG (ODT/DOC/DOCX dall'XML del documento, tabelle comprese; PDF con
PyMuPDF4LLM, senza intestazioni e piè di pagina ripetuti) e pubblica il risultato su
`convertiti`; il worker salva il testo ed esegue la verifica. attiPA non ha un OCR: un file
con pagine scansionate (o un'immagine) lo legge la conversione del RAG dell'ente
(`common/scansioni.py`, attesa massima `RAG_CONVERSIONE_TIMEOUT`), con l'OCR configurato nel
RAG; senza collegamento al RAG questi file vanno in errore con il motivo. Lo stesso vale per lo
strumento "Da PDF a documento modificabile" e per l'estrazione dei dati e l'importazione degli
obiettivi della trasparenza. Nell'analisi IA della trasparenza invece un documento scansionato
è una criticità bloccante: l'analisi non si fa ([progettazione/trasparenza.md](progettazione/trasparenza.md),
decisione 13). "Rianalizza" e le verifiche delle bozze passano dalla coda `verifica`. Lo stato resta nel database: se un messaggio
non parte o si perde, il worker reinvia il lavoro dopo `WORKER_REINVIO_MINUTI`.

**Strumenti** (voce del menu per tutti gli utenti, `progettazione/strumenti.md`): da PDF a
documento modificabile (DOCX o ODT) con immagini, intestazione e piè di pagina. L'API salva
il PDF nell'archivio e mette il lavoro sulla coda `strumenti`; il worker lo manda al
converter (`/editabile`) e salva il documento; lavori e file si cancellano dopo un giorno.

## Moduli e collegamento al RAG

**Moduli attivi.** Si scelgono per ente da riga di comando (`enti.py moduli`, vedi sotto):
`redazione`, `trasparenza`, `anticorruzione`, `performance`, `assistente`. Il comando
sostituisce l'elenco, quindi vanno indicati anche i moduli già attivi. Le voci del menu si
leggono all'accesso: dopo una modifica l'utente deve ricaricare la pagina. Gli Strumenti sono
sempre attivi.

**Collegamento al RAG.** L'amministratore dell'ente indica indirizzo e chiave del RAG in
Amministrazione → Collegamento al RAG; la chiave si salva cifrata con `CHIAVE_CIFRATURA` (se
cambia, le chiavi vanno reinserite). Il RAG serve a:

- l'**assistente**, per i documenti caricati nella conversazione (senza collegamento la chat
  funziona, ma non accetta documenti);
- le **pagine scansionate** e le immagini degli atti, delle norme caricate, dello strumento
  "Da PDF a documento modificabile" e delle estrazioni della trasparenza, lette con l'OCR
  configurato nel RAG.

Il modello linguistico dell'ente è quello di `LLM_*` (vedi "Scelta del modello linguistico").
Nell'analisi della trasparenza il contenuto va al modello per intero, fino a
`TRASPARENZA_MAX_CARATTERI` (400.000 predefinito, da alzare con un modello dal contesto ampio
come Gemini, da abbassare con un modello locale).

## Modelli di atto

La redazione segue un **modello** per ogni tipo di atto (`pacchetto/modelli/*.yaml`): la
determina di affidamento diretto di servizi e forniture (costruita sugli schemi ANCI), quella
di affidamento diretto di lavori, il conferimento di un incarico di patrocinio legale e la
concessione di un contributo.
Un modello contiene:

- le **domande iniziali** (importo, strumento di acquisto, PNRR...), che decidono quali
  capoversi entrano nell'atto;
- le **4 fasi** dell'atto, divise in sezioni e capoversi con il testo standard, i dati da
  compilare (`{{campo}}`), le condizioni che li attivano, l'aiuto con la base normativa;
- i **campi**, con tipo e controlli (CIG, CUP, codice fiscale e partita IVA, importi, date).

L'utente sceglie il modello con "Nuova bozza", risponde alle domande e compila una fase per
volta: può togliere o aggiungere i capoversi facoltativi e riscrivere quelli modificabili. Si
passa alla fase successiva solo con i dati obbligatori compilati. I dati che si ripetono in
ogni atto (delibere di DUP, bilancio e PEG, luogo, sezione del TAR...) li inserisce una volta
l'amministratore in **Amministrazione → Dati per gli atti**, dove si carica anche la
**carta intestata**: un ODT con i segnaposto `{{intestazione}}`, `{{preambolo}}`,
`{{dispositivo}}` e `{{chiusura}}`, uno per fase (senza, si usa un'impaginazione semplice).

**Moduli di regole.** Le specificità tecniche o normative stanno in moduli separati
(nel pacchetto: `modelli/regole/*.yaml`), uno per casistica. Ogni modulo è una delle
**caratteristiche dell'affidamento** che l'utente spunta tra le domande iniziali e, solo
quando è scelto:

- aggiunge le sue domande e i suoi campi (per il cloud: modello di servizio, classificazione
  dei dati, servizio qualificato nel Catalogo ACN, CPV);
- inietta capoversi nei **punti di innesto** del modello, distribuiti nelle 4 fasi: oggetto,
  visti, "dato atto che", clausole essenziali dell'art. 192 TUEL, garanzia, dispositivo;
- **suggerisce** risposte con la loro ragione (per il cloud: richiedere la garanzia
  definitiva), che l'utente applica con un clic.

**Checklist su tre livelli.** A ogni elemento della redazione corrisponde la sua scheda di
controllo (`pacchetto/checklist/*.json`):

| Livello | Redazione | Checklist |
|---|---|---|
| Tipologia di atto (Determinazione dirigenziale) | — | `scheda_determine.json`, generica, per ogni determina |
| Modello: affidamento diretto di servizi e forniture | `determina_affidamento_diretto.yaml` | `scheda_affidamento_diretto_sf.json` |
| Modello: affidamento diretto di lavori | `determina_affidamento_lavori.yaml` | `scheda_affidamento_lavori.json` |
| Modello: incarico di patrocinio legale | `determina_patrocinio_legale.yaml` | `scheda_patrocinio_legale.json` |
| Modello: concessione di un contributo | `determina_concessione_contributo.yaml` | `scheda_concessione_contributo.json` |
| Specificità: servizi / forniture cloud ICT | `regole/ict_cloud.yaml` | `scheda_ict_cloud.json` |
| Specificità: merceologia soggetta a CAM (servizi, forniture e lavori) | `regole/cam.yaml` | `scheda_cam.json` |
| Specificità: alta intensità di manodopera | `regole/manodopera.yaml` | `scheda_manodopera.json` |
| Specificità: utenze (energia, gas, carburanti, telefonia) | `regole/utenze.yaml` | `scheda_utenze.json` |
| Specificità: servizi di ingegneria e architettura | `regole/servizi_tecnici_sia.yaml` | `scheda_sia.json` |
| Specificità: servizi sociali e alla persona | `regole/servizi_sociali.yaml` | `scheda_servizi_sociali.json` |
| Specificità: immobile vincolato (lavori) | `regole/immobile_vincolato.yaml` | `scheda_immobile_vincolato.json` |

La verifica di una bozza applica la scheda generica, quella del modello e quelle delle
specificità scelte; il controllo di un atto caricato fa lo stesso con la tipologia, il
modello a cui l'atto corrisponde e le specificità indicate dal controllore. Gli esiti sono
raggruppati per scheda. All'importazione di un pacchetto l'app segnala le incoerenze: un modello o una
specificità senza checklist, una tipologia senza scheda generica, una checklist che rimanda
a un modello o a una specificità inesistenti. Gli stessi controlli sono nei test
(`python -m unittest discover -s common/tests -t .`), insieme a quelli del motore.

Il modello e i moduli che gli si applicano sono composti in un'unica versione: cambiare un
modulo crea una nuova versione dei modelli che lo usano.

**Il database comanda.** Modelli di atto, specificità e checklist si modificano nell'app:
l'ente ne è padrone e resta autonomo anche senza sottoscrizione. I contenuti standard che
forniamo arrivano come **pacchetto**, uno zip con il manifesto `pacchetto.yaml` e le cartelle
`modelli/` e `checklist/`. I sorgenti del pacchetto standard sono nella cartella
[`pacchetto/`](pacchetto/) del repository: non servono al sistema in funzione, servono a
produrre lo zip (`python deploy/pacchetto.py crea` → `atti-pa-modelli-<versione>.zip`), che
si consegna con l'installazione.

- **prima installazione**: il sistema parte vuoto; l'amministratore, in Amministrazione →
  Pacchetti, carica lo zip standard: tutti gli oggetti risultano nuovi e si importano;
- **aggiornamenti**: allo stesso modo si carica il nuovo pacchetto. L'app
  confronta, oggetto per oggetto, lo standard da cui deriva la versione dell'ente, la
  versione dell'ente e il nuovo standard, e propone cosa fare:

| Stato | Significato | Proposta |
|---|---|---|
| Nuovo | non presente nell'ente | aggiungere |
| Aggiornabile | l'ente non l'ha modificato, lo standard sì | aggiornare |
| Conflitto | modificato sia dall'ente sia nello standard | mantenere la versione dell'ente (oppure sostituirla) |
| Invariato / allineato | niente da fare | — |
| Disattivato | l'ente l'aveva disattivato | lasciarlo disattivato (oppure riattivarlo) |
| Rimosso | tolto dallo standard | mantenerlo (oppure disattivarlo) |

  Ogni aggiornamento crea una nuova versione; le bozze e le verifiche restano legate a
  quella usata. Le specificità si compongono nei modelli: quando ne cambia una, i modelli
  che la usano ricevono una nuova versione;
- **esportazione**: tutto ciò che è attivo nell'ente si scarica come pacchetto zip (backup,
  passaggio a un altro ente, lavoro fuori dall'app) e si reimporta allo stesso modo.

**Editor nell'app** (voce *Atti*, scheda *Modelli e checklist*; manuale d'uso completo in
[manuale/editor_modelli_e_checklist.md](manuale/editor_modelli_e_checklist.md)). Modelli,
specificità e checklist si modificano senza scrivere YAML:

- **modelli e specificità**: a sinistra la struttura (domande, fasi, sezioni, capoversi, dati,
  valori calcolati, risposte consigliate, scenari di prova), al centro l'elemento scelto, a
  destra l'anteprima dell'atto con risposte di prova. I dati si inseriscono nel testo con
  *Inserisci un dato* o digitando `@`; *Quando compare* si imposta con menu a tendina
  (domanda, condizione, valore); per una specificità si scelgono i modelli a cui si applica
  e il punto in cui inserire i testi, e l'anteprima evidenzia i capoversi aggiunti;
- **checklist**: ogni controllo ha campi separati (cosa verificare, è conforme / non
  conforme / dubbio / non si applica se, note), le norme dalla libreria e i capoversi del
  modello che lo soddisfano (*Collegato a*);
- **controllo continuo**: errori (bloccano la pubblicazione: dati o domande inesistenti,
  condizioni non valide) e avvisi (dati non usati, capoversi senza controlli, collegamenti
  rotti tra checklist e capoversi);
- **bozza e pubblicazione**: le modifiche si salvano in una bozza invisibile agli atti; la
  pubblica un amministratore e diventa la nuova versione. Si confronta con la versione
  pubblicata o con lo standard, si ripristina lo standard capoverso per capoverso, si
  consultano le versioni precedenti; *Sorgente* mostra il YAML (JSON per le checklist) per
  le modifiche avanzate;
- **proposte**: chi scrive un atto e ha riscritto un capoverso può proporlo come testo del
  modello (*Proponi come testo del modello*); chi gestisce i modelli la trova sul capoverso
  e la applica alla bozza o la respinge.

| Ruolo | Gruppo AD proposto | Cosa può fare |
|---|---|---|
| Gestore dei modelli | `ATTI-PA-Gestori-Modelli` | modifica modelli, specificità e checklist in bozza, gestisce le proposte |
| Amministratore dell'ente | `ATTI-PA-Admin` | tutto nell'ente, compresi pubblicazione, pacchetti, accesso e utenti |
| Redattore | `ATTI-PA-Redattori` | propone modifiche ai capoversi |

I gruppi si impostano per ente in Amministrazione → Accesso. Chi ha un account di dominio ma
non è in nessuno dei gruppi non entra, salvo attivare lì **Consenti l'accesso anche a chi non
è in nessun gruppo**: entra senza ruoli e usa solo gli strumenti e, se l'ente ce l'ha,
l'assistente; per escludere una persona la si disattiva nella scheda Utenti. Agli utenti dell'app i ruoli
li assegna l'amministratore dell'ente. Gli **enti** (nome, domini, moduli attivi) si
gestiscono solo da riga di comando con `deploy/enti.py`, nel container dell'API: ogni ente
nasce con l'utente `admin`, con la password iniziale `PASSWORD_INIZIALE` da cambiare al
primo accesso; se la dimentica, `enti.py reimposta CODICE` lo riporta a quella iniziale.

```bash
python enti.py elenco                                   # enti, domini, moduli, accesso
python enti.py mostra CODICE                            # dettaglio, stato di admin
python enti.py crea CODICE "Nome" DOMINIO... [--moduli redazione]
python enti.py rinomina CODICE "Nome"
python enti.py domini CODICE DOMINIO...                 # sostituisce i domini
python enti.py moduli CODICE redazione,...              # sostituisce i moduli attivi
python enti.py disattiva CODICE / attiva CODICE
python enti.py reimposta CODICE                         # admin con la password iniziale
```

Da riga di comando:

```bash
python deploy/pacchetto.py prova                 # controlla il pacchetto in pacchetto/
python deploy/pacchetto.py crea                  # crea lo zip standard da consegnare
python deploy/pacchetto.py analizza FILE.zip     # cosa cambierebbe nel database
python deploy/pacchetto.py importa FILE.zip      # importa con le azioni proposte
python deploy/pacchetto.py esporta FILE.zip      # esporta la configurazione dell'ente
```

## Prova in locale

Come in produzione: login sempre attivo e ogni ente raggiunto dal suo dominio. In locale i
domini sono del tipo `provincia.localhost`, che il browser risolve da solo.

```bash
docker compose up --build
docker compose exec api python enti.py crea provincia "Provincia di Lucca" provincia.localhost
docker compose exec api python enti.py crea comunelucca "Comune di Lucca" comunelucca.localhost
```

Poi si apre http://provincia.localhost:8080 e si accede come `admin` con la password
iniziale (`Cambiami-subito-1`, o `PASSWORD_INIZIALE` del `.env`): l'app chiede subito di
cambiarla, poi l'amministratore configura l'ente (Amministrazione). Il database si consulta
con phpMyAdmin su http://localhost:8081; per ripartire da zero: `docker compose down -v`.

Il sistema parte vuoto: per avere i modelli standard crea lo zip (`python deploy/pacchetto.py
crea`) e caricalo in Amministrazione → Pacchetti. L'LLM predefinito è Ollama sul computer
(`ollama serve`, modello `mistral-small`): con docker compose va indicato nel `.env`
`LLM_BASE_URL=http://host.docker.internal:11434/v1` (dal container `localhost` non è il
computer). Per usare un altro provider (con `LLM_BASE_URL` vuoto):

```bash
LLM_PROVIDER=anthropic LLM_API_KEY=sk-ant-... docker compose up     # Claude
LLM_PROVIDER=openai    LLM_API_KEY=sk-...     docker compose up     # ChatGPT
LLM_PROVIDER=gemini    LLM_API_KEY=...        docker compose up     # Gemini
```

## Scelta del modello linguistico

| `LLM_PROVIDER` | Dove gira | Indirizzo e modello predefiniti | Note |
|---|---|---|---|
| `ollama` (predefinito) | nell'ente | `LLM_BASE_URL` (predefinito localhost:11434), `mistral-small` | nessun dato esce |
| `openai_compatibile` | nell'ente | da indicare: `LLM_BASE_URL`, `LLM_MODEL` | vLLM, llama.cpp server... |
| `openai` | OpenAI | `api.openai.com`, `gpt-5-mini` | `LLM_API_KEY` obbligatoria |
| `gemini` | Google | endpoint compatibile OpenAI di Gemini, `gemini-2.5-flash` | `LLM_API_KEY` obbligatoria |
| `anthropic` | Anthropic | SDK ufficiale, `claude-opus-5-5` | chiave in `LLM_API_KEY` o `ANTHROPIC_API_KEY` |

`LLM_MODEL` e `LLM_BASE_URL` sostituiscono i predefiniti. Con Claude gli esiti delle
verifiche usano gli output strutturati (JSON conforme allo schema); `LLM_EFFORT` regola la
profondità del ragionamento (`medium` predefinito) e `LLM_FALLBACK=true` riprova
automaticamente su un altro modello Claude se la richiesta viene rifiutata dai filtri di
sicurezza. Con i servizi esterni l'API e il worker registrano all'avvio un avviso: il
testo degli atti esce dall'ente, va valutato con il responsabile della protezione dei dati.

**Coerenza dei riferimenti normativi.** Nelle verifiche, oltre al controllo formale delle
norme citate (esistenza, vigenza alla data dell'atto, comma e lettera), l'LLM valuta per ogni
riferimento vigente se la norma è pertinente e se i suoi presupposti (soglie, condizioni,
termini) risultano rispettati da quanto scritto nell'atto. Riceve l'atto intero, con le
citazioni marcate, e solo la parte citata della norma; i riferimenti sono inviati a gruppi
di `LLM_COERENZA_GRUPPO` (8). L'esito compare sotto ogni riferimento ed è una proposta da
confermare. Si disattiva con `LLM_COERENZA_RIFERIMENTI=false`.

**Dati personali.** I dati da valutare per la pubblicazione (nomi di persone fisiche,
codici fiscali, IBAN, salute, condizione economica, dati giudiziari, minori...) li rileva il
modello, che dal contesto distingue i privati da imprese, enti e funzionari nell'esercizio
delle funzioni. Un dato è accettato solo se il testo indicato si trova davvero nell'atto,
e ogni sua ripetizione viene oscurata; gli atti lunghi sono divisi in parti
(`LLM_MAX_CARATTERI_ATTO`). Il documento della bozza "con omissis" usa lo stesso
rilevamento: se il modello non risponde il documento non viene prodotto, mai con i dati in
chiaro. Il controllo rapido delle bozze, immediato e senza modello, non li cerca. Si
disattiva con `LLM_DATI_PERSONALI=false`.

**Obiettivi dal PIAO.** Nella performance l'approvatore può importare gli obiettivi di un anno
dal PIAO o dal Piano della performance (PDF, Word, ODT, fogli di calcolo): il worker legge il
documento a parti di circa 18.000 caratteri, sovrapposte, e il modello trascrive le schede degli
obiettivi (codice, titolo, struttura, fasi con la data di fine, indicatori con il valore
atteso). Le parti senza obiettivi non vanno al modello; dopo ogni parte il lavoro registra
l'avanzamento. Le fasi diventano azioni e il tipo degli indicatori si ricava dal valore atteso
(data, percentuale, numero; altrimenti sì/no, con un avviso); la struttura proposta è la più
simile a quella scritta nel documento. Si rivede tutto e si salvano gli obiettivi scelti, con
impegni a 0 da distribuire. Con un modello locale (Qwen 3.5 35B) una parte richiede circa un
minuto: per un PIAO completo conviene caricare solo l'allegato con le schede degli obiettivi.

**Valutazione del rischio assistita.** Nella finestra di valutazione di un rischio (mappatura e
proposte) chi valuta, dopo aver dato i suoi valori, può chiedere il parere dell'IA: il modello
propone un valore con una breve motivazione per ogni indicatore della metodologia dell'ente,
tenendo conto di processo, attività, evento, fattore abilitante e misure; probabilità, impatto
e livello si calcolano come per le valutazioni a mano (moda e matrice) e solo dopo il modello
scrive il giudizio sintetico motivato, coerente con il risultato (due chiamate, circa 15
secondi con un modello locale). Gli indicatori su cui l'IA la vede diversamente sono
evidenziati; valori e giudizio si adottano con un clic e si salvano con la valutazione
(campo "Motivazione della valutazione", migrazione `0011`).

**Modello di embedding (ricerca).** La ricerca in linguaggio naturale nella mappatura e nei
procedimenti (anche nelle pagine pubbliche) usa, oltre alle parole con radici e sinonimi, un
modello di embedding con API `/embeddings` compatibile OpenAI, configurato a parte
dall'LLM: `EMBEDDING_BASE_URL` e `EMBEDDING_MODEL` (es. vLLM con `BAAI/bge-m3`).
Senza, la ricerca funziona solo per parole. I vettori si calcolano alla prima ricerca e quando
un processo cambia, e restano nella tabella `ricerca_vettori` (si può svuotare: si
ricostruisce). Cambiando modello i vettori si ricalcolano da soli.

Lo stesso modello serve al catalogo della mappatura: la ricerca delle voci trova anche per
significato ("avvicendamento" trova "rotazione") e, prima di creare o proporre una voce nuova,
l'app mostra quelle già presenti con significato simile, per non creare doppioni; il RPCT le
vede anche nella proposta da decidere. Sono simili le voci con similarità almeno
`CATALOGO_SOGLIA_SIMILI` (0,8: con Qwen3-Embedding i doppioni veri del pacchetto stanno sopra
0,9, le voci solo affini sotto 0,75). Senza modello si confrontano le parole in comune.

I testi dei prompt inviati al modello sono file in `common/prompt/` (descritti nel
README della cartella): si modificano senza toccare il codice e valgono al riavvio. Con
`LLM_PROMPT_DIR` si indica una cartella di prompt personalizzati che sostituiscono quelli
predefiniti con lo stesso nome.

## Sviluppo

```bash
python3.12 -m venv .venv && source .venv/bin/activate      # Python delle immagini
for c in api converter normattiva-sync worker; do pip install -r $c/requirements.txt; done
pip install aiosqlite                                       # database dei test

# test (SQLite in memoria)
python -m unittest discover -s common/tests -t .            # libreria comune
for t in api/tests/test_*.py worker/tests/test_*.py converter/tests/test_*.py; do
  (cd "$(dirname "$t")" && python "$(basename "$t")") || echo "FALLITO: $t"
done
python -m compileall -q common api/src converter/src normattiva-sync/src worker/src deploy
```

La libreria [pa-common](https://github.com/francesco74/pa-common) si installa da un tag
GitHub, indicato in `common/requirements.txt` (API, worker, normattiva-sync) e in
`converter/requirements.txt`: una modifica a pa-common arriva in attiPA con un nuovo tag e i
riferimenti aggiornati in entrambi i file. La pipeline GitHub Actions esegue una parte di questi test
(vedi sotto).

Il frontend è descritto in [frontend/README.md](frontend/README.md).

## Configurazione e log

Tutti i componenti, compresa l'app web, si configurano solo con variabili d'ambiente
(ConfigMap e Secret in Kubernetes, `environment` in docker compose, `.env` in sviluppo:
vedi `.env.example` e `common/config.py`).

Il livello dei log si sceglie con `LOG_LEVEL`, uguale per tutti i servizi:

| Livello   | Cosa registra                                                                                                                                                                                             |
| --------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `DEBUG`   | diagnostica: ogni richiesta HTTP con tempi, chiamate a Normattiva, prompt e risposte dell'LLM (accorciati), bind LDAP e gruppi, passi delle verifiche, conversioni; con `LOG_SQL=true` anche le query SQL |
| `INFO`    | funzionamento normale: avvio, accessi, verifiche prese in carico e completate, aggiornamenti delle norme                                                                                                  |
| `WARNING` | solo anomalie: servizi esterni non raggiungibili, nuovi tentativi, risposte non valide del modello, errori                                                                                                |

Esempio in locale: `LOG_LEVEL=DEBUG docker compose up`.

API e servizio documenti sono applicazioni **Flask** servite da **gunicorn** (worker a
thread); processi, thread, porta e timeout si impostano con le variabili `WEB_*` (valori
predefiniti in `*/gunicorn_conf.py`). Davanti a tutto c'è l'Ingress del cluster, condiviso
con altri siti: le impostazioni di attiPA sono solo annotazioni del suo Ingress
(`deploy/k8s/ingress.yaml`) e `PROXY_HOPS=1` fa fidare l'API delle intestazioni
`X-Forwarded-*` impostate dall'Ingress. Nell'app web lo stesso valore
controlla i messaggi nella console del browser.
La pipeline GitHub Actions (`.github/workflows/ci.yml`) esegue i test, applica lo schema su
MySQL 8, crea lo zip del pacchetto standard (tra gli artefatti dell'esecuzione), compila il
frontend e costruisce tutte le immagini senza pubblicarle.

## Installazione su Kubernetes

1. Costruire e pubblicare le immagini nel registry interno
   (`registry.intranet.provincia.lucca/atti.pa`), da una macchina della rete interna dopo
   `docker login`:
   ```bash
   deploy/immagini.sh 0.1.0
   ```
   e aggiornare `newTag` in `deploy/k8s/kustomization.yaml`. GitHub Actions costruisce le
   immagini solo per controllo: non raggiunge il registry interno.
2. Il database MySQL 8 gira nel namespace (`deploy/k8s/mysql.yaml`, volume
   `rook-ceph-block`): al primo avvio crea da solo database, utente e schema
   (`deploy/k8s/sql/`).
3. Creare i segreti (vedi `deploy/k8s/secret.example.yaml`): `atti-pa-secret`,
   `mysql-secret`, `rabbitmq-secret`, `atti-pa-registry` (credenziali per scaricare le
   immagini dal registry interno) e un Secret TLS per ogni dominio (es. `attipa-tls-secret`).
   I file con i valori reali non vanno versionati (`.gitignore` esclude
   `deploy/k8s/secret.yaml` e `deploy/k8s/*-secret.yaml`).
4. Adattare `deploy/k8s/configmap.yaml` (indirizzo dell'LLM, livello dei log) e gli host
   dell'Ingress (uno per dominio di ente, con il suo certificato).
5. `kubectl apply -k deploy/k8s`
6. Creare il primo ente con i suoi domini (nasce con l'utente `admin` e la password
   `PASSWORD_INIZIALE` del secret):
   ```bash
   kubectl -n attipa exec -it deploy/api -- python enti.py crea provincialucca \
       "Provincia di Lucca" attipa.provincia.lucca.it
   ```
   Allo stesso modo gli altri enti; per ognuno servono anche il record DNS, l'host
   nell'Ingress e il certificato.
7. L'`admin` accede dal dominio dell'ente, cambia subito la password (l'app non permette
   altro finché non lo fa) e configura Active Directory e utenti (Amministrazione → Accesso,
   Utenti), poi in Amministrazione → Pacchetti carica il
   pacchetto standard `atti-pa-modelli-<versione>.zip` (creato con
   `python deploy/pacchetto.py crea`).

Le modifiche successive allo schema si distribuiscono come nuovi file in `deploy/k8s/sql/`
(`0002_...sql`), **idempotenti** (`IF NOT EXISTS`, controlli prima di ogni modifica: si possono
rieseguire senza danni), da aggiungere a `configMapGenerator` in
`deploy/k8s/kustomization.yaml`, così le nuove installazioni li eseguono al primo avvio. Su
un'installazione in uso si applicano in ordine **prima di aggiornare le immagini**, sempre con
backup prima e verifica dopo:

```bash
# 1. backup
kubectl -n attipa exec mysql-0 -- sh -c \
  'mysqldump -uatti_pa -p"$MYSQL_PASSWORD" --single-transaction --no-tablespaces atti_pa' \
  > atti_pa-$(date +%F-%H%M).sql
# 2. migrazione
kubectl -n attipa exec -i mysql-0 -- sh -c 'mysql -uatti_pa -p"$MYSQL_PASSWORD" atti_pa' \
  < deploy/k8s/sql/0002_....sql
# 3. verifica: le tabelle e le colonne nuove ci sono (es. SHOW CREATE TABLE ...)
kubectl -n attipa exec -it mysql-0 -- sh -c 'mysql -uatti_pa -p"$MYSQL_PASSWORD" atti_pa'
```

Se qualcosa va storto si ripristina il backup
(`kubectl -n attipa exec -i mysql-0 -- sh -c 'mysql …' < atti_pa-….sql`).

## Installazione su un server Docker

Per un server con solo Docker c'è `deploy/docker/`: compose di produzione con le immagini di
Docker Hub (`francesco74/atti-pa-*`), Caddy al posto dell'Ingress con i certificati Let's
Encrypt per i domini degli enti, aggiornamento notturno delle norme e backup. Guida:
`manuale/installazione_docker.md`.

## Fonte dei dati normativi

Dati: Normattiva (https://www.normattiva.it), Istituto Poligrafico e Zecca dello Stato,
licenza CC BY 4.0.

### Regolamenti interni e altre norme non presenti su Normattiva

Dalla Libreria, scheda **Regolamenti e altre norme**, si caricano i regolamenti dell'ente,
le leggi regionali e ogni altra norma citata negli atti che Normattiva non contiene
(PDF, ODT, DOCX o DOC). Per ciascuna si indicano il nome con cui la si cita
("Regolamento di contabilità") e gli altri modi in cui compare negli atti
("deliberazione C.C. n. 12/2018"...).

1. Il file va nell'archivio e il converter lo trasforma in testo, come gli atti da
   controllare; il sistema lo divide in articoli, commi e lettere ("Art. N", "1.", "a)").
2. Si rivede la divisione, si corregge il testo se serve e si **conferma**: da quel
   momento le verifiche lo usano come le norme di Normattiva (esistenza dell'articolo, del
   comma e della lettera, coerenza con l'atto, checklist).
3. Dopo una modifica del regolamento si carica il **nuovo testo** con la data da cui è in
   vigore: il precedente vale fino al giorno prima, così ogni atto è verificato sul testo
   vigente alla sua data di adozione. Una norma abrogata si segna con la data di
   abrogazione.

Negli atti le citazioni sono riconosciute dai nomi indicati; se c'è un modello linguistico,
questo cerca anche le citazioni scritte in altre forme (una chiamata per verifica, solo se
ci sono norme inserite manualmente; `LLM_RICONOSCIMENTO_NORME_MANUALI=false` la disattiva).
Una citazione proposta dal modello è accettata solo se il testo si trova davvero nell'atto
ed è segnalata come da verificare. Inserire e modificare le norme è riservato a
controllori e amministratori. Tabelle: `norme_atti` (fonte `MANUALE`) e `norme_testi_caricati` in `deploy/k8s/sql/0001_schema.sql`.

## Licenza

Copyright (C) 2026 Francesco Bertozzi <info@bertozzifrancesco.it>.

attiPA è software libero: si può ridistribuire e modificare secondo i termini della
**GNU Affero General Public License** pubblicata dalla Free Software Foundation, versione 3
o (a scelta) successiva ([`LICENSE`](LICENSE), identificativo SPDX `AGPL-3.0-or-later`).
La licenza vale per tutto il codice, comprese le versioni precedenti all'aggiunta del file
`LICENSE`.
È distribuito nella speranza che sia utile, ma **senza alcuna garanzia**, nemmeno implicita
di commerciabilità o di idoneità a uno scopo particolare.

In particolare, chi offre attiPA modificato come servizio in rete (es. ad altri enti) deve
rendere disponibile agli utenti il codice sorgente delle modifiche (art. 13 della licenza).
Termini aggiuntivi (sezione 7 della licenza, file [`NOTICE`](NOTICE)): va conservata
l'attribuzione all'autore e le versioni modificate vanno indicate come tali.

- I contenuti di `pacchetto/` (modelli di atto, regole, checklist) sono distribuiti con
  licenza **CC BY 4.0** ([`pacchetto/LICENSE.md`](pacchetto/LICENSE.md)).
- I testi normativi provengono da Normattiva, con licenza CC BY 4.0 (sezione "Fonte dei dati
  normativi").
- Le dipendenze mantengono le proprie licenze. Tra queste PyMuPDF e PyMuPDF4LLM (conversione
  dei PDF nel converter) sono AGPL-3.0: anche per questo attiPA usa la stessa licenza.
