# Classi e studenti

!!! note "Nota sul tier"
    Le classi, le statistiche di andamento degli studenti e le valutazioni trasversali agli esami sono funzionalità Enterprise. In tutti i tier, tuttavia, gli studenti vengono creati automaticamente durante l'importazione dei risultati o aggiunti a mano e possono essere consultati.

Con le classi è possibile raggruppare gli studenti e ottenere una panoramica dello sviluppo delle loro prestazioni attraverso più esami. Route: `/auswertungen/klassen`, `/auswertungen/klassen/:classId`, `/auswertungen/studierende`, `/auswertungen/studierende/:studentId`.

![Classi — Panoramica](../screenshots/klassen/klassen-liste.png)

## Creare una classe

1. Navigare a **Valutazioni → Classi**
2. Fare clic su **Crea classe**
3. Assegnare un nome (ad es. "Informatica B 2026")
4. Facoltativo: inserire descrizione e anno scolastico
5. **Salva** — la classe è ora vuota

## Assegnare studenti

Selezionare la classe nell'elenco e fare clic su **Assegna studenti**. Nella finestra di dialogo è possibile aggiungere singoli studenti tramite ricerca oppure importare tutti i candidati di un esame importato.

!!! tip "Assegnazione automatica durante l'importazione da file"
    Se l'export JSON di Moodle contiene un campo `klasse` o `class` per gli studenti, questi vengono assegnati automaticamente alla classe corrispondente — senza passaggio manuale. Le classi che non esistono ancora vengono create automaticamente.

## Dettaglio della classe e andamento

![Classi — Dettaglio con grafici di andamento](../screenshots/klassen/klassen-detail.png)

Nel dettaglio della classe sono visibili tutti gli esami sostenuti finora:

| Vista | Contenuto |
|-------|-----------|
| Grafico di andamento | Valore medio per esame in ordine cronologico |
| Elenco esami | Tutti gli esami con data, media e tasso di superamento |
| Elenco membri | Tutti gli studenti con il loro ultimo risultato |

## Panoramica studenti

![Studenti — Elenco dati anagrafici](../screenshots/klassen/studierende-liste.png)

Navigare a **Valutazioni → Studenti** per una panoramica istituzionale di tutti i candidati con nome, e-mail, classe/i e data dell'ultimo esame.

### Aggiungere uno studente a mano

Con **Aggiungi studente** si crea una persona senza importazione dei risultati. Lo stesso modulo è disponibile nella finestra di creazione di una valutazione di portfolio quando la ricerca non trova nessuno; la nuova persona risulta poi selezionata. Lì è sufficiente l'autorizzazione a gestire le valutazioni di portfolio.

- **Identificativo esterno** (obbligatorio): esattamente il valore fornito dall'importazione dei risultati, cioè l'indirizzo e-mail per l'importazione da file o l'ID utente Moodle per il collegamento diretto a Moodle. Maiuscole e minuscole contano. Se il valore corrisponde, un'importazione successiva usa la voce esistente; altrimenti ne crea una seconda.
- **Nome** (facoltativo): se manca, viene completato da un'importazione successiva, purché questa fornisca un nome.

Ogni identificativo è possibile una sola volta per istituto.

### Correggere o eliminare uno studente

Con le icone **Modifica** ed **Elimina** nell'elenco si modifica o si rimuove una persona. È necessaria l'autorizzazione `students:manage`.

- **Correggere l'identificativo o il nome:** risultati, classi e valutazioni di portfolio restano collegati alla persona. L'importazione dei risultati e la restituzione dei voti a Moodle trovano la persona tramite l'identificativo; inserire quindi esattamente il valore fornito dall'importazione utilizzata (vedi «Identificativo esterno» sopra). I nomi precedenti restano salvati nella voce della persona, senza essere mostrati; ExamCraft può così continuare a rimuoverli dalle risposte e dai documenti di portfolio prima dell'invio all'IA.
- **Inserito per errore:** se il dato precedente era sbagliato, ad esempio il nome di un'altra persona, selezionare questa casella durante la correzione. Il dato non viene allora conservato come nome precedente. Vale per tutto ciò che si modifica in quel passaggio. Non selezionarla se la persona si chiamava così in passato.
- **Rimuovi nome precedente:** inserire il nome completo o l'indirizzo e-mail. ExamCraft mostra per quali persone il dato è conservato come precedente e lo si rimuove singolarmente. Parti di un nome non danno risultati. Nome, identificativo e risultati della persona restano invariati.
- **Eliminare:** è possibile solo finché la persona non ha né risultati d'esame né valutazioni di portfolio; altrimenti il messaggio ne indica il numero. Vengono eliminate anche le assegnazioni alle classi. L'eliminazione non può essere annullata.
- **Eliminare con tutti i dati su richiesta:** se una persona chiede la cancellazione dei propri dati, scegliere **Eliminare con tutti i dati** dopo questo messaggio. La finestra mostra che cosa verrà eliminato. Si conferma che nessun obbligo di conservazione lo impedisce o che i voti sono archiviati fuori da ExamCraft, e si inserisce l'identificativo. Se l'ultimo accesso risale a più di 10 minuti prima, occorre prima accedere di nuovo.

!!! warning "Prima di eliminare su richiesta"
    Esportare i voti da conservare e rispondere prima a un'eventuale richiesta di accesso. Le medie e le statistiche degli esami passati cambieranno. Rimuovere la persona anche in Moodle: una nuova importazione dello stesso file la ricrea con i suoi risultati. I file esportati e i voti trasmessi a Moodle rimangono, e i backup del database e dei file contengono i dati fino alla loro scadenza. I registri di importazione possono contenerli fino a 90 giorni, i fornitori di IA secondo i propri termini.

In un istituto personale questa funzione si trova nel menu sotto **Cancellare studenti**, insieme a **Rimuovi nome precedente**.

Durante un'importazione che utilizza la persona, l'eliminazione e la modifica dell'identificativo sono possibili solo al termine. Se l'importazione sta aggiungendo un nome mancante, ciò vale anche per la modifica del nome.

## Dettaglio studente

![Studenti — Dettaglio andamento](../screenshots/klassen/studierende-detail.png)

Il dettaglio di uno studente mostra:

- **Tutte le submission** in ordine cronologico con punteggio ottenuto e voto
- **Grafico di andamento** su tutti gli esami
- **Mix della tassonomia di Bloom** delle domande affrontate (se i tag sono stati assegnati)
- **Mappa calore punti di forza/debolezza** per area tematica (se i tag sono stati assegnati)

## Passi successivi

- [:octicons-arrow-right-24: Integrazione Moodle](moodle-integration.md)
- [:octicons-arrow-right-24: Valutazioni](auswertungen.md)
- [:octicons-arrow-right-24: Statistiche](statistik.md)
- [:octicons-arrow-right-24: Quote di abbonamento](subscription.md)
