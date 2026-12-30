# Valutazioni

!!! note "Prerequisito"
    Per valutare i risultati di un esame, è necessario disporre di un esame completato nel [Compositore d'esame](exam-composer.md). I risultati vengono esportati come file CSV dalla propria piattaforma di apprendimento (ad es. Moodle) e importati qui.

La pipeline di valutazione conduce dall'invio alla lista dei voti in cinque passaggi: **Importazione → Valutazione automatica → Review delle domande aperte → Statistiche → Esportazione voti**. Route: `/auswertungen`.

![Valutazioni — Panoramica](../screenshots/auswertungen/auswertungen-overview.png)

## Avviare la pipeline di valutazione

Navigare a **Valutazioni** nella navigazione principale. La tabella elenca tutti i propri esami. Fare clic su **Importa risultati** per l'esame desiderato.

## Importare i risultati dell'esame

La finestra di dialogo di importazione guida il processo di importazione CSV in due passaggi.

### Passaggio 1: Caricare il file CSV

![Finestra di dialogo di importazione — Seleziona fonte](../screenshots/auswertungen/auswertungen-import-dialog.png)

Selezionare **File CSV** come fonte e caricare il file di esportazione della propria piattaforma di apprendimento. Le esportazioni di Moodle (locale DE e EN) vengono riconosciute automaticamente. Per l'importazione diretta via API da Moodle, consultare la sezione [Integrazione Moodle](moodle-integration.md).

### Passaggio 2: Verificare la mappatura delle colonne

![Importazione — Anteprima mappatura](../screenshots/auswertungen/auswertungen-import-preview.png)

Il sistema assegna automaticamente le colonne CSV alle domande dell'esame. Verificare la mappatura:

| Colonna | Significato |
|---------|-------------|
| Studenti | Nome o e-mail del candidato |
| Colonne domande | Risposta per domanda — assegnazione tramite ID domanda Moodle o posizione della colonna |
| Punti totali | Calcolato a partire dalle valutazioni individuali, non prelevato dalla colonna CSV |

Vengono visualizzati avvisi se una domanda non può essere assegnata. È comunque possibile completare l'importazione — le domande non assegnate verranno ignorate.

!!! note "Importazione idempotente"
    Una seconda importazione dello stesso file CSV non genera duplicati. Le submission già importate vengono aggiornate, quelle mancanti vengono create ex novo.

Fare clic su **Importa** per completare l'operazione.

## Panoramica delle submission

![Submission — Elenco](../screenshots/auswertungen/auswertungen-submissions-tab.png)

Dopo l'importazione, tutte le submission compaiono nella scheda **Submission**. L'elenco mostra:

| Colonna | Descrizione |
|---------|-------------|
| Studenti | Nome e e-mail |
| Punti | Punti ottenuti / massimi |
| Percentuale | Quota percentuale |
| Stato | Stato di valutazione (vedere sotto) |

### Badge di stato

| Badge | Significato |
|-------|-------------|
| `pending_review` | Le domande aperte sono ancora in attesa di review |
| `partially_reviewed` | Alcune domande aperte sono state revisionate, altre non ancora |
| `fully_reviewed` | Tutte le domande aperte valutate — esportazione voti possibile |

## Dettaglio submission

![Dettaglio submission — Drawer](../screenshots/auswertungen/auswertungen-submission-drawer.png)

Fare clic su una riga per aprire il drawer di dettaglio. Mostra tutte le risposte con testo della domanda, tipo di risposta (MC, Vero/Falso, Aperta), risposta fornita, stato di valutazione e punti ottenuti. Per le domande aperte: proposta dell'IA con badge di confidenza.

## Conservazione ed eliminazione

ExamCraft non conserva i risultati a tempo indeterminato:

| Dati | Periodo predefinito | Che cosa succede |
|---|---|---|
| Risposte, dati grezzi dell'importazione, motivazioni dell'IA | 12 mesi (365 giorni) | I contenuti vengono eliminati, punti e annotazioni restano. |
| Voti, annotazioni e cronologia dei voti | 24 mesi (730 giorni) | L'intero risultato viene eliminato. |

Il periodo decorre dalla data dell'esame o dall'ultima consegna, a seconda di quale sia successiva. Se mancano entrambe, vale la data di importazione. Nei primi 90 giorni dopo l'importazione non viene eliminato nulla. Esami, domande, studenti e classi restano conservati.

!!! warning "Esportare prima della scadenza"
    L'eliminazione è definitiva e in seguito anche le statistiche dell'esame sono vuote. Se la legge impone alla vostra istituzione di conservare i voti più a lungo, archiviateli voi stessi: con l'[esportazione dei voti](notenexport.md) o con il reinvio a [Moodle](moodle-integration.md).

Una volta eliminate le risposte, non è più possibile una nuova valutazione. I punti possono ancora essere modificati manualmente.

**Modificare il periodo:** gli amministratori impostano i periodi in **Pannello di amministrazione → Conservazione**, tra 90 giorni e 5 anni. Lo stesso vale per chi ha la permission `manage_settings` tramite un altro ruolo. La pagina mostra quanti risultati sono scaduti e quali esami sono interessati nei prossimi 60 giorni. Dopo una riduzione, l'eliminazione resta sospesa per 30 giorni nella vostra istituzione. In questo periodo potete annullare la modifica.

**Preavviso via e-mail:** se nei prossimi 60 giorni scadono dei risultati, ExamCraft informa via e-mail, al massimo una volta al mese, tutte le persone autorizzate a impostare i periodi. Se usa ExamCraft da solo, senza un'istituzione condivisa, riceve Lei stesso l'e-mail. L'e-mail indica i numeri e la prima data di eliminazione, ma né esami né studenti.

## Passi successivi

- [:octicons-arrow-right-24: Revisione delle domande aperte](review-grading.md)
- [:octicons-arrow-right-24: Visualizza statistiche](statistik.md)
- [:octicons-arrow-right-24: Esporta voti](notenexport.md)
- [:octicons-arrow-right-24: Integrazione Moodle](moodle-integration.md)
- [:octicons-arrow-right-24: Quote di abbonamento](subscription.md)
