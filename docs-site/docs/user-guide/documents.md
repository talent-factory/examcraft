# Dokumente hochladen und verwalten

![Dokumentenverwaltung](../screenshots/documents/documents-overview.png)

## Unterstützte Dateiformate

| Format | Erweiterung | Max. Grösse | Besonderheiten |
|----|-------|------|--------|
| PDF | `.pdf` | 50 MB | Tabellen, Formeln, Bilder |
| Word | `.doc`, `.docx` | 25 MB | Formatierung erhalten |
| Markdown | `.md` | 10 MB | Code-Blöcke, LaTeX |
| Text | `.txt` | 5 MB | Plain Text |

## Dokumente hochladen

### 1. Tab "Dokumente hochladen" öffnen

Klicken Sie auf den Tab **Dokumente hochladen** in der Navigation.

### 2. Dateien auswählen

Sie haben zwei Möglichkeiten:

- **Drag & Drop**: Ziehen Sie Dateien in den Upload-Bereich
- **Datei-Browser**: Klicken Sie auf **Dateien auswählen**

### 3. Upload-Fortschritt überwachen

Während des Uploads sehen Sie:

- Dateiname und Grösse
- Fortschrittsbalken (0–100%)
- Status: "Wird verarbeitet..." dann "Verarbeitet"

### 4. Verarbeitung abwarten

Nach dem Upload werden die Dokumente automatisch:

1. Text extrahiert
2. In semantische Chunks aufgeteilt
3. In der Vektordatenbank indexiert
4. Für RAG-Suche vorbereitet

| Dokumenttyp | Typische Verarbeitungszeit |
|------|--------------|
| PDF (10 Seiten) | ~30 Sekunden |
| Word (20 Seiten) | ~45 Sekunden |
| Markdown (5 Seiten) | ~15 Sekunden |

!!! tip "Best Practices für Uploads"
    - Verwenden Sie klare Dateinamen (z.B. `Algorithmen_Kapitel_3.pdf`)
    - Strukturierte Dokumente mit Überschriften liefern bessere Ergebnisse
    - Laden Sie zusammengehörige Dokumente im Batch hoch

!!! warning "Vermeiden"
    - Gescannte PDFs ohne OCR
    - Passwortgeschützte Dateien
    - Dateien grösser als 50 MB
    - Duplikate

## Aus einem Git-Repository importieren

Unterhalb des Upload-Bereichs finden Sie den Block **Aus Git-Repository importieren**. Damit übernehmen Sie Kursmaterial und Beispielcode aus einem öffentlichen GitHub-Repository, ohne die Dateien einzeln herunterzuladen.

### Ablauf

1. Geben Sie die Repository-URL ein, z. B. `https://github.com/besitzer/repository`, und klicken Sie auf **Prüfen**.
2. ExamCraft liest die Dateiliste des Repositories. Dokumente und Quellcode sind vorausgewählt; Sie können einzelne Dateien abwählen oder mit **Alle auswählen** / **Keine auswählen** arbeiten.
3. Wählen Sie die **Sichtbarkeit** (privat, Team oder Institution), genau wie beim Upload.
4. Klicken Sie auf **Ausgewählte Dateien importieren**. Der Import läuft im Hintergrund; ein Fortschrittsbalken zeigt, wie viele Dateien verarbeitet sind. Fehlgeschlagene Dateien werden mit Grund aufgelistet, die übrigen werden trotzdem importiert.
5. Jede Datei erscheint als normales Dokument in der Bibliothek und kann wie ein hochgeladenes Dokument für die Fragengenerierung verwendet werden.

### Unterstützte Dateitypen

| Art | Erweiterungen |
|----|-------------|
| Dokumente | `.pdf`, `.doc`, `.docx`, `.txt`, `.md` |
| Quellcode | `.py`, `.java`, `.kt`, `.js`, `.jsx`, `.ts`, `.tsx`, `.c`, `.h`, `.cpp`, `.hpp`, `.cs`, `.go`, `.rs`, `.rb`, `.php`, `.sql`, `.sh`, `.html`, `.css`, `.json`, `.yml`, `.yaml`, `.toml` |
| Notebooks | `.ipynb` (Code- und Markdown-Zellen) |

Symbolische Links und Submodule werden übersprungen.

### Limits

| Limit | Standardwert |
|----|-------|
| Dateien im Repository | 2000 (grössere Repositories können nicht geprüft werden) |
| Grösse einer Datei | 10 MB (grössere Dateien sind nicht auswählbar) |
| Grösse des Repositories | 100 MB |
| Zeitlimit für das Auslesen | 60 Sekunden |

