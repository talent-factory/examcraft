# Caricamento e gestione documenti

![Gestione documenti](../screenshots/documents/documents-overview.png)

## Formati file supportati

| Formato | Estensione | Max. Dimensione | Particolarità |
|---------|-----------|-----------------|---------------|
| PDF | `.pdf` | 50 MB | Tabelle, formule, immagini |
| Word | `.doc`, `.docx` | 25 MB | Formattazione mantenuta |
| Markdown | `.md` | 10 MB | Blocchi di codice, LaTeX |
| Testo | `.txt` | 5 MB | Plain Text |

## Caricamento documenti

### 1. Apertura della scheda "Carica documenti"

Fate clic sulla scheda **Carica documenti** nella navigazione.

### 2. Selezione file

Avete due opzioni:

- **Drag & Drop**: Trascinatei file nell'area di caricamento
- **Browser file**: Fate clic su **Seleziona file**

### 3. Monitoraggio del progresso di caricamento

Durante il caricamento vedete:

- Nome e dimensione del file
- Barra di avanzamento (0–100%)
- Stato: "In elaborazione..." poi "Elaborato"

### 4. Attesa elaborazione

Dopo il caricamento i documenti vengono automaticamente:

1. Estratto il testo
2. Diviso in chunk semantici
3. Indicizzato nel database vettoriale
4. Preparato per la ricerca RAG

| Tipo documento | Tempo di elaborazione tipico |
|---|---|
| PDF (10 pagine) | ~30 secondi |
| Word (20 pagine) | ~45 secondi |
| Markdown (5 pagine) | ~15 secondi |

!!! tip "Migliori pratiche per i caricamenti"
    - Utilizzate nomi di file chiari (ad es. `Algoritmi_Capitolo_3.pdf`)
    - I documenti strutturati con intestazioni generano risultati migliori
    - Caricate documenti correlati insieme in batch

!!! warning "Evitare"
    - PDF acquisiti senza OCR
    - File protetti da password
    - File più grandi di 50 MB
    - Duplicati

## Importare da un repository Git

Sotto l'area di caricamento trovi il blocco **Importa da repository Git**. Permette di prendere materiale didattico e codice di esempio da un repository GitHub pubblico, senza scaricare i file uno per uno.

### Procedura

1. Inserisci l'URL del repository, ad es. `https://github.com/proprietario/repository`, e clicca su **Verifica**.
2. ExamCraft legge l'elenco dei file del repository. Documenti e codice sorgente sono preselezionati; puoi deselezionare singoli file o usare **Seleziona tutto** / **Deseleziona tutto**.
3. Scegli la **visibilità** (privata, team o istituzione), come per un caricamento.
4. Clicca su **Importa i file selezionati**. L'importazione viene eseguita in background; una barra di avanzamento mostra quanti file sono stati elaborati. I file non riusciti sono elencati con il motivo, gli altri vengono comunque importati.
5. Ogni file compare come normale documento nella libreria e può essere usato per la generazione di domande come un documento caricato.

### Tipi di file supportati

| Tipo | Estensioni |
|----|-------------|
| Documenti | `.pdf`, `.doc`, `.docx`, `.txt`, `.md` |
| Codice sorgente | `.py`, `.java`, `.kt`, `.js`, `.jsx`, `.ts`, `.tsx`, `.c`, `.h`, `.cpp`, `.hpp`, `.cs`, `.go`, `.rs`, `.rb`, `.php`, `.sql`, `.sh`, `.html`, `.css`, `.json`, `.yml`, `.yaml`, `.toml` |
| Notebook | `.ipynb` (celle di codice e markdown) |

I collegamenti simbolici e i sottomoduli vengono ignorati.

### Limiti

| Limite | Valore predefinito |
|----|-------|
| File nel repository | 2000 (i repository più grandi non possono essere verificati) |
| Dimensione di un file | 10 MB (i file più grandi non sono selezionabili) |
| Dimensione del repository | 100 MB |
| Limite di tempo per la lettura | 60 secondi |

Sono valori predefiniti e possono essere modificati dalla tua amministrazione.

!!! info "Da sapere"
    - Sono supportati solo repository **pubblici** su `github.com`. Repository privati e altri fornitori non sono possibili.
    - L'importazione è un'**istantanea unica**: dopo l'importazione ExamCraft mostra branch e commit. Le modifiche successive nel repository non vengono riprese automaticamente; reimporta i file se necessario.
    - L'origine (repository, commit, percorso del file) è mostrata nell'elenco dei documenti e nel riferimento alla fonte delle domande.
    - Quando **elimini** un documento importato, viene rimosso anche il suo percorso file dalla cronologia di importazione (non mentre l'importazione è ancora in corso; la voce del registro di audit rimane).
    - Prima dell'importazione verifica di poter usare i contenuti (licenza del repository).

## Libreria documenti

La libreria documenti mostra tutti i documenti caricati in un elenco ordinato con nome file, data di caricamento, dimensione file, numero di pagine e stato di elaborazione.

### Ricerca documenti

Inserite parole chiave nel campo di ricerca. I risultati vengono filtrati in tempo reale (nome file, tag, contenuto).

**Filtri:**

- Tutti i formati
- Solo PDF
- Solo Word
- Solo Markdown

### Selezione documenti per esami

1. Attivate le caselle di controllo accanto ai documenti desiderati
2. Fate clic su **Crea esame da selezione**
3. Verrete reindirizzati al creator esame RAG

### Eliminazione documenti

1. Fate clic sull'icona Elimina
2. Confermate la richiesta di sicurezza
3. Il documento viene rimosso dalla libreria e dal database vettoriale

!!! warning "Attenzione"
    I documenti eliminati non possono essere ripristinati.

## Anteprima del documento

Fate clic sul nome di un documento nella libreria per aprire la finestra di dialogo di anteprima. È composta da tre schede:

| Scheda | Contenuto |
|--------|-----------|
| **Metadati** | Nome file, data di caricamento, dimensione file, stato di elaborazione, tag |
| **Originale** (predefinita) | Il documento originale in base al tipo: PDF direttamente nel browser, Markdown ed esportazioni chat come testo formattato, testo normale in monospace |
| **Frammenti** | Chunk di elaborazione interni per la diagnosi tecnica |

![Anteprima documento — Scheda Metadati](../screenshots/documents/documents-preview-dialog.png)

![Anteprima documento — Scheda Originale (PDF)](../screenshots/documents/documents-preview-original-pdf.png)

![Anteprima documento — Scheda Originale (Markdown)](../screenshots/documents/documents-preview-original-md.png)

### Stati di errore

| Errore | Causa | Soluzione |
|--------|-------|-----------|
| Errore di rete | Interruzione della connessione | Ricaricare la pagina |
| 403 Forbidden | Nessun accesso a questo documento | Contattare l'amministratore |
| 404 Not Found | Il documento è stato eliminato | Rimuovere dalla libreria |
| 429 Too Many Requests | Limite di frequenza raggiunto | Attendere un momento e riprovare |
| 500 Server Error | Errore interno | Contattare l'amministratore |

## Passaggi successivi

Dopo il caricamento potete iniziare immediatamente la generazione di domande:

- **[Generare domande da documenti (RAG)](rag-exam.md)**: Utilizzate i vostri documenti
  come fonte di conoscenza per domande d'esame basate su IA.
- **[Revisionare domande (Review Queue)](review-queue.md)**: Verificate e approvate
  le domande generate prima del loro utilizzo.
- **[Chat Documento](chatbot.md)**: Ponete domande dirette ai vostri documenti
  (Funzione Premium).