Die Werte sind Standardeinstellungen und können von Ihrer Administration angepasst werden.

!!! info "Gut zu wissen"
    - Es werden nur **öffentliche** Repositories auf `github.com` unterstützt. Private Repositories und andere Anbieter sind nicht möglich.
    - Der Import ist eine **einmalige Momentaufnahme**: Nach dem Import zeigt ExamCraft Branch und Commit an. Spätere Änderungen im Repository werden nicht automatisch übernommen; importieren Sie die Dateien bei Bedarf erneut.
    - Die Herkunft (Repository, Commit, Dateipfad) wird in der Dokumentliste und bei der Quellenangabe von Fragen angezeigt.
    - Beim **Löschen** eines importierten Dokuments wird auch der Dateipfad aus dem Import-Verlauf entfernt (nicht während der Import noch läuft; die Protokollierung der Aktion bleibt bestehen).
    - Prüfen Sie vor dem Import, ob Sie die Inhalte verwenden dürfen (Lizenz des Repositories).

## Dokumentenbibliothek

Die Dokumentenbibliothek zeigt alle hochgeladenen Dokumente in einer übersichtlichen Liste mit Dateiname, Upload-Datum, Dateigrösse, Seitenanzahl und Verarbeitungsstatus.

### Dokumente durchsuchen

Geben Sie Suchbegriffe in das Suchfeld ein. Ergebnisse werden in Echtzeit gefiltert (Dateiname, Tags, Inhalt).

**Filter:**

- Alle Formate
- Nur PDF
- Nur Word
- Nur Markdown

### Dokumente für Prüfungen auswählen

1. Aktivieren Sie die Checkboxen neben den gewünschten Dokumenten
2. Klicken Sie auf **Prüfung aus Auswahl erstellen**
3. Sie werden zum RAG-Prüfungs-Creator weitergeleitet

### Dokumente löschen

1. Klicken Sie auf das Löschen-Symbol
2. Bestätigen Sie die Sicherheitsabfrage
3. Dokument wird aus Bibliothek und Vektordatenbank entfernt

!!! warning "Achtung"
    Gelöschte Dokumente können nicht wiederhergestellt werden.

## Dokument-Vorschau

Klicken Sie auf den Dateinamen eines Dokuments in der Bibliothek um den Vorschau-Dialog zu öffnen. Er besteht aus drei Tabs:

| Tab | Inhalt |
|-----|--------|
| **Metadaten** | Dateiname, Upload-Datum, Dateigrösse, Verarbeitungsstatus, Tags |
| **Original** (Standard) | Das Originaldokument je nach Typ: PDF direkt im Browser, Markdown und Chat-Exporte als formatierter Text, Plaintext in monospace |
| **Chunks** | Interne Verarbeitungs-Chunks für technische Diagnose |

![Dokument-Vorschau — Tab Metadaten](../screenshots/documents/documents-preview-dialog.png)

![Dokument-Vorschau — Tab Original (PDF)](../screenshots/documents/documents-preview-original-pdf.png)

![Dokument-Vorschau — Tab Original (Markdown)](../screenshots/documents/documents-preview-original-md.png)

### Fehler-States

| Fehler | Ursache | Lösung |
|--------|---------|--------|
| Netzwerkfehler | Verbindungsunterbruch | Seite neu laden |
| 403 Forbidden | Kein Zugriff auf dieses Dokument | Admin kontaktieren |
| 404 Not Found | Dokument wurde gelöscht | Aus Bibliothek entfernen |
| 429 Too Many Requests | Rate-Limit erreicht | Kurz warten und erneut versuchen |
| 500 Server Error | Interner Fehler | Admin kontaktieren |

## Nächste Schritte

Nach dem Hochladen können Sie direkt mit der Fragengenerierung beginnen:

- **[Fragen aus Dokumenten generieren (RAG)](rag-exam.md)**: Nutzen Sie Ihre Dokumente
  als Wissensquelle für KI-gestützte Prüfungsfragen.
- **[Fragen reviewen (Review Queue)](review-queue.md)**: Prüfen und genehmigen Sie
  generierte Fragen, bevor sie für Prüfungen verwendet werden.
- **[Dokument-Chat](chatbot.md)**: Stellen Sie direkte Fragen an Ihre Dokumente
  (Premium-Feature).
