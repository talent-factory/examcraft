# Changelog

All notable changes to ExamCraft AI will be documented in this file.

The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **Studierende auf Verlangen löschen (EXAMCRAFT-410):** Verlangt eine Person die
  Löschung ihrer Daten, lässt sie sich samt Prüfungsresultaten und
  Portfolio-Bewertungen löschen. Nötig sind `students:manage` (in einer persönlichen
  Institution genügt deren Inhaber), eine frische Anmeldung, die getippte Kennung und
  die Bestätigung, dass keine Aufbewahrungspflicht entgegensteht. Statistiken früherer
  Prüfungen ändern sich dadurch.
- **Irrtümlich eingetragene Namen (EXAMCRAFT-471):** Beim Korrigieren von Studierenden
  lässt sich angeben, dass die bisherige Angabe irrtümlich eingetragen war. Sie wird
  dann nicht als früherer Name gespeichert. Bereits gespeicherte frühere Namen lassen
  sich mit «Früheren Namen entfernen» über den vollständigen Namen finden und bei
  einzelnen Personen entfernen.

### Changed

- **Moodle-Adressen (EXAMCRAFT-426):** Die Base-URL einer Moodle-Verbindung muss
  eine öffentlich erreichbare https-Adresse ohne Zugangsdaten, Query und Fragment
  sein; Weiterleitungen werden nicht verfolgt. Wer die Base-URL ändert, gibt auch
  einen neuen Token ein. Läuft Moodle im internen Netz oder ohne https, trägt der
  Betreiber den Hostnamen bei API und Celery in `MOODLE_ALLOWED_HOSTS` ein. Die
  Regel gilt auch für bestehende Verbindungen: den Hostnamen vor dem Update
  eintragen, bei einem anderen Port als 80 oder 443 als `hostname:port`. Anfragen an
  Moodle laufen direkt, nicht über `HTTPS_PROXY`.
- **Zählweise des Fragenkontingents (EXAMCRAFT-445):** Das Monatskontingent zählt alle
  Fragen, die im Kalendermonat (UTC) entstanden sind, auch wenn sie später gelöscht
  werden. Das gilt ab dem ersten Monat, der nach dem Update beginnt; bis dahin wird wie
  bisher gezählt. API und Celery zusammen aktualisieren.
- **Fragen über MCP generieren (EXAMCRAFT-446):** Das Werkzeug `questions-generate`
  verlangt die Berechtigung `create_questions` statt `generate_questions`. Für seine
  Fragen gilt ab demselben Zeitpunkt dasselbe Monatskontingent wie für alle anderen.
- **Bewertung grosser Projektarbeiten (EXAMCRAFT-416):** Umfasst eine Abgabe mehr als
  rund 300'000 Zeichen, erhält eine Phase zusätzlich kurze Dokumente anderer Phasen,
  die zu ihren Kriterien passen, solange Platz frei ist. Die eigenen Dokumente haben
  Vorrang. Bestehende Bewertungen bleiben unverändert.
- **Chat als Dokument speichern (EXAMCRAFT-459):** Die Aktion verlangt die Berechtigung
  `create_documents`, wie Datei-Upload und Git-Import, und erscheint nur mit ihr. Der
  Download als Markdown bleibt unverändert.
- **Dokument-Chat (EXAMCRAFT-459):** Die API prüft beim Anlegen eines Chats und beim
  Senden einer Nachricht den Tarif (ab Professional), wie die Oberfläche. Bestehende
  Chats bleiben über die API lesbar, exportierbar und löschbar.
- **Dokument-Chat (EXAMCRAFT-461):** Ein Chat nutzt nur fertig verarbeitete Dokumente.
  Ist eines noch in Verarbeitung oder fehlgeschlagen, lassen sich damit weder ein Chat
  anlegen noch in einem bestehenden Chat Nachrichten senden. Die Meldung nennt die
  betroffenen Dokumente. Lesen, Export, Download und Löschen bleiben möglich.

### Fixed

- **Fehler in Prompt-Vorlagen (EXAMCRAFT-431):** Scheitert eine Vorlage erst beim
  Ausfüllen, etwa an einer Division durch null, antwortet die Vorschau mit 400 statt
  500. Die Fragengenerierung mit einem gewählten Prompt nutzt dann wie bei anderen
  Fehlern in Vorlagen das Default-Template und bricht nicht mehr ab. Jinja2 wird ab
  Version 3.1.6 vorausgesetzt.
- **Resultate erneut importieren (EXAMCRAFT-473):** Ein Versuch, dessen Antworten nach
  Ablauf der Frist gelöscht sind, wird auch nach einer Korrektur der Kennung erkannt und
  nicht doppelt angelegt, wenn der Moodle-Export keine Startzeit enthält. Die API gibt
  `source_attempt_id` für solche Versuche nicht mehr aus (`null`).
- **Standard-Prompts der Institution (EXAMCRAFT-430):** Standard-Prompts für die
  Fragengenerierung werden gleich gefüllt wie in der Vorschau. `{{ topic }}` und
  `{topic}` funktionieren beide, ebenso JSON-Beispiele mit einfachen Klammern.
  JSON-Beispiele mit doppelten Klammern (`{{"question": …}}`) bitte auf einfache
  umstellen, sonst schlägt die Generierung mit diesem Standard-Prompt fehl.
- **Nicht gelesene Dateien einer Projektarbeit (EXAMCRAFT-474):** Konnte eine Datei gar
  nicht gelesen werden, steht sie in einer eigenen Warnung, die sagt, dass ihr Inhalt in
  der Bewertung fehlt. Zu aufwendige PDF-Dateien sind separat aufgeführt.
- **Prompt-Suche findet passende Prompts (EXAMCRAFT-465):** Prompts, die alle Wörter
  der Suchanfrage in Name, Tags oder Inhalt enthalten, stehen zuoberst, danach folgen
  die inhaltlich ähnlichsten. Schwellenwert und Prozentzahl entfallen in Oberfläche und
  API; `POST /api/v1/prompts/search` liefert neu ein Objekt mit `results` und
  `semantic_available`. Ist die semantische Suche gestört, erscheinen die wörtlichen
  Treffer mit einem Hinweis. «Keine Ergebnisse gefunden» steht erst nach einer Suche da.
- **Aufwendige PDF-Dateien (EXAMCRAFT-468):** Jedes PDF wird in einem eigenen Prozess
  gelesen, mit höchstens 400 MB Speicher und 2 Minuten, mit Texterkennung 30 Minuten.
  Was darüber liegt, endet mit einer verständlichen Meldung am Dokument; andere
  Dokumente und die API laufen weiter. Scheitert die Texterkennung eines bereits
  gelesenen Dokuments, bleiben sein Text und die Suche darin erhalten.
- **Aufwendige Word-Dateien (EXAMCRAFT-476):** Für DOCX-Dateien gelten dieselben Grenzen
  für Speicher und Laufzeit wie für PDFs. Grosse Bilder darin werden vor der
  Texterkennung verkleinert.
- **Fehlertexte der Datenbank (EXAMCRAFT-414):** Scheitert ein Zugriff auf die Datenbank,
  enthält der Fehlertext keine Nutzerinhalte mehr. Er nennt die Fehlerart mit SQLSTATE,
  die Anweisung und, soweit bekannt, Tabelle, Spalte und Constraint.
- **Fehlermeldungen der API (EXAMCRAFT-414):** Scheitern die Verarbeitung eines Dokuments,
  die Fragengenerierung oder unerwartet die Moodle-Rückmeldung, liefert die API eine
  allgemeine Meldung statt des internen Fehlertexts. Hinweise zum Dokument selbst bleiben erhalten, die Ursache steht im Log.
- **Berichtigte Namen in KI-Bewertungen (EXAMCRAFT-417):** Nach einer Berichtigung
  werden frühere Namen von Studierenden auch aus Portfolio-Unterlagen und aus später
  importierten Antworten entfernt, bevor diese an die KI gehen. Die früheren Namen
  werden mit dem Eintrag der Person gelöscht. E-Mail-Adressen mit Umlauten werden neu
  vollständig entfernt. API und Celery zusammen aktualisieren,
  ohne laufenden Import, laufende Neubewertung oder Portfolio-Klassifikation.
- **Namenskorrektur während eines Imports (EXAMCRAFT-472):** Der Resultat-Import liest
  die Namen der Studierenden unmittelbar vor der KI-Bewertung neu. So berücksichtigt er
  auch Korrekturen, die seit seinem Start gemacht wurden.
- **Grössenlimit für Zeichnungen in PDF-Dateien (EXAMCRAFT-462):** Das Limit für die
  Analyse gezeichneter Diagramme greift schon beim Einlesen einer Seite. Am Ergebnis
  ändert sich nichts.
- **Portfolio-Bewertung liest Scans und Bilder (EXAMCRAFT-452):** Beim Einlesen einer
  Projektarbeit wird auch der Text aus gescannten Seiten und Bildern in PDF- und
  DOCX-Dateien erkannt. Bisher fehlte er ohne Hinweis. Die Bewertung zieht für Bilder,
  die sie nicht sieht, keine Punkte ab. Beim Einlesen und bei jeder Phase steht, welche
  Dateien Bilder enthalten, welche kaum lesbar sind und welche nicht übernommen wurden.
  Für bereits eingelesene Arbeiten gilt das erst nach erneutem Einlesen.
- **Redis antwortet nicht (EXAMCRAFT-438):** Nimmt Redis Verbindungen an und antwortet
  nicht, steht die API nicht mehr still. Alle Clients warten höchstens eine Sekunde auf
  die Verbindung und auf jede Antwort, und das Ratenlimit hält andere Anfragen nicht
  mehr auf. Danach gilt das bisherige Verhalten bei einem Redis-Fehler: Das Ratenlimit
  lässt die Anfrage durch, `/api/v1/health` meldet Redis als `error`.
- **Sichtbarkeit von Tags (EXAMCRAFT-425):** Für alle Endpunkte gilt dieselbe Regel:
  Sichtbar sind die eigenen persönlichen Tags, die Tags der eigenen Institution und die
  globalen Tags. Andere Tags werden wie nicht vorhandene beantwortet (404 statt 403).
  Das gilt auch für Tags, die einer Frage, einem Dokument oder einem Prompt schon
  zugeordnet sind: Sie werden nicht angezeigt und bleiben beim Speichern erhalten.
- **Persönliche Tags bearbeiten (EXAMCRAFT-425):** Umbenennen, Archivieren und
  Wiederherstellen eigener persönlicher Tags antwortet nicht mehr mit einem Fehler.
- **Tags löschen (EXAMCRAFT-425):** Ein Tag, das noch einem Dokument zugeordnet ist,
  lässt sich nicht mehr löschen. Bisher zählten nur die Zuordnungen zu Fragen. Die
  Tag-Verwaltung zeigt neu auch die Anzahl Dokumente. Wer die Tags der Institution
  verwaltet (`manage_settings`), kann sie auch von Dokumenten anderer Personen lösen.
- **Institutionswechsel (EXAMCRAFT-425):** Tags einer wechselnden Person bleiben in der
  bisherigen Institution, soweit Inhalte sie dort noch verwenden. Die neue Institution
  erhält ein gleichnamiges Tag. Auch Tags anderer Personen bleiben so an den
  mitgenommenen Fragen und Dokumenten.
- **Tags zusammenführen (EXAMCRAFT-425):** Auch die Zuordnungen zu Dokumenten gehen auf
  das Ziel-Tag über. Bisher blieben sie beim archivierten Tag.
- **Löschen eines Dokuments (EXAMCRAFT-436):** Beim Löschen eines einzelnen Dokuments
  werden auch seine Einträge im Suchindex entfernt. Ist der Index gerade nicht
  erreichbar, holt ein stündlicher Auftrag das nach.
- **Dokument gleichzeitig löschen (EXAMCRAFT-441):** Hat eine andere Anfrage die Datei
  eines Dokuments gerade schon entfernt, gilt sie als gelöscht. Bisher konnte das
  gleichzeitige Löschen bei lokalem Speicher mit einem Fehler enden.
- **Texterkennung nach einem Ausfall des Suchindex (EXAMCRAFT-451):** Lassen sich die
  bisherigen Einträge eines Dokuments vor der automatischen Texterkennung (OCR) nicht
  entfernen, startet sie nicht und wird nach zwei Minuten wiederholt, höchstens
  zweimal. Bisher konnten Textabschnitte aus dem ersten Durchlauf im Suchindex stehen
  bleiben. Scheitert auch der letzte Versuch, zeigt das Dokument den Fehler an.
- **Dokumentverarbeitung bei Störungen (EXAMCRAFT-457):** Ist während der Verarbeitung
  ein Dienst nicht erreichbar, etwa Suchindex, Dateispeicher, KI-Gateway, Datenbank oder
  Redis, folgt der nächste Versuch nach einer Minute, höchstens dreimal. Bei der
  Texterkennung (OCR) sind es zwei Minuten und höchstens zwei Wiederholungen. Bisher
  folgten die Versuche innert Sekunden oder gar nicht. Den Fehler zeigt das Dokument
  erst an, wenn kein weiterer Versuch folgt. Fehler am Dokument selbst erscheinen sofort.
- **Hängende Dokumente (EXAMCRAFT-460):** Lässt sich die Verarbeitung oder eine
  Wiederholung nicht einreihen, zeigt das Dokument den Fehler sofort an. Lässt sich nur die Texterkennung nicht
  einreihen, bleibt das Dokument mit dem bisherigen Text nutzbar und ist entsprechend
  gekennzeichnet. Eine Wiederholung überschreibt das Ergebnis der Texterkennung nicht mehr.
- **Wartende Dokumente (EXAMCRAFT-457):** Die Dokumentenbibliothek zeigt sie als
  «Wartet» statt «Unbekannt» oder «Hochgeladen» und aktualisiert sie von selbst.
- **Neubewertung blockiert die API nicht mehr (EXAMCRAFT-439):** Während eine Frage oder
  eine einzelne Antwort neu bewertet wird, beantwortet die API andere Anfragen ohne
  Verzögerung. Bewertungen lassen sich in dieser Zeit freigeben und überschreiben. Eine
  manuelle Bewertung bleibt dabei erhalten, eine Freigabe geht mit dem neuen Vorschlag
  zurück in die Prüfung. Wird die Frage inzwischen auf eine andere Version umgehängt,
  verwirft die Neubewertung ihr Ergebnis (409).
- **Prompt-Suche blockiert die API nicht mehr (EXAMCRAFT-447):** Während einer
  semantischen Suche beantwortet die API andere Anfragen ohne Verzögerung, und die Suche
  hält in dieser Zeit keine Datenbankverbindung. Auf das Embedding der Suchanfrage wartet
  sie höchstens 8 statt 30 Sekunden pro Versuch.
- **Import und manuelle Bewertung (EXAMCRAFT-439):** Eine manuelle Bewertung, die während
  eines laufenden Imports gespeichert wird, bleibt erhalten. Der Import sperrt die Abgaben
  erst nach den Modellaufrufen, nicht mehr währenddessen.
- **Fragen anlegen (EXAMCRAFT-427):** Für alle API-Endpunkte zum Anlegen von Fragen
  gelten einheitlich die Berechtigung `create_questions` und das Monatskontingent der
  Institution.
- **Dokument- und Speicherlimit (EXAMCRAFT-440):** Gleichzeitige Uploads derselben
  Institution überschreiten die Limits nicht mehr: Wer den letzten Platz nicht bekommt,
  wird abgelehnt (403), und die Datei wird wieder entfernt. Die Limits gelten neu auch für
  Dokumente, die aus einem Chat oder über MCP entstehen. Die Oberfläche nennt neu das
  erreichte Limit statt einer allgemeinen Fehlermeldung.
- **Monatskontingent bei gleichzeitigen Anfragen (EXAMCRAFT-444):** Laufende
  Generierungen zählen zum Kontingent, bis sie fertig sind. Schlägt eine fehl oder
  liefert sie weniger Fragen, ist der Rest wieder frei.

## [1.25.4] - 2026-12-30

Dieses Release enthält keine Migration.

### Added

- **API-Schlüssel für Qdrant (EXAMCRAFT-422):** Alle Zugriffe auf Qdrant senden den
  Schlüssel aus `QDRANT_API_KEY`, falls er gesetzt ist. Ohne die Variable ändert sich
  nichts. Den Schlüssel zuerst bei API und Celery setzen, danach bei Qdrant
  (`QDRANT__SERVICE__API_KEY`). Erlaubt sind nur sichtbare ASCII-Zeichen ohne Leerraum;
  mit einem anderen Wert starten API und Celery nicht.
- **Alarm bei Ausfällen der KI (EXAMCRAFT-428):** Scheitern Aufrufe an das
  LLM-Gateway, etwa wegen eines erreichten Limits beim Anbieter oder eines abgelehnten
  Schlüssels, schreibt ExamCraft eine Betriebsmeldung mit der Ursache ins Log. Kurze
  Störungen zählen erst ab drei gescheiterten Aufrufen in 30 Minuten. Dieselbe Ursache
  melden API und Celery je höchstens alle 30 Minuten, einstellbar mit
  `LLM_ALERT_COOLDOWN_SECONDS`.

### Changed

- **Anmeldung von MCP-Clients (EXAMCRAFT-432):** Die Anmeldung folgt der
  MCP-Spezifikation genauer. PKCE mit S256 ist Pflicht, und eine beim Token-Austausch
  gesendete `redirect_uri` muss jener der Autorisierung entsprechen. Pro Adresse gelten
  eigene Grenzen für die Anzahl Anfragen; darüber antwortet die API mit 429 und nennt
  die Wartezeit. Auch die Grösse der Anfragen ist begrenzt. Eine Registrierung verfällt
  nach 7 Tagen ohne Anmeldung, sonst ein Jahr nach der letzten. Bestehende Verbindungen
  bleiben gültig.
- **Dokumenten-Chat bei Ausfällen der KI (EXAMCRAFT-428):** Ist die KI nicht erreichbar,
  antwortet der Chat mit 503 und einer verständlichen Meldung statt mit einem Demo-Text.
  Die Frage wird dann nicht gespeichert.
- **Abgelehnte Dokumente (EXAMCRAFT-433):** Für zu grosse Dateien antwortet die API mit
  413, für nicht unterstützte Formate und fehlende Dateinamen mit 400, jeweils mit
  Fehlercode und übersetzter Meldung. Bisher war es in allen Fällen 500.
- **ZIP-Archive für Portfolios (EXAMCRAFT-433):** Unterstützt sind unkomprimierte und mit
  Deflate komprimierte Einträge, wie sie übliche ZIP-Programme erzeugen. Archive mit
  bzip2 oder LZMA werden abgelehnt.

### Fixed

- **Grosse Uploads und Archive (EXAMCRAFT-433):** Die API beantwortet weiter andere
  Anfragen, während Dokumente und Portfolio-Archive gespeichert werden. Archive bis
  500 MB werden Datei für Datei verarbeitet und brauchen deutlich weniger
  Arbeitsspeicher. Dafür belegt der Celery-Worker pro Auftrag bis zu 1 GB im temporären
  Verzeichnis, das auf der Festplatte liegen soll. Beschädigte Archive werden erkannt,
  bevor ein Dokument entsteht.

## [1.25.3] - 2026-12-30

Dieses Release enthält keine Migration.

### Added

- **Zustimmungsseite beim Verbinden von Claude (EXAMCRAFT-424):** Wer Claude
  über MCP mit ExamCraft verbindet, sieht vor der Anmeldung neu eine Seite mit
  dem Namen und der Zieladresse des Clients und erlaubt den Zugriff dort oder
  lehnt ihn ab. Unterstützt sind Claude im Web, Claude Desktop (auch über
  `mcp-remote`), Claude Mobile und Claude Code. Auf examcraft.ch sind bestehende
  Verbindungen nach dem Update einmal neu herzustellen.

### Fixed

- **Uploads über 1 MB (EXAMCRAFT-429):** Dokumente bis 50 MB und grössere
  Portfolio-Archive lassen sich im Browser wieder hochladen. Bisher lehnte nginx
  Anfragen über 1 MB ab. Ist ein Dokument oder ein Profilbild zu gross, nennt die
  Oberfläche die erlaubte Grösse schon vor dem Upload. Wer einen eigenen
  Reverse-Proxy vor ExamCraft betreibt, prüft auch dort die erlaubte Grösse von
  Anfragen (bei nginx `client_max_body_size`).

## [1.25.2] - 2026-12-30

Dieses Release enthält keine Migration.

### Fixed

- **Wartungsrelease:** Kleinere Korrekturen und Verbesserungen der Stabilität.

## [1.25.1] - 2026-12-30

Dieses Release enthält keine Migration.

**Adresse der Clients (EXAMCRAFT-407):** Das IP-Limit wertet `X-Forwarded-For` und
`X-Real-IP` nicht mehr selbst aus. Wer die API hinter einem eigenen Reverse-Proxy
betreibt, trägt dessen Adresse in `FORWARDED_ALLOW_IPS` ein (nicht `*`). Sonst zählen
alle Personen gemeinsam auf ein Limit, und im Audit-Log steht die Adresse des Proxys.
Läuft die API in einem Container, ist das meist die Adresse des Docker-Gateways, auch
wenn der Proxy auf demselben Host läuft; der Port der API darf dann nur lokal erreichbar
sein (`127.0.0.1:8000:8000`). Ohne Container braucht ein Proxy auf demselben Host keine
Einstellung. Auf Fly.io wirkt die Änderung erst mit dem Secret `CLIENT_IP_PROXY_SECRET`,
das zuerst beim Frontend und nach dem Deploy bei der API zu setzen ist.

### Fixed

- **Zugang zu «Aufbewahrung» ohne die Rolle Admin (EXAMCRAFT-419):** Wer
  `manage_settings` ohne die Rolle Admin hat, etwa über eine eigene Rolle oder
  über eine Organisationseinheit, öffnet das Admin-Panel und landet über den Link
  in den E-Mails zur Aufbewahrung direkt auf dieser Seite. Sichtbar sind nur Tabs,
  für die die Person berechtigt ist; Benutzer, Abonnement und Audit Logs bleiben
  der Rolle Admin vorbehalten. Kommt die Rolle Admin nur über eine
  Organisationseinheit, fehlen «Benutzer» und «Audit Logs», weil die API sie
  dieser Person verweigert; auch hier öffnet zuerst «Aufbewahrung», und die
  geführte Tour ist jene für Lehrpersonen.
- **Organisationseinheiten ohne die Rolle Admin bearbeiten (EXAMCRAFT-419):** Wer
  `manage_org_units`, aber nicht die direkt zugewiesene Rolle Admin hat, kann auch
  Einheiten mit verliehener Rolle ändern. Die Rolle ist im Dialog sichtbar,
  verleihen können sie weiterhin nur Admins. Der Dialog liegt im Admin-Panel, das
  sich mit `manage_org_units` allein nicht öffnet.
- **Organisationseinheiten mit einer Superuser-Rolle ändern (EXAMCRAFT-419):** Admins
  können auch Einheiten umbenennen und verschieben, deren Rolle nur ein Superuser
  verleihen darf, etwa «MCP-Zugang». Bisher lehnte die API das Speichern ab.
- **Adresse der Person im Audit-Log (EXAMCRAFT-407):** Hinter dem Fly-Proxy
  speichert das Audit-Log die Adresse der Person statt die des Proxys, ebenso die
  Adresse der letzten Anmeldung. Das IP-Limit zählt nach derselben Adresse.
  IPv6-Adressen zählen beim Limit pro /64-Netz. Bestehende Einträge bleiben
  unverändert.
- **Datenexport ohne Adresse des Supports (EXAMCRAFT-407):** Handelt der Support
  im Namen einer Person, enthält ihr Datenexport dessen IP-Adresse und Browser
  nicht mehr. Solche Einträge sind mit `support_access` gekennzeichnet.
  Wiederholt ein Superuser die Fragengenerierung einer anderen Person, steht seine
  Adresse nur noch in seinem eigenen Eintrag.
- **nginx prüft das Zertifikat der API (EXAMCRAFT-407):** Schlägt die Prüfung
  fehl, antwortet das Frontend mit `502`.

### Security

- **Mitglieder in Organisationseinheiten mit verliehener Rolle (EXAMCRAFT-419):**
  Verleiht eine Einheit eine Rolle, nehmen nur noch Personen mit direkt
  zugewiesener Rolle Admin und Superuser Mitglieder auf. Das gilt auch für
  Aufrufe über die API. Verleiht sie eine Rolle, die nur ein Superuser vergeben
  darf, bleibt das wie bisher Superusern vorbehalten. Einheiten ohne Rolle und das
  Entfernen von Mitgliedern bleiben unverändert, bestehende Mitgliedschaften
  bleiben gültig.

## [1.25.0] - 2026-12-30

**Vor dem Update beachten:** Dieses Release bringt sieben Migrationen. Images
mit `docker-entrypoint.sh` (`Dockerfile.fly`) führen sie beim Start immer aus,
unabhängig von `AUTO_MIGRATE`. Sonst laufen sie mit `AUTO_MIGRATE=true`
automatisch; ohne diese Einstellung ist `alembic upgrade head` von Hand
auszuführen. Vorher ein Backup der Datenbank anlegen.

- **Reihenfolge:** Zuerst die API aktualisieren (sie führt die Migrationen aus),
  danach den Celery-Worker. Er braucht die neuen Spalten und Tabellen aus
  `ex356_job_finished_at`, `ex73_job_error_code`, `ex301_result_retention`,
  `ex301_retention_notices` und `ex404_used_documents`.
- **KI-Assistent für Prompts, unwiderruflich:** `ex386_close_wizard_sessions`
  schliesst alle angefangenen Sitzungen und löscht die in Sitzungen
  gespeicherten Kopien von Beispiel- und Referenztexten sowie generierte, aber
  nicht gespeicherte Vorlagen. Die Prompts in der Bibliothek bleiben
  unverändert.
- **Sichtbarkeit anderer Prompt-Versionen, unwiderruflich:**
  `ex390_restrict_old_versions` schränkt Versionen ein, die mehr Personen lesen
  dürfen als die aktive Version desselben Prompts, auch bei anderen Besitzern.
  Die frühere Sichtbarkeit wird nicht gespeichert. Prompts ohne aktive Version
  bleiben unverändert. Private Versionen ohne Besitzer sehen danach nur noch
  Superuser und Personen mit `prompt:read_all`.
- **Aufbewahrungsfristen für Resultate:** Mit `ex301_result_retention` erhält
  jede Institution Fristen. Für bestehende Institutionen beginnt die endgültige
  Löschung 60 Tage nach der Migration, bis dahin wird nur gezählt. Noten, die
  länger aufbewahrt werden müssen, sind vorher zu exportieren, oder die Frist
  ist unter «Admin-Panel → Aufbewahrung» zu verlängern (höchstens 5 Jahre).
- **E-Mails zur Aufbewahrung:** Vor dem Update des Celery-Workers die Vorlagen
  mit `scripts/provision_subscribeflow_email.py` anlegen und auf dem Worker
  `SUBSCRIBEFLOW_EMAILS_API_KEY` und `FRONTEND_URL` setzen. Sonst wird niemand
  vor der Löschung gewarnt.
- **Alte Importaufträge:** Der erste tägliche Lauf nach dem Update löscht alle
  beendeten Resultat-Importaufträge, die älter als 90 Tage sind. Importierte
  Resultate bleiben.

**Rückbau:** Zuerst mit dem Code dieser Version
`alembic downgrade ex50_display_timestamptz` ausführen, danach die ältere Version
starten.
Gelöschte Inhalte, der frühere Status der Sitzungen und die frühere Sichtbarkeit
der Prompt-Versionen kommen nicht zurück. Verloren gehen auch eingestellte
Aufbewahrungsfristen, der Starttermin der Löschung, die Liste der bereits
verschickten E-Mails zur Aufbewahrung, die Angabe der verwendeten Dokumente pro
Portfolio-Phase sowie Fehlercode und Abschlusszeit der Generierungsaufträge.
Sind bereits Antworten nach Ablauf der Frist gelöscht, geht auch deren
Markierung verloren: Die ältere Version hält sie für leer abgegeben und kann sie
mit 0 Punkten neu bewerten. Betroffene Prüfungen danach nicht neu bewerten.

**Nach dem Update prüfen:** Bedient während des Updates noch eine Instanz der
alten Version Anfragen, kann sie Sitzungen anlegen, welche die Migration nicht
mehr erfasst. Sobald keine alte Instanz mehr läuft, muss diese Abfrage 0
ergeben:

```sql
SELECT count(*) FROM wizard_messages WHERE role = 'system' AND content <> '';
```

Andernfalls schliesst und leert dieser Block genau die betroffenen Sitzungen:

```sql
BEGIN;
UPDATE wizard_sessions SET status = 'cancelled', generated_template = NULL
WHERE status = 'active' AND id IN (
    SELECT session_id FROM wizard_messages
    WHERE role = 'system' AND content <> '');
UPDATE wizard_messages SET content = ''
WHERE role = 'system' AND content <> '';
COMMIT;
```

**Suchindex der Prompts (nur Full-Deployment):** Sobald API und Celery-Worker
aktualisiert sind, den Abgleich des Suchindex einmal von Hand starten. Bis dahin
findet die semantische Suche bestehende selbst geschriebene Prompts nicht.

### Added

- **Verwendete Dokumente einer Portfolio-Phase anzeigen (EXAMCRAFT-404):** In
  den Details jeder bewerteten Phase steht, welche Dokumente die KI erhalten hat,
  jeweils ganz oder als Auszug. Für frühere Bewertungen steht dort «Nicht
  erfasst». Die Migration `ex404_used_documents` ergänzt dafür eine leere Spalte
  in `portfolio_phase_results`; sie muss laufen, bevor der Celery-Worker dieser
  Version startet.

- **Studierende korrigieren und löschen (EXAMCRAFT-408):** Kennung und Name
  lassen sich auf der Seite «Studierende» ändern; Resultate und Bewertungen
  bleiben verknüpft. Löschen geht nur, solange keine Prüfungsresultate,
  Portfolio-Bewertungen oder anderen Daten an der Person hängen. Beides
  verlangt `students:manage` und steht ohne Kennung und Name im Audit-Log.

- **Portfolio-Templates exportieren und importieren (EXAMCRAFT-415):** Wer ein
  Template sieht, kann es als JSON-Datei herunterladen. Mit
  `portfolio_templates:manage` lässt sich eine solche Datei importieren: Der
  Editor öffnet sich mit dem Inhalt, erst Speichern legt ein neues,
  standardmässig privates Template an. Bestehende Templates werden nie
  überschrieben. Fehlende Rubrik-Stufen sind markiert und werden nicht ergänzt.

- **Aufbewahrungsfristen für Resultate (EXAMCRAFT-301):** Ein täglicher Lauf
  löscht Antworten, Rohdaten des Imports und KI-Begründungen nach 12 Monaten und
  das ganze Resultat samt Noten und Notenhistorie nach 24 Monaten. Die Frist
  beginnt mit dem Prüfungsdatum oder der letzten Abgabe, je nachdem, was später
  ist; fehlt beides, mit dem Import. Wer `manage_settings` hat, stellt die
  Fristen pro Institution zwischen 90 Tagen und 5 Jahren ein; eine Verkürzung
  verlangt eine Bestätigung und wirkt frühestens nach 30 Tagen. In den ersten 90
  Tagen nach dem Import wird nichts gelöscht. Gelöschte Antworten sind als
  solche gekennzeichnet und lassen sich nicht neu bewerten. Prüfungen, Fragen,
  Studierende und Portfolio-Bewertungen bleiben bestehen.

- **Vorwarnung vor der Löschung (EXAMCRAFT-301):** Wer `manage_settings` hat,
  erhält eine E-Mail zur Einführung der Fristen und danach höchstens einmal pro
  Monat eine Vorwarnung, wenn in den nächsten 60 Tagen Resultate gelöscht werden
  (de, en, fr, it). In persönlichen Institutionen geht die E-Mail an die
  Inhaberin oder den Inhaber. «Admin-Panel → Aufbewahrung» listet die
  betroffenen Prüfungen auf. Die Seite öffnet derzeit nur die Rolle Admin; wer
  `manage_settings` über eine eigene Rolle hat, erhält die E-Mail, stellt die
  Fristen aber nur über die API ein. Für den Versand braucht der Celery-Worker
  `SUBSCRIBEFLOW_EMAILS_API_KEY` und `FRONTEND_URL`, und die Vorlagen sind
  vorher mit `scripts/provision_subscribeflow_email.py` anzulegen.

- **Studierende von Hand erfassen (EXAMCRAFT-402):** Studierende lassen sich
  auf der Seite «Studierende» und direkt im Dialog «Neue Portfolio-Bewertung»
  anlegen, ohne Resultate zu importieren. Die Seite verlangt weiterhin
  `students:manage`; im Dialog genügt `portfolio_assessments:manage`. Die
  externe Kennung ist Pflicht; ein späterer Import mit derselben Kennung
  verwendet den bestehenden Eintrag. Abgelehnte Zugriffe stehen neu mit
  denselben Verbindungsdaten im Audit-Log wie die übrigen Einträge.

- **Funktionsprüfung der Produktion (EXAMCRAFT-166):** `just verify-prod` prüft
  zusätzlich, ob alle Fly-Apps laufen, ob `/api/v1/health` samt
  Zitadel-Löschkonfiguration in Ordnung ist, ob Qdrant, RabbitMQ, Celery-Worker
  und LLM-Gateway antworten und ob Dokumente oder Importe hängen. Die Prüfung liest
  nur.

- **GitHub-Token im Profil verwalten (EXAMCRAFT-70):** Wer Portfolio-Bewertungen
  verwaltet, sieht im Profil, ob ein GitHub-Token hinterlegt ist, und kann ihn
  ersetzen oder löschen. Scheitert ein Import am Token, führt die Fehlermeldung
  dorthin. Löschen geht auch noch, wenn die Berechtigung inzwischen fehlt.
  Während einer Impersonation sind Ersetzen und Löschen gesperrt. Bei GitHub
  selbst bleibt ein gelöschter Token gültig, bis er dort widerrufen wird.

- **Zugriffsprotokolle für sensible Endpunkte (EXAMCRAFT-74):**
  Dokumentzugriffe, Kontextsuche für die Fragengenerierung, Dokumenten-Chat,
  Fragengenerierung und Exporte von Prüfungen, Noten, Chats und Prompts
  schreiben pro Aufruf einen Audit-Eintrag mit Endpunkt, Dokument-IDs und
  Trefferzahl, auch wenn der Endpunkt den Zugriff ablehnt. Anfragen ohne gültige
  Anmeldung oder mit ungültigen Eingaben (401, 422) schreiben keinen Eintrag,
  eine fehlende Berechtigung steht ohne Endpunkt im Audit-Log. Suchtext, Titel
  und Dateinamen stehen nicht darin. Ein täglicher Lauf löscht diese Einträge
  nach 12 Monaten, ausgenommen Einträge zu Notenexporten. Lässt sich ein solcher
  Eintrag nicht speichern, wird die Notendatei nicht ausgeliefert. INFO-Logs und
  Spans enthalten den Suchtext nicht mehr. Keine Migration.

### Changed

- **Startmeldungen über das Logging (EXAMCRAFT-57):** Die API gibt ihre
  Start- und Seed-Meldungen mit Log-Level aus statt per `print()`. Fehler beim
  Laden eines Routers oder beim Seeden erscheinen als `ERROR` mit Stacktrace,
  fehlende Pakete als `WARNING`.

- **Automatischer Deploy meldet Celery-Fehler (EXAMCRAFT-365):** Scheitert der
  Celery-Deploy oder laufen API und Celery danach nicht belegbar auf demselben
  Commit, endet der Lauf von `deploy.yml` rot. Das Frontend wird trotzdem
  deployt. Ein reiner Frontend-Deploy wird nicht geprüft.

- **Dokumentation ohne Deploy der API (EXAMCRAFT-368):** Eine Änderung an der
  Benutzerdokumentation auf `develop` veröffentlicht nur noch
  `docs.examcraft.ch` und deployt die Produktions-API nicht mehr. Der LiveBot
  übernimmt neue Inhalte mit dem nächsten Release.

- **Löschung der Qdrant-Vektoren zusammengeführt (EXAMCRAFT-304):** Die
  Bereinigung nach einer Konto-Löschung nutzt für Dokumente und Prompts
  dieselben Hilfsfunktionen. Ablauf, Wiederholungen und Audit-Einträge bleiben
  gleich, nur der Wortlaut einiger Logmeldungen ist vereinheitlicht.

- **Aufbewahrungsfrist für Resultat-Importe (EXAMCRAFT-369):** Ein täglicher
  Lauf löscht beendete Importaufträge 90 Tage nach Abschluss, samt
  Fehlermeldungen und Dateiname. Der erste Lauf erfasst auch alle bestehenden
  älteren Aufträge. Importierte Resultate und Bewertungen bleiben.

- **DSGVO-Export mit allen Fragenversionen (EXAMCRAFT-382):** Der Datenexport
  enthält alle selbst erstellten Versionen einer Frage samt Antwortoptionen,
  Lösung, Erklärung und Thema, auch an Fragen anderer Personen. Die wirksame
  Version ist gekennzeichnet. Versionen anderer Personen fehlen, bei eigenen
  Fragen nennt der Export ihre Anzahl. Fragetext, Typ und Schwierigkeit stehen
  neu unter `versions` statt direkt bei der Frage.

- **Eindeutige Screenshot-Namen in der Dokumentation (EXAMCRAFT-87):** Die
  Übersicht der Bewertungs-Review heisst jetzt `review-grading-overview.png`.
  Ein Test prüft, dass alle im README und in der Benutzerdokumentation
  referenzierten Screenshots existieren und kein Dateiname doppelt vorkommt.

### Removed

- **Debug-Ausgaben in der Browser-Konsole (EXAMCRAFT-58):** Die Rollenprüfung
  schreibt Rollen und Superuser-Status nicht mehr in die Konsole. Die
  Startmeldungen von Fehlermeldung und Session-Replay erscheinen nur noch auf
  Stufe `debug`.

- **Endpunkt `/api/v1/prompts/stats` (EXAMCRAFT-389):** Der ungenutzte
  Endpunkt sollte die Zahl der indexierten Prompts über alle Institutionen
  liefern, gab allen angemeldeten Personen aber nur einen technischen
  Fehlertext aus. Er ist entfernt; der Pfad antwortet mit 404.

### Fixed

- **Portfolio-Bewertung meldet vorhandene Unterlagen nicht mehr als fehlend
  (EXAMCRAFT-404):** Jede Phase kennt neu die Namen aller Dateien der Abgabe,
  auch jener, deren Inhalt sie nicht sieht. Keine Migration.

- **Portfolio-Bewertung unabhängiger von der Ablage der Dokumente
  (EXAMCRAFT-404):** Umfasst eine Abgabe höchstens rund 300'000 Zeichen, bewertet
  die KI jede Phase mit allen Dokumenten. Bei grösseren Abgaben erhält eine Phase
  zuerst ihre eigenen Dokumente und von langen Dokumenten die passenden
  Abschnitte, auch wenn sie einer anderen Phase zugeordnet sind. Dokumente über
  30'000 Zeichen werden nicht mehr einfach am Ende abgeschnitten. Ein Hinweis
  zeigt, wenn eine Phase nur mit Dateien anderer Phasen bewertet wurde. Bestehende
  Bewertungen bleiben unverändert. Keine Migration.

- **Entferntes Profilbild bleibt entfernt (EXAMCRAFT-188):** Nach «Bild
  entfernen» übernimmt ein späterer Login das Bild des Anmeldedienstes nicht
  mehr, auch nicht nach dem Entfernen eines selbst hochgeladenen Bildes. Der
  Knopf steht im Profil neu auch bei Bildern des Anmeldedienstes. Ein neuer
  Upload setzt wieder ein Bild. Die Kopfzeile zeigt beides ohne Neuladen. Wer
  sein Bild vor diesem Update entfernt hat, muss es allenfalls einmal erneut
  entfernen. Keine Migration.

- **Portfolio-Bewertung mit ausführlichen Rahmenbedingungen (EXAMCRAFT-403):**
  Die Bewertung bricht nicht mehr mit «Die Antwort der KI war zu lang» ab. Der
  Denkaufwand des Modells ist neu begrenzt (`reasoning_effort: medium`), das
  Limit steigt von 12'000 auf 14'000 Token pro Phase. Keine Migration.

- **Portfolio-Bewertung begründet vor der Punktzahl (EXAMCRAFT-411):** Die KI
  schreibt pro Kriterium neu zuerst Begründung und Prüfpunkte und legt erst
  danach die Punktzahl fest. Vorher widersprachen sich Punktzahl und Begründung
  teilweise. Bestehende Bewertungen bleiben unverändert. Keine Migration.

- **Grund einer fehlgeschlagenen Generierung bleibt erhalten (EXAMCRAFT-73):**
  Der Fehlercode steht neu am Generierungsauftrag. Ist das Celery-Resultat
  abgelaufen oder nicht erreichbar, nennt die API weiterhin den Grund, zum
  Beispiel fehlenden Kontext in den gewählten Dokumenten. Für ältere Aufträge
  bleibt die allgemeine Meldung. Die Liste «Laufende Generierungen» zeigt auch
  abgebrochene Aufträge mit Fehlersymbol und Fehlertext.

- **Prompt-Suche findet neue und geänderte Prompts (EXAMCRAFT-388):** Anlegen,
  Bearbeiten, Aktivieren, Hochladen, Speichern im KI-Assistenten und Löschen
  führen den Suchindex im Hintergrund nach. Bisher fand die semantische Suche nur
  vorinstallierte Prompts, und nach einer Inhaltsänderung auch diese nicht mehr.
  Dafür gehen neu auch die Texte selbst geschriebener Prompts an das
  Embedding-Modell; die Datenschutzerklärung nennt das. Neue Einträge im Index
  enthalten keinen Textauszug mehr. Bestehende Prompts erfasst ein Abgleich, der
  von Hand zu starten ist, sobald API und Celery-Worker aktualisiert sind.
- **Ältere Prompt-Versionen (EXAMCRAFT-390):** Wer eine Version aktiviert, die
  weniger Personen lesen dürfen als andere Versionen desselben Prompts, wird
  gefragt, ob diese auch eingeschränkt werden sollen. Bleibt nach dem Speichern
  oder Aktivieren eine Version für mehr Personen lesbar, weil man ihre
  Sichtbarkeit nicht einschränken darf, nennt die Oberfläche sie. `PATCH /api/v1/prompts/{id}/active`
  nimmt dafür optional `wider_versions` an (`ask`, `restrict`, `keep`); ohne die
  Angabe bleibt das Verhalten gleich.

- **Hinweis beim Speichern inaktiver Prompt-Versionen (EXAMCRAFT-396):** Der
  Editor nennt neu auch dann alle Versionen, die mehr Personen lesen dürfen,
  wenn die gespeicherte Version inaktiv ist, auch die aktive und neuere. Welche
  Versionen beim Speichern eingeschränkt werden, bleibt gleich.

- **Ungültige Prompt-ID (EXAMCRAFT-390):** Alle Prompt-Endpunkte antworten auf
  eine ID, die keine UUID ist, mit 404.

- **Browser-Übersetzung und Fehlerseite (EXAMCRAFT-183):** Die automatische
  Seitenübersetzung des Browsers ist abgeschaltet, weil sie Texte im DOM ersetzt
  und Seiten mit einem `removeChild`-Fehler abstürzen lassen kann. Die
  Fehlerseite empfiehlt neu das Neuladen und bietet dafür einen Knopf an.

- **Fortschritt springt am Ende nicht mehr auf 0 (EXAMCRAFT-105):** Endete eine
  Generierung genau während einer Statusabfrage, zeigte die Oberfläche kurz 0 %.
  Zustand und Fortschritt stammen jetzt aus derselben Abfrage.

- **Fragengenerierung: wartende und verlorene Aufträge (EXAMCRAFT-356):** Ein
  Auftrag, der nach langer Wartezeit fertig wird oder nach 3 Stunden als
  verloren gilt, erscheint nach einem Neuladen wieder im Panel und lässt sich
  im Fehlerfall wiederholen. Bisher zählte das Zeitfenster ab dem Start des
  Auftrags statt ab dem Ende. Wartet ein Auftrag länger als 2 Minuten, zeigt das
  Panel «Wartet auf den Start» statt eines Fehlers. «Erneut versuchen»
  erscheint nur noch, wenn der Auftrag tatsächlich fehlgeschlagen ist, und wird
  auch direkt nach einem Abbruch des Workers angenommen. Der wiederholte Auftrag
  ersetzt den fehlgeschlagenen auch nach einem Neuladen. Ist der Status kurz
  nicht lesbar, verbindet sich das Panel neu.

- **Fehlermeldungen nach einer Migration beim Start (EXAMCRAFT-366):** Führt die
  API beim Start selbst Migrationen aus, leitet sie Fehler danach weiterhin an
  Specula weiter. Bisher entfernte Alembic den Log-Handler bis zum nächsten
  Neustart. Scheitert eine solche Migration, steht das im Container-Log und in
  Specula, ohne den Text der Datenbankmeldung, der Personendaten enthalten kann.

- **Keine Datenbankinhalte im Log nach einer fehlgeschlagenen Migration
  (EXAMCRAFT-393):** Bricht der Start unter `AUTO_MIGRATE=true` oder in
  `docker-entrypoint.sh` wegen einer Migration ab, nennt das Container-Log
  Revision, Fehlertyp, SQLSTATE und Codestelle, aber nicht mehr den Text der
  Datenbankmeldung. Er kann Zeilenwerte wie E-Mail-Adressen enthalten. Die
  vollständige Meldung zeigt `alembic upgrade head`, von Hand ausgeführt.
  Verbindungsfehler bleiben im Klartext. Bricht eine Migration absichtlich mit
  einem Hinweis ab, steht dieser an der genannten Codestelle.

- **Hilfe-Widget (EXAMCRAFT-59):** Die Daumen unter einer Antwort haben jetzt
  einen Namen für Screenreader. Der Fehler eines Hinweises bleibt nicht mehr
  stehen, wenn die nächste Seite einen anderen Hinweis zeigt, und «Nicht mehr
  anzeigen» ist gesperrt, solange die Anfrage läuft.

- **«Nicht mehr anzeigen» im Hilfe-Widget (EXAMCRAFT-374):** Der Knopf meldet
  nach dem Speichern keinen Fehler mehr, der Hinweis verschwindet. Trifft die
  Antwort erst nach einem Seitenwechsel ein, bleiben der Hinweis der neuen
  Seite und das Hilfefenster stehen.

- **Versionsansicht der Prompts (EXAMCRAFT-58):** Die Versionen werden über
  die Prompt-ID geladen statt über den Namen. SuperAdmins sehen damit nicht
  mehr die Versionen eines gleichnamigen Prompts einer anderen Institution,
  und Namen mit `/`, `?` oder `#` führen nicht mehr zu einem Ladefehler. Der
  Endpunkt heisst jetzt `/api/v1/prompts/{prompt_id}/versions`.

- **Knopf «Versionen anzeigen» im Prompt-Editor (EXAMCRAFT-58):** Der Knopf
  hatte keine Funktion. Er öffnet jetzt die Versionsansicht in einem Dialog,
  ungespeicherte Änderungen im Editor bleiben erhalten.

- **Resultat-Import: keine E-Mail-Adresse mehr in alten Meldungen zu fehlenden
  Personen (EXAMCRAFT-364):**
  Früher gespeicherte Meldungen zu einer fehlenden Person konnten deren
  E-Mail-Adresse enthalten und erschienen immer auf Deutsch. Die API gibt
  dafür jetzt ebenfalls den übersetzten Satz mit dem Fehlercode
  `submissions_import_row_student_missing` aus. Die gespeicherten Einträge
  bleiben unverändert.

- **Resultat-Import: kein roher Fehlertext mehr in alten Meldungen
  (EXAMCRAFT-369):** Früher gespeicherte Zeilenfehler des entfernten
  CSV-Imports und des Moodle-API-Imports konnten den technischen Fehlertext
  samt importierten Werten enthalten. Die API gibt dafür jetzt den
  übersetzten Satz mit dem Fehlercode `submissions_import_row_unreadable` aus
  und lässt die Warnungen alter CSV-Importe weg.

- **Portfolio-Bewertung: Note und Fehlermeldung beim Anpassen (EXAMCRAFT-64):**
  Die Note hat jetzt dasselbe Dezimalzeichen wie die Prozentangabe daneben.
  Lehnt die API eine Anpassung ab, nennt der Dialog die Ursache und, wo
  möglich, das Kriterium, statt nur «Ungültige Kriterien-Überschreibung.».

- **MCP-Tool `knowledge-search` findet geteilte Dokumente (EXAMCRAFT-72):**
  Wer in `document_ids` ein geteiltes Dokument nennt, kann es jetzt
  durchsuchen; bisher kam «not found». Private Dokumente anderer bleiben auch
  mit `documents:read_all` gesperrt, Superuser durchsuchen weiterhin nur eigene
  Dokumente. Ohne Auswahl werden wie bisher nur eigene Dokumente durchsucht.
  Ungültige Werte in `document_ids` ergeben eine verständliche Fehlermeldung.

- **MCP-Tool `questions-generate` prüft `document_ids` und `question_count`
  (EXAMCRAFT-376):** Ist `document_ids` keine Liste von Ganzzahlen, kommt eine
  verständliche Fehlermeldung.
  Bisher kam ein technischer Fehler, oder Werte wie `false` und `0` führten
  ohne Hinweis zu einer Generierung aus allen eigenen Dokumenten. Ohne Auswahl
  werden wie bisher die eigenen verarbeiteten Dokumente verwendet. Ist
  `question_count` keine Ganzzahl ab 1, kommt die Fehlermeldung jetzt vor der
  Kontingentprüfung. `null` gilt als nicht angegeben (5 Fragen); bisher kam ein
  technischer Fehler. Werte über 20 werden wie bisher auf 20 begrenzt.

- **Nur noch eine aktive Prompt-Version (EXAMCRAFT-370):** Wer eine ältere
  Version aktiviert oder eine Inhaltsänderung speichert, deaktiviert damit alle
  anderen Versionen desselben Prompts. Bisher konnten mehrere aktiv bleiben,
  und die Fragengenerierung verwendete unter Umständen die falsche. Ist eine
  Version aktiv, die der Benutzer nicht bearbeiten darf, lehnt die API die
  Änderung mit `prompts_active_version_not_editable` ab.
- **Prompt-Upload prüft die Bearbeitungsrechte (EXAMCRAFT-372):** Wer beim
  Upload einen bestehenden Prompt als neue Version aktualisiert, braucht
  dieselben Rechte wie beim Bearbeiten im Editor. Die neue Version übernimmt
  Name, Besitzer und Sichtbarkeit und ist danach als einzige aktiv. Bisher
  entstand eine Version ohne Besitzer, die das Bearbeiten des Prompts
  blockierte. Scheitert eine Datei, werden die folgenden trotzdem verarbeitet.

- **Prompts aus Upload und KI-Assistent haben einen Besitzer (EXAMCRAFT-377):**
  Wer einen Prompt hochlädt oder im KI-Assistenten speichert, ist jetzt dessen
  Besitzer und kann ihn sehen, bearbeiten und aktivieren. Bisher konnten nur
  Superuser einen solchen Prompt ändern. Früher so angelegte Prompts bleiben
  unverändert. Das Löschen eines Prompts, der aus einer Sitzung des
  KI-Assistenten stammt oder dort als Vorlage diente, endet nicht mehr mit
  einem Fehler.

- **Fragengenerierung prüft die Prompt-Vorlage (EXAMCRAFT-385):** Die
  Generierung und die Wiederholung eines Auftrags verwenden nur noch Prompts,
  die der Benutzer lesen darf. Ist ein Prompt nicht sichtbar oder existiert er
  nicht, antwortet die API mit 404 `rag_prompt_unavailable`, und es entsteht
  kein Auftrag. Bisher liess sich mit der ID ein fremder privater Prompt
  verwenden. Das Formular ersetzt eine Vorlage, die nicht mehr verfügbar ist,
  durch die erste verfügbare.

- **System-Prompt des Dokument-Chats (EXAMCRAFT-355):** Der Prompt wird beim
  ersten Chat-Aufruf geladen statt beim Start der API. War die Datenbank beim
  Start nicht erreichbar, verwendete der Chat bisher bis zum Neustart den
  eingebauten Ersatz-Prompt. Jetzt versucht er es beim nächsten Aufruf erneut.

- **Portfolio-Bewertung: NUL-Zeichen beim Anpassen (EXAMCRAFT-371):** Enthält
  die Notiz oder eine Begründung ein NUL-Zeichen, antwortet die API mit 422
  `validation_error` statt mit 500. Der Dialog bittet dann, die Eingaben zu
  prüfen, statt einen späteren Versuch zu empfehlen.

- **Keine E-Mail-Adresse mehr im Log bei Konto-Löschung und Datenexport
  (EXAMCRAFT-304):** Nach einer Löschung stand die E-Mail-Adresse der
  gelöschten Person im Log und im Ergebnis des Celery-Tasks, ebenso im Log bei
  Datenexport, Löschantrag und Widerruf. Dort steht jetzt nur noch die User-ID.
  Bereits geschriebene Logs bleiben unverändert.

- **Neue Prompt-Version behält ihren Rang (EXAMCRAFT-378):** Ohne ausdrücklich
  gewählten Prompt entscheidet bei gleichem Vorrang die Nutzung aller Versionen
  eines Prompts für denselben Anwendungsfall. Bisher begann eine neue Version
  bei 0, und die Fragengenerierung wechselte nach einer Änderung im Editor oder
  per Upload unter Umständen unbemerkt zu einem anderen Prompt. Die Zähler der
  einzelnen Versionen bleiben unverändert. Die Standardauswahl kann sich mit dem
  Update einmal ändern, weil Prompts, die durch eine neue Version zurückgefallen
  waren, wieder vorrücken.

- **KI-Assistent für Prompts: keine fremden privaten Vorlagen mehr
  (EXAMCRAFT-379):** Als Beispiel oder Referenz dienen nur noch Prompts, die
  der Benutzer lesen darf. Bisher konnte der Inhalt privater Prompts anderer
  Benutzer, auch aus anderen Institutionen, in eine Sitzung gelangen. Eine
  nicht verfügbare Referenz lehnt die API mit
  `wizard_reference_prompt_unavailable` ab, auch beim Chatten und Generieren in
  einer laufenden Sitzung. Beispiele werden bei jedem Aufruf neu ausgewählt.

- **KI-Assistent für Prompts: angefangene Sitzungen werden geschlossen
  (EXAMCRAFT-386):** Ältere Sitzungen können Inhalte fremder privater Prompts
  enthalten. Beim Update werden deshalb alle angefangenen Sitzungen
  abgebrochen. Sie bleiben in der Liste und ihr Verlauf bleibt lesbar;
  Chatten, Generieren und Speichern lehnt die API mit
  `wizard_session_not_active` ab. Wer weiterarbeiten möchte, startet eine neue
  Sitzung. Beispiele und Referenztext werden nicht mehr in der Sitzung
  gespeichert, bestehende Kopien werden gelöscht. Dasselbe gilt für
  generierte Vorlagen, die in einer geschlossenen Sitzung nicht gespeichert
  wurden.

- **Erste Prompt-Version löschen (EXAMCRAFT-375):** Die übrigen Versionen
  bleiben eine Reihe, die Version mit der tiefsten Nummer wird zur ersten.
  Bisher zerfiel die Reihe in einzelne Prompts: Die Versionsansicht zeigte den
  Verlauf nicht mehr, und beim Aktivieren einer Version blieben andere aktiv.
  War die gelöschte Version die aktive, wird wie bisher keine andere aktiviert.
  Bereits zerfallene Reihen bleiben unverändert.

- **Datenschutztexte zu KI-Bearbeitung und Fragencheck (EXAMCRAFT-383):** Die
  Datenschutzerklärung (vier Sprachen) und die Subprozessoren-Liste nennen
  jetzt genau die Angaben, die an das KI-Modell gehen: Fragetyp und
  Schwierigkeit kommen hinzu, bei der KI-Bearbeitung auch die Sprache der
  Frage und die jeweilige Anweisung. Thema und Chatverlauf wurden nie
  übermittelt und sind gestrichen. Am Datenumfang ändert sich nichts.

- **Prompt-Suche zeigt nur lesbare Prompts (EXAMCRAFT-384):** Die semantische
  Suche findet nur noch Prompts, die der Benutzer auch direkt öffnen darf.
  Bisher prüfte sie nur die Institution, nicht die Sichtbarkeit (privat, Team).
  Die Treffer zeigen den aktuellen Stand der Prompts, gelöschte und deaktivierte
  erscheinen nicht mehr. Systemweite Prompts sind neu für alle auffindbar.

- **Gleichzeitige Änderungen an Prompts (EXAMCRAFT-387):** Ändern zwei Personen
  denselben Prompt praktisch gleichzeitig, prüft die API das Bearbeitungsrecht
  erneut, sobald die erste Änderung gespeichert ist. Speichern, Aktivieren,
  Deaktivieren und Löschen werden abgelehnt, wenn das Recht inzwischen fehlt.
  Bisher konnte ein Prompt, der gerade auf privat gestellt wurde, durch das
  Speichern einer anderen Person wieder für die Institution sichtbar werden.
  Wird die bearbeitete Version während der Anfrage ersetzt oder deaktiviert,
  meldet auch eine reine Änderung der Angaben den Versionskonflikt. Dasselbe
  gilt, wenn zwei Personen gleichzeitig die Sichtbarkeit ändern.

- **Veraltetes Formular überschreibt keinen Prompt mehr (EXAMCRAFT-387):** Hat
  jemand den Prompt geändert, seit er im Editor geöffnet wurde, lehnt die API
  das Speichern mit einem Versionskonflikt ab. Bisher ersetzte es die neuere
  Version und konnte einen inzwischen privaten Prompt wieder sichtbar machen.
  Andere API-Clients können dafür `expected_revision` und `expected_is_active`
  mitschicken.

- **Ältere Versionen eines privaten Prompts (EXAMCRAFT-387):** Wird die
  Sichtbarkeit eines Prompts eingeschränkt, gilt das beim Speichern auch für
  seine älteren Versionen, soweit der Benutzer sie bearbeiten darf. Bisher
  blieben sie für alle lesbar, die sie vorher sehen durften. Wechselt ein Prompt
  zu einem Team ohne Bezug zum bisherigen, werden die älteren Versionen privat,
  sofern der Benutzer sie danach noch bearbeiten darf.
  Bereits früher eingeschränkte Prompts zieht die Migration
  `ex390_restrict_old_versions` beim Update nach.

### CI

- Die Workflows des internen Repositorys installieren dieselbe feste
  uv-Version, und ein Ausfall von raw.githubusercontent.com allein bricht die
  Installation dort nicht mehr ab (EXAMCRAFT-381).
- GitHub Actions von Drittanbietern sind per Commit-SHA festgelegt, auch im
  Workflow dieses Repositorys. Er installiert neu eine feste uv-Version
  (EXAMCRAFT-392).
- Die Workflows verwenden neue Hauptversionen von `checkout`, `cache`,
  `setup-python`, `upload-artifact` und `setup-buildx-action`, die auf Node 24
  laufen (EXAMCRAFT-405).

## [1.24.0] - 2026-12-26

**Vor dem Update beachten:** Die Migration `ex50_display_timestamptz` sperrt
sieben Tabellen, während sie läuft. Ohne `AUTO_MIGRATE=true` ist
`alembic upgrade head` von Hand auszuführen. Ältere Versionen kennen die neue
Revision nicht: Mit `AUTO_MIGRATE=true` oder beim Aufruf von
`alembic upgrade head` brechen sie ab. Für einen Rückbau zuerst mit dem Code
von 1.24.0 `alembic downgrade ex132_drop_legacy_auth` ausführen, danach API
und Celery gemeinsam zurücksetzen.

### Changed

- **Health-Endpunkte (EXAMCRAFT-8):** `/health` antwortet nur noch mit
  `{"status": "ok"}`. `/api/v1/health` verlangt den Header `X-Health-Token`
  mit dem Wert der neuen Umgebungsvariable `HEALTH_CHECK_TOKEN`, sonst
  antwortet der Endpunkt mit 404. `/api/v1/rag/health` verlangt einen
  SuperAdmin, `/api/v1/documents/health` meldet nur noch den Status. Eigene
  Monitore und Docker-Healthchecks auf `/health` oder auf `/api/v1/health` mit
  Token umstellen. Die Entwicklungsrouten sind nur offen, wenn
  `ENVIRONMENT=development` ausdrücklich gesetzt ist; die mitgelieferten
  Compose-Dateien setzen die Variable.

- **`just dev` auf leerer Datenbank (EXAMCRAFT-220):** Das Rezept migriert die
  Datenbank, bevor die API startet, und legt danach Institution und Prompts an.
  Startet die API nicht, meldet es einen Fehler. Einen Admin-User legt es nicht
  mehr an: Die erste Person, die sich mit einer bestätigten Adresse der Domain
  anmeldet, wird Admin.

- **SQLAlchemy 2.1 (EXAMCRAFT-76):** SQLAlchemy steigt von 2.0 auf 2.1
  (`>=2.1.10,<2.2`). Der Datenbanktreiber bleibt psycopg2, eine Anpassung
  der `DATABASE_URL` ist nicht nötig. Alle Abhängigkeiten in
  `backend/requirements.txt` haben jetzt eine Obergrenze, damit ein Neubau
  des Images keine ungeprüfte Version mit Breaking Changes einspielt; ein
  Test prüft das.

- **`just deploy` nimmt Celery mit (EXAMCRAFT-350):** Celery folgt direkt auf
  die API, damit nach einer Migration nicht dauerhaft Worker mit altem Code
  weiterlaufen.
  Bei uncommitteten oder neuen Dateien bricht der Befehl vor dem Deploy ab.
  Manuelle Deploys schreiben den Commit als Label `GH_SHA` ins Image.
  `just deploy`, `just deploy-all` und `just verify-prod` melden einen Fehler,
  wenn API und Celery nicht belegbar auf demselben Commit laufen. Der
  GitHub-Token erscheint beim Deploy nicht mehr im Terminal.

### Removed

- **Prompt-Nutzungsdiagramm (EXAMCRAFT-50):** `PromptUsageChart` war über die
  Oberfläche nicht erreichbar und rief einen Endpunkt auf, den es nicht gibt.

- **Reste von Passwort-Reset und E-Mail-Verifikation (EXAMCRAFT-354):** Beide
  Abläufe liegen bei Zitadel. Entfernt sind die ungenutzten Versandmethoden in
  `email_service.py` und die Vorlagen `verification` und `password-reset` in
  `provision_subscribeflow_email.py`; ein erneuter Lauf des Skripts legt sie
  nicht mehr an.

### Fixed

- **Generierung bei langer Warteschlange (EXAMCRAFT-55):** Ein Auftrag, der
  noch nicht gestartet ist, gilt erst nach 3 Stunden als verloren statt nach
  25 Minuten. Zustellungen, die nie liefen, zählen nicht mehr zum Limit der
  Wiederholungen, und ein abgebrochener Auftrag wird nicht mehr als
  fehlgeschlagen überschrieben. Die Portfolio-Bewertung fragt den Stand nach
  einer 429-Antwort wieder ab, statt aufzugeben. Die Aufgabenanzeige meldet
  einen wartenden Auftrag weiterhin nach 120 Sekunden als nicht gestartet.

- **Text nach `<` im Export (EXAMCRAFT-351):** Aus `if (a<b) { … }` wurde beim
  Export `if (a`. Mit `markdown` 3.10.2 bleibt der Text vollständig.

- **Konto-Löschung ohne verknüpftes Login-Konto (EXAMCRAFT-305):** Löschantrag
  und Sofortlöschung antworten mit 409 `gdpr_deletion_account_not_linked`,
  statt eine Löschung zuzusagen, die nicht ausgeführt werden kann. Der Versuch
  wird im Audit-Log festgehalten, damit der Betrieb die Löschung von Hand
  bearbeiten kann.

- **Ungültige Rollennamen (EXAMCRAFT-81):** Der Dialog nennt die erlaubten
  Zeichen und sperrt «Speichern» bei einem ungültigen Namen. Die API antwortet
  mit 422 `admin_role_invalid_name` statt mit einem allgemeinen Fehler.

- **Kein Datenbankzugriff beim Import des RAG-Service (EXAMCRAFT-75):** Die
  Standard-Templates werden erst bei der ersten Verwendung geladen. Der
  Celery-Worker hält dadurch vor dem Fork keine offene Verbindung mehr.

- **Zeitangaben in Ortszeit (EXAMCRAFT-50):** Prüfzeitpunkt und Kommentare im
  Review sowie die Zeiten von Prompts, Chats und Wizard-Sitzungen lagen im
  Schweizer Sommer zwei Stunden, im Winter eine Stunde zu früh. Die
  betroffenen Spalten sind jetzt `timestamptz`, die API liefert die Zeit mit
  Offset. Die Migration schreibt die Tabellen neu und sperrt sie währenddessen.

- **Fehlerseite bei Renderfehlern (EXAMCRAFT-353):** Stürzt eine Seite beim
  Rendern ab, erscheint wieder die übersetzte Fehlerseite, und der Fehler wird
  ans Backend gemeldet. Bisher zeigte react-router seine englische
  Standardanzeige mit Stacktrace, und die Meldung blieb aus.

- **Aktionsmenü der Benutzerliste: Tastatur und Neuladen (EXAMCRAFT-362):**
  Beim Öffnen liegt der Fokus jetzt auf dem ersten Eintrag, Pfeiltasten, Home
  und End funktionieren damit auch im Browser. Tab schliesst das Menü und geht
  von der Zeile aus weiter. Lädt die Liste bei offenem Menü neu und verschiebt
  sich dabei die Zeile, schliesst sich das Menü, statt neben einer anderen Zeile
  stehen zu bleiben.

- **Aktionsmenü der Benutzerliste bleibt nach einer Suche offen
  (EXAMCRAFT-361):** Das Menü schloss sich bei jedem Scroll-Ereignis, auch bei
  jenem, das der Browser nach dem Kürzen der Liste auslöst. Es schliesst sich
  jetzt nur noch, wenn sich sein Auslöser dabei verschiebt.

- **Hinweis bei fehlender Berechtigung (EXAMCRAFT-359):** Wer eine Seite ohne
  Berechtigung öffnet, sieht jetzt «Zugriff verweigert» unter `/unauthorized`.
  Bisher landete man ohne Hinweis auf dem Dashboard.

- **Celery-Worker überlebt den Broker-Reconnect (EXAMCRAFT-357):** Celery 5.7
  legt die Control-Queue des Workers (`<hostname>.celery.pidbox`) exklusiv an.
  Nach einem Verbindungsabbruch hielt RabbitMQ die alte Verbindung samt Sperre
  noch offen, und der Worker beendete sich beim Reconnect mit
  `405 RESOURCE_LOCKED`. Der Worker legt jetzt bei jeder Verbindung
  eine eigene Control-Queue mit eindeutigem Namen an (`celery_control.py`).

- **Institutionswechsel (EXAMCRAFT-360):** Der Bearbeiten-Dialog zeigt nach
  dem Wechsel sofort die neue Institution und eine Erfolgsmeldung.

- **Resultat-Import: Zeilenfehler in der Sprache der Oberfläche
  (EXAMCRAFT-68):** Fehlt zu einem Versuch die Person, erschien die Meldung
  immer auf Deutsch. Sie trägt jetzt den Fehlercode
  `submissions_import_row_student_missing` und ist in alle vier Sprachen
  übersetzt.

### Security

- **Frontend-Abhängigkeiten (EXAMCRAFT-347, EXAMCRAFT-352):**
  `react-router-dom` steigt von 6 auf 7, dazu kommen neue Versionen von
  `axios`, `lodash`, `postcss` und mehreren indirekten Abhängigkeiten.
  `rehype-raw` entfällt, `react-scripts` steht neu unter `devDependencies`.
- **Backend-Abhängigkeiten (EXAMCRAFT-347, EXAMCRAFT-351):** Neue Versionen
  von `python-jose`, `pillow`, `markdown`, `python-dotenv`,
  `pydantic-settings`, `openai` und OpenTelemetry. `pydantic-ai` ist durch
  `pydantic-ai-slim[openai]` 1.107 ersetzt, `authlib` entfällt.
  `core/pyproject.toml` verlangt mindestens Python 3.11.5.

### CI

- Die Playwright-Vollsuite läuft bei jedem Push auf `develop` und `main` gegen
  einen vollständigen Stack (EXAMCRAFT-18).

## [1.23.0] - 2026-12-23

### Removed

- **Alter Login entfernt, Migration `ex132_drop_legacy_auth`
  (EXAMCRAFT-132):** Die Anmeldung läuft seit 1.16.0 über tessera/Zitadel;
  jetzt entfallen die Reste des früheren Logins. Die Migration löscht die
  Spalten `password_hash`, `password_reset_token`, `password_reset_expires`,
  `email_verification_token` und `email_verification_expires` der Tabelle
  `users` sowie die Tabellen `password_reset_tokens`,
  `email_verification_tokens` und `user_sessions`. **Destruktiv:** Das
  Downgrade stellt nur das leere Schema wieder her. Vor dem Update ein
  Datenbank-Backup erstellen und alle Dienste (API und Celery) gemeinsam
  aktualisieren, weil ältere Versionen die gelöschten Spalten erwarten.
- **Nicht mehr verwendete Umgebungsvariablen (EXAMCRAFT-132):**
  `JWT_SECRET_KEY`, `JWT_ALGORITHM`, `ACCESS_TOKEN_EXPIRE_MINUTES`,
  `REFRESH_TOKEN_EXPIRE_DAYS`, `GOOGLE_CLIENT_ID` und
  `GOOGLE_CLIENT_SECRET`. Die Variablen erst nach dem Update entfernen:
  Ältere Versionen starten in Produktion ohne `JWT_SECRET_KEY` nicht.
  `SECRET_KEY` bleibt: Daraus wird der Schlüssel für gespeicherte
  Zugangsdaten (z. B. Moodle-Tokens) abgeleitet, sofern
  `MOODLE_TOKEN_ENCRYPTION_KEY` nicht gesetzt ist.
- JWT-, Passwort- und Lockout-Code in `AuthService`, der Task
  `session_cleanup`, die Skripte `zitadel_bulk_import.py` und
  `provision_workshop_accounts.py` sowie die Abhängigkeit `passlib`
  (EXAMCRAFT-132).

### Changed

- **Sofortige Konto-Löschung verlangt einen frischen Login
  (EXAMCRAFT-132):** `DELETE /api/v1/gdpr/delete-account-now` nimmt keinen
  Parameter `password` mehr entgegen. Die Anmeldung darf höchstens 10 Minuten
  zurückliegen, sonst antwortet der Endpunkt mit 403 `auth_reauth_required`
  und schreibt einen Audit-Eintrag.
- **TOM-Anlage (EXAMCRAFT-132):** Der Abschnitt «Zugangskontrolle»
  beschreibt die Anmeldung über tessera/Zitadel und die serverseitige
  Sitzung statt Passwort-Hashes und JWT.
- **`just stop-volumes` fragt nach (EXAMCRAFT-338):** Das Rezept löscht die
  lokalen Daten erst nach der Eingabe `yes`. `--yes` oder
  `EXAMCRAFT_STOP_VOLUMES_YES=1` überspringen die Rückfrage; ohne Terminal
  und ohne diese Schalter bricht es ab.

### CI

- Die Tests laufen auch im Layout des öffentlichen Repositorys, in dem
  `backend/` und `frontend/` im Root liegen (EXAMCRAFT-345). Das Zeitlimit
  für «Test Backend» steigt von 15 auf 30 Minuten.

## [1.22.0] - 2026-12-15

### Added

- **Mehrfachauswahl als Fragetyp im Wizard (EXAMCRAFT-324, EXAMCRAFT-78):**
  `GET /api/v1/rag/question-types` liefert zusätzlich «Mehrfachauswahl»
  (`multiple_choice`, 4 Optionen, 2–3 richtig, Teilpunkte). Der
  Generierungs-Wizard hat einen eigenen Chip, eine eigene Template-Auswahl und
  eigene Template-Variablen; `RAGService.validateRAGRequest` akzeptiert den
  Typ, das eingebaute Fallback-Template liegt vor. Die Labels in
  Prompt-Editor und Template-Auswahl unterscheiden «Einfachauswahl» und
  «Mehrfachauswahl». Neue Migration `ex324_multi_choice_seed` (siehe
  «Changed»).
- **Resultate importieren: Drag & Drop im Datei-Schritt (EXAMCRAFT-326):** Der
  Datei-Schritt des Import-Dialogs hat eine Ablagefläche; es gilt eine Datei,
  nur JSON, dieselbe Prüfung (25-MB-Limit) wie bei der Dateiauswahl. Der
  Button «JSON-Datei wählen» bleibt bestehen. Texte in de/en/fr/it.

### Changed

- **Seed-Namenskonflikt bereinigt, Migration `ex324_multi_choice_seed`
  (EXAMCRAFT-324):** `default_prompt_multiple_choice` trug seit TF-403
  Einfachauswahl-Inhalt (`use_case=question_generation_single_choice`). Pro
  Institution mit so einer Zeile: eine vorhandene
  `default_prompt_single_choice` (anderer Datensatz) wird zu
  `default_prompt_single_choice_legacy` verschoben (kein Löschen), die
  Einfachauswahl-Zeile heisst danach `default_prompt_single_choice` (dieselbe
  `id`: `usage_count`, Versionen und Provenance `generation_metadata.prompt_id`
  bleiben gültig), und `default_prompt_multiple_choice` wird neu als
  Mehrfachauswahl-Template angelegt. Nur UPDATE/INSERT in einer Transaktion,
  idempotent; ohne Tabelle `prompts` (Core-only) ein No-op. Das Core-Dev-Seed
  setzt die Sichtbarkeit der Standard-Prompts auf `system` (System-Institution)
  bzw. `institution` statt `private`.
- **Dokumentenbibliothek: Team-Sichtbarkeit (EXAMCRAFT-323):** Karte und
  Kontextmenü zeigen für `team` das Team-Icon mit Tooltip «Team —
  `<Org-Unit>`». Im Dialog «Sichtbarkeit ändern» steht die Org-Unit-Auswahl
  direkt unter «Team». Keine Migration.

### Fixed

- **KI-Bewertung: Fehlerursache sichtbar, Retry und Einzel-Regrade
  (EXAMCRAFT-330):** Der Vorschlagstext nennt bei fehlgeschlagener
  Bewertung die Ursache (abgeschnittene oder leere Antwort, kein oder
  ungültiges JSON, Schemaverletzung mit Feldnamen), ohne Roh-Modellantwort
  und ohne Antworttext. Abgeschnittene oder unbrauchbare Antworten werden
  einmal mit doppeltem `max_tokens` wiederholt; `CLAUDE_GRADING_MAX_TOKENS`
  steht standardmässig auf 2048 (vorher 1024). Neu:
  `POST /api/v1/grades/{grade_id}/regrade` bewertet eine einzelne offene
  Antwort neu (Berechtigung `submissions:grade`, Mandantenprüfung, nie bei
  `manual_override`); die Review-Queue liefert `grading_failed` und zeigt
  Hinweis und Knopf «KI-Bewertung wiederholen». Keine Migration.
- **Review: Antworten der Studierenden wortgetreu (EXAMCRAFT-328):** Die neue
  Komponente `StudentAnswerText` zeigt `given_answer` als Plaintext
  (Monospace, `white-space: pre-wrap`) in Review-Queue und
  Submission-Detail; Einrückung, `__init__` und Sonderzeichen bleiben erhalten.
  Der Reflow aus TF-430 gilt nur noch für abgeflachte Antworten ohne
  Zeilenumbruch. Die Daten in der DB bleiben unverändert.
- **Auswertungen: Markdown im Fragetext der Tabelle «Pro Frage»
  (EXAMCRAFT-327):** Der Fragetext läuft über `renderInlineMarkdown`, der
  Tooltip zeigt bereinigten Klartext (`markdownToPlainText`); die
  Fragen-Filter-Beschriftungen der Review-Queue enthalten keine rohe
  Markdown-Syntax mehr.
- **Prüfungskomponist: Markdown im Fragetext (EXAMCRAFT-325):**
  `ExamQuestionsPanel` und die Vorschlagsliste der Auto-Zusammenstellung
  (`QuestionPoolPanel`) rendern den Fragetext inline statt mit rohen
  Überschriften-Zeichen und Zeilenumbrüchen.

## [1.21.0] - 2026-12-14

### Added

- **Git-Import: Compliance-Texte nach DPO-Entscheid (EXAMCRAFT-290):**
  GitHub wird für den Git-Import nicht als Subprozessor geführt (Datenquelle,
  ausschliesslich lesend). Die TOM-Anlage nennt die Schutzmassnahmen, die
  Datenschutzerklärung (de/en/fr/it) hat einen Abschnitt «Git-Import»; Stand
  Dezember 2026.

- **Git-Import: Datenschutz-Review, Benutzerdoku und E2E-Test (EXAMCRAFT-278):**
  Das Löschen eines importierten Dokuments entfernt dessen Herkunftsangaben
  (Dateipfad, Dokument-ID) jetzt auch aus dem zugehörigen Import-Job
  (`results`, `selected_paths`); Jobs, die noch laufen, bleiben unverändert.
  Die Benutzerdokumentation (de/en/fr/it) beschreibt Ablauf, Dateitypen und
  Limits, ein Playwright-Test deckt den Happy Path ab (GitHub-Endpunkte
  gemockt). Keine Migration.

- **Code-Dateien und Notebooks als Text verarbeiten (EXAMCRAFT-276):** Neben
  Dokumenten werden Quelltexte (`.py`, `.java`, `.kt`, `.js`, `.jsx`, `.ts`,
  `.tsx`, `.c`, `.h`, `.cpp`, `.hpp`, `.cs`, `.go`, `.rs`, `.rb`, `.php`, `.sql`,
  `.sh`, `.html`, `.css`, `.json`, `.yml`, `.yaml`, `.toml`) und Jupyter-Notebooks
  (`.ipynb`) akzeptiert; es gibt keinen Code-Parser. Code wird zeilenweise mit
  erhaltener Einrückung gechunkt, Notebooks werden zu Text aus Markdown- und
  Code-Zellen (ohne Ausgaben und Binärdaten). Jeder Chunk trägt Dateipfad,
  Sprache und Zeilenbereich; die Fragengenerierung nennt sie im Quellenkontext.
  Binär- und Fremddateien werden weiterhin abgelehnt. Keine Migration.

- **Git-Import: Repo-Herkunft in Dokumentliste und Quellenbezug (EXAMCRAFT-277):**
  Git-Dokumente zeigen in Karten- und Tabellenansicht Repository, Commit und
  Dateipfad als Link auf GitHub (an den Commit gebunden); hochgeladene Dokumente
  bleiben unverändert. Der Quellenbezug einer Frage in der Vorschau nennt zusätzlich
  den Dateipfad (`source_documents[].source` im Detail-Endpunkt der freigegebenen
  Fragen). Links werden nur für `https://github.com/<owner>/<repo>` erzeugt.
  Texte in de/en/fr/it.
- **Git-Import: gewählte Repo-Dateien als Dokumente importieren (EXAMCRAFT-275):**
  Die im Dateibaum gewählten Dateien werden mit einer Sichtbarkeit (privat, Team,
  Institution) asynchron importiert (`POST /api/v1/documents/git/import` mit 202,
  Fortschritt über `GET /api/v1/documents/git/import/{job_id}`). Ein Celery-Task
  klont das Repository einmal, legt je Datei ein normales Dokument an und startet
  die bestehende Chunk- und Embedding-Verarbeitung. Eine fehlerhafte Datei
  (nicht unterstütztes Format, zu gross, Kontingent) bricht den Rest nicht ab und
  erscheint pro Datei im Ergebnis. Pro Dokument werden Repo-URL, Branch,
  Commit-SHA und Pfad gespeichert (`documents.source_info`, einmaliger Snapshot).
  Unterstützt sind die Dokumentformate PDF, DOC, DOCX, TXT und MD; die Limits aus
  EXAMCRAFT-274 gelten weiter. Neue Migration `ex275_git_import` (Tabelle
  `git_import_jobs`, Spalte `documents.source_info`).
- **Git-Import: Repository-URL prüfen und Dateibaum anzeigen (EXAMCRAFT-274):**
  Auf der Dokumente-Seite kann eine öffentliche GitHub-URL eingegeben werden
  (`POST /api/v1/documents/git/inspect`, Berechtigung `create_documents`).
  Das Backend klont das Repository flach in ein temporäres Verzeichnis, liefert
  den Dateibaum mit Vorauswahl (Dokumente und Quelltext) und löscht den Klon
  wieder. Nur `https://github.com`, keine Zugangsdaten; Limits für Grösse,
  Dateianzahl, Dateigrösse und Laufzeit sowie die Zahl gleichzeitiger Klone über
  `GIT_IMPORT_*`; der Klon läuft ohne Checkout. Klon und Dateibaum teilen sich ein
  Zeitbudget. Der Import der
  ausgewählten Dateien folgt separat. Die Runtime-Images brauchen `git`
  (`Dockerfile.fly`, `Dockerfile.production`).
- **Semantische Ähnlichkeitssuche über Fragen (EXAMCRAFT-16):** Genehmigte
  Fragen werden in einer eigenen Qdrant-Collection `questions` indiziert
  (nur IDs im Payload). `GET /api/v1/exams/approved-questions/{id}/similar`
  liefert ähnliche Fragen der eigenen Institution, Sichtbarkeit und Status
  werden gegen die Datenbank geprüft. Die Vorschau im Prüfungskomponisten
  zeigt sie auf Wunsch an. Der Index wird nach Genehmigung, Archivierung,
  Rückzug und Löschung per Celery nachgeführt;
  `scripts/backfill_question_index.py` baut ihn für Bestandsfragen auf.
  Ohne Premium/Qdrant antwortet der Endpunkt mit 503.
- **HK-Abdeckungsbericht pro Rahmenwerk (EXAMCRAFT-17):** Ein Bericht zeigt
  pro Kompetenzrahmenwerk, wie viele Handlungskompetenzen durch Fragen
  abgedeckt sind; nicht zugeordnete Fragen stehen in einer eigenen Zeile.
- **Dokumentbibliothek: Typ «Code», Fehlertexte, Code-Upload (EXAMCRAFT-283,
  EXAMCRAFT-284):** Neue MIME-Familie `code` im Filter (`mime_family=code`),
  Übersetzungen für `content_too_large` und `ocr_engine_failure`, der
  Upload-Dialog akzeptiert Code-Endungen und `.ipynb`; Vorschau und Download
  liefern Text statt des internen Routing-MIME-Typs.
- **Portfolio-Bewertung: Owner-Regel, Stellvertretung, Admin-Lesezugriff
  (EXAMCRAFT-61):** Zuständig ist die hochladende Lehrperson (`created_by`);
  Kolleginnen derselben Institution erhalten 404. Neue opt-in Permission
  `portfolio_assessments:read_all` (nicht automatisch in der Rolle `admin`)
  für lesenden Zugriff auf alle Assessments der Institution.
  `POST /api/v1/portfolio-assessments/{id}/transfer` überträgt ein
  Assessment an eine andere Lehrperson. Das GitHub-Token ist löschbar.
  Migration `ex61_assessment_owner` (siehe Hinweis unten).
- **DSGVO-Export: Profilbild und `avatar_url` (EXAMCRAFT-186):**
  `user_profile.avatar` enthält zusätzlich `avatar_url` sowie das gespeicherte
  Bild als Base64 (`encoding`, `data`).
- **Audit-Log beim CSV-Notenexport (EXAMCRAFT-187):** Der Export der
  Portfolio-Bewertung schreibt den Eintrag `export_grades` (nur Metadaten);
  ohne Eintrag schlägt der Export fehl (`portfolio_export_audit_failed`).
- **Sammelfreigabe nur für gewählte, angesehene Bewertungen (EXAMCRAFT-49):**
  `POST /grades/bulk-approve` verlangt `grade_ids`; die Freigabe allein nach
  Confidence-Schwelle entfällt (`confidence_min` ≥ 0,5 nur als Zusatzfilter).
  Neue Spalten `grades.viewed_at` und `grades.viewed_by` (Migration
  `ex49_grade_viewed`); bestehende Vorschläge gelten als nicht angesehen.
  Die Tarifprüfung `llm_grading` wird serverseitig durchgesetzt
  (402 `auswertung_llm_grading_not_in_tier`).

### Changed

- **Moodle-Rückmeldung ohne KI-Begründung (EXAMCRAFT-52):** Der Kommentar
  enthält nur die Notiz der Lehrperson, nie die KI-Begründung (EU AI Act
  Art. 50). Neu-Bewerten behält die Notiz der Lehrperson.
- **Ops-Chat minimiert Tool-Ergebnisse (EXAMCRAFT-54):** Dokumenttitel,
  User-IDs, Celery-Argumente und Stripe-IDs werden vor dem LLM-Call
  pseudonymisiert oder entfernt; die MCP-Tools selbst bleiben unverändert.
- **Git-Import: Aufbewahrung (EXAMCRAFT-291, EXAMCRAFT-296):** Beendete
  Import-Aufträge werden nach 90 Tagen gelöscht (Celery-Beat täglich 03:30);
  neue Audit-Einträge enthalten keinen Dateipfad.

### Fixed

- **Portfolio-Klassifikation: Teilfehler sichtbar, transiente Fehler
  wiederholt (EXAMCRAFT-309):** Ein Batch wird bei 429, 408, 5xx und
  Verbindungsabbruch einmal wiederholt, jeder Versuch innerhalb des
  Zeitbudgets. `files_done` zählt nur erfolgreiche Batches, `files_failed`
  kommt aus dem `error_log`, der nach jedem Batch geschrieben wird. Das
  Job-Panel zeigt «Abgeschlossen mit Fehlern»; der Job-Status bleibt
  `completed`. Der `error_log` enthält nur Fehlertyp, HTTP-Status und
  Ursachenkette, keine Eingabetexte.
- **Portfolio-Auftragsliste: «Abgeschlossen mit Fehlern» (EXAMCRAFT-312):**
  Die Liste zeigt bei Teilfehlern die Zahl fehlgeschlagener Dateien statt
  «Abgeschlossen». Keine Migration.
- **Portfolio-Klassifikation: JSON-String-Liste und Zeitbudget
  (EXAMCRAFT-308):** Eine als JSON-String gelieferte Liste lässt den Batch
  nicht mehr scheitern; ein Batch macht genau einen Call.
- **Portfolio-Bewertung: Abbruch bei `max_tokens` (EXAMCRAFT-62):** Eigener
  Job-Code `portfolio_grading_output_truncated` statt Schemafehler.
- **Portfolio: Archiv-Upload streamen (EXAMCRAFT-307):** Das Archiv wird nicht
  mehr in den Speicher gelesen; Speichermangel ergibt
  `portfolio_ingestion_archive_too_large`.
- **Seed auf frischer DB (EXAMCRAFT-286, EXAMCRAFT-295)** und Git-Import:
  `.rst` nicht mehr vorausgewählt (EXAMCRAFT-292); Zitadel `NOT_FOUND` als
  String akzeptiert (EXAMCRAFT-152).

### Security

- **Konto-Löschung entfernt Qdrant-Daten (EXAMCRAFT-205, EXAMCRAFT-298,
  EXAMCRAFT-299):** Dokument-Chunks und Prompt-Vektoren werden entfernt;
  fehlgeschlagene Löschungen werden persistiert und per Celery wiederholt
  (neue Tabellen `pending_vector_deletions`,
  `pending_prompt_vector_deletions`).
- **Löschung ohne `zitadel_sub` bricht ab (EXAMCRAFT-154):**
  `ZitadelMissingSubError`, lokal bleibt alles unverändert.
- **Alt-Avatar-URLs bereinigt (EXAMCRAFT-36):** Migration
  `ex36_clear_legacy_avatar_url` leert ungeprüfte `users.avatar_url`-Werte
  (nicht umkehrbar).
- **Portfolio-Bewertung loggt unbekannte `criterion_id` nicht roh
  (EXAMCRAFT-63).**

### CI

- Wächter für stille pytest-Config und veraltete Required Checks
  (EXAMCRAFT-254, EXAMCRAFT-255), Backend-Leak-Audit als serieller Job
  (EXAMCRAFT-282, EXAMCRAFT-300), Prüfung auf Attribution-Zeilen in Commits
  und PR-Texten (EXAMCRAFT-256), Test-Fixtures ohne feste IDs (EXAMCRAFT-83).

### Migrations

Sechs neue Migrationen (linear, ein Head `ex49_grade_viewed`):
`ex275_git_import`, `ex36_clear_legacy_avatar_url`, `ex298_pending_vec_del`,
`ex299_pending_prompt_vec`, `ex61_assessment_owner`, `ex49_grade_viewed`.
Produktion läuft mit `AUTO_MIGRATE=true`: `ex61_assessment_owner` bricht ab,
wenn `portfolio_assessments.created_by IS NULL` existiert.

## [1.20.0] - 2026-12-06

### Added

- **Heartbeat-Logs für Celery-Worker und Beat (SPECULA-29):** Beat plant
  alle 60 s den Task `tasks.maintenance_tasks.worker_heartbeat`, den ein
  Worker ausführt und als `specula_signal_type=worker_heartbeat` loggt.
  Der Beat-Prozess loggt zusätzlich `beat_heartbeat`. So lässt sich ein
  toter Scheduler von einem toten Worker unterscheiden. Der
  Specula-Log-Handler leitet neben ERROR+ nur noch Records mit einem
  Heartbeat-Signaltyp weiter. Die Records enthalten keine
  personenbezogenen Daten (#532).

## [1.19.0] - 2026-12-02

### Added

- **Frageneigenschaften ohne Expertenmodus bearbeiten (EXAMCRAFT-273,
  Teil 2):** Schwierigkeit, Bloom-Stufe, LN-Stufe und geschätzte Zeit sind
  in der Review-Detailansicht in einem eigenen Block bearbeitbar. `ln_level`
  (1 bis 4) ist im Edit-Request und im Request für neue Versionen
  zugelassen (#529).

### Fixed

- **Punkte-Prüfung nutzt die Gesamtpunktzahl aus dem Fragetext
  (EXAMCRAFT-273, Teil 1):** Abzüge mit vorangestelltem Minus zählen nicht
  mehr als Kriterienpunkte, die Gesamtpunktzahl aus dem Fragetext hat
  Vorrang vor dem Richtwert (#528).

### CI

- Mirror-Workflow: Benachrichtigung per E-Mail bei Fehlschlag und
  wöchentlicher Token-Prüflauf mit Runbook zu `MIRROR_GITHUB_TOKEN`
  (#525, #526). Release-Workflow setzt die Git-Identität vor dem
  öffentlichen Tag (#524).

### Changed

- **Celery/kombu 5.7, RabbitMQ-4-Workaround entfernt (EXAMCRAFT-65,
  ersetzt den Workaround aus #50):** Celery 5.4.0 → 5.7.0, kombu
  5.4.0 → 5.7.0, amqp 5.2.0 → 5.4.2 und redis 5.0.1 → 7.4.0 (Minimum
  6.4.0 über `kombu[redis]`) in `requirements.txt` und
  `Dockerfile.flower`; `core/pyproject.toml` verlangt `celery>=5.7.0`,
  `core/uv.lock` ist nachgezogen. kombu 5.7 legt Pidbox-, Control- und
  Event-Queues exklusiv an; die Zeile
  `deprecated_features.permit.transient_nonexcl_queues = true` in
  `infra/rabbitmq/rabbitmq.conf` entfällt. Rollout: zuerst Worker, Beat
  und Flower auf 5.7 deployen, erst danach den Broker neu starten. Alte
  Clients ohne die Zeile scheitern sonst am RabbitMQ 4 beim Declare der
  Queues (Restart-Loop).

## [1.18.0] - 2026-11-30

### Added

- **Fragen-Versionen:** Der Inhalt einer Frage lebt in der neuen Tabelle
  `question_versions` (Version 1 für alle bestehenden Fragen). Jede
  Version hat einen eigenen Review-Workflow, `current_approved_version_id`
  zeigt auf die gültige Version. Neu sind Leserouten für Versionsliste und
  Einzelversion, ein gemeinsamer Query-Builder für Katalog und Pool, die
  Review-Oberfläche für Versionen, Massenaktionen und der Filter «Neue
  Version» (EXAMCRAFT-192, 189, 194, 201, 190, 202, 195, 204).
- **Prüfungen pinnen die Fragen-Version:** `exam_questions.question_version_id`
  ist `NOT NULL`. Export, Bewertung und Statistik lesen die gepinnte Version.
  Im Prüfungsentwurf lassen sich neue Versionen vergleichen und übernehmen.
  Bei Prüfungen mit Abgaben wird nach dem Umhängen asynchron über Celery
  neu bewertet, ohne 0-Punkte-Stubs; Stand und «Wiederholen» sind nach
  Reload sichtbar. «Zurück auf Entwurf» ist bei Abgaben gesperrt
  (EXAMCRAFT-198, 199, 197, 200, 206, 212, 214, 265).
- **KI-Assistent in der Review (Premium):** KI-Vorschlag pro Block als
  Wort-Diff, regelbasierter und LLM-gestützter Fragencheck mit Hinweisliste,
  Chat-Panel mit Schnellaktionen, als Seitenspalte mit Expertenmodus.
  Tarif-Gate und Kontingent «KI-Anfragen pro Monat» mit atomarer
  Reservierung und Sweep für verwaiste Plätze; neue Tabelle
  `ai_edit_reservations` (EXAMCRAFT-227 bis 232, 242, 247, 248, 260, 266,
  267, 270).
- **Aufgaben-Ansicht** im Fragenkatalog mit Schnellfilter-Kacheln und
  Massenaktionen; gemeinsame Fragenzeile und Filterleiste mit URL-Zustand;
  Metadaten-Stelle am Fragenkopf (EXAMCRAFT-203, 195, 191).
- **Gateway-Absicherung:** Smoke-Test pro LLM-Gateway-Alias und Abgleich
  der Aliase mit dem Gateway (EXAMCRAFT-259, 257).
- Runbook zur Verifikation der Migrationskette `ec168` bis `ex214`
  (EXAMCRAFT-271).

### Changed

- **`question_reviews` ohne Inhaltsspalten:** Die 18 Inhaltsspalten
  (Text, Optionen, Antwort usw.) sind entfernt, der Inhalt kommt aus der
  effektiven Version. **Destruktive Migration** `ex207_drop_qr_content`;
  vorher ein Backup ziehen (EXAMCRAFT-217, 207).
- Der Datenexport (DSGVO) enthält Fragen, Dokumente, Prüfungen und das
  vollständige Audit-Log, skaliert bei grossen Audit-Logs und markiert
  Teilexporte im Audit-Eintrag (EXAMCRAFT-249, 250, 251, 253).
- Bearbeitungsrechte im Review-Frontend entsprechen dem Backend
  (`edit_questions`) (EXAMCRAFT-269).
- Fragetext-Limit 20000 Zeichen, wie beim KI-Assistenten (EXAMCRAFT-261).
- CI: Core-Job aufgeteilt, Pfadfilter, parallele Backend-Tests mit eigener
  DB pro Worker, Sammelstatus `CI gate` (EXAMCRAFT-216, 218, 244, 246).

### Fixed

- Exportierte Prüfungen sind per persistentem Marker gegen Löschen
  gesichert, der Export-Button ist bei Entwürfen deaktiviert, und eine
  exportierte Prüfung lässt sich auf «Entwurf» zurücksetzen
  (EXAMCRAFT-4, 8, 9).
- Strukturierte LLM-Ausgabe ohne `tool_choice` für Claude 5.5
  (EXAMCRAFT-258); leerer KI-Vorschlag wird wiederholt (EXAMCRAFT-266).
- Review: Vorschau zeigt Choice-Optionen lesbar, Warnung bei
  ungespeichertem Entwurf auch bei Browser-Zurück (EXAMCRAFT-263, 264).
- Backup: fehlende Manifest-Tabellen bei der Zeilenzählung überspringen
  (EXAMCRAFT-213).

### Migrations

Zehn Migrationen, in Produktion mit `AUTO_MIGRATE=true` beim Start
(`ec192`, `ec189`, `ec206`, `ec211`, `ec228`, `ex8`, `ex217`, `ex247`,
`ex207`, `ex214`). Die Kette ist gegen eine Wegwerf-DB verifiziert
(`docs/superpowers/runbooks/2026-11-30-migrationskette-ec168-ex214-verifikation.md`).
`ex207` löscht Spalten, die Abbruchschutzprüfungen von `ec206` und `ex207`
stoppen den Start bei Daten ohne Version.

## [1.17.0] - 2026-11-22

### Added

- **Profilbild:** Das Bild des Identity Providers wird beim Login in
  das Konto kopiert (normalisiert, quadratisches PNG) und lässt sich im
  Profil durch ein eigenes Bild ersetzen oder entfernen. Ein
  hochgeladenes Bild wird vom Login-Sync nie überschrieben. Neue
  Migration `ec168_user_avatar_storage` (additiv, vier nullable Spalten
  in `users`), neue Abhängigkeit `pillow` (EXAMCRAFT-168, #437).
- **CSV-Notenexport der Portfolio-Bewertung** (Premium): Endpunkt und
  Service für den Export der Noten einer Bewertung; neuer
  Response-Header `X-Portfolio-Export-Excluded` (EXAMCRAFT-69, #441).

### Changed

- **Genehmigte Fragen sind inhaltlich gesperrt:** Änderungen an Text,
  Optionen, Antwort, Erklärung, Schwierigkeit, Bloom-Stufe und Zeit
  liefern `409 review_question_locked_approved`. Sichtbarkeit und
  Organisationseinheit bleiben änderbar. Übergangslösung bis zur
  Versionierung (EXAMCRAFT-171, EXAMCRAFT-172, #443).
- DSGVO-Export enthält die Metadaten des Profilbilds (#437).
- Compliance: Profilbild in Datenschutzerklärung, TOM 5 und AVV §12
  aufgenommen, Subprozessor-Beschreibung um den serverseitigen Abruf
  der Bild-URL ergänzt (EXAMCRAFT-185, #444).

### Fixed

- Zitadel-Bulk-Import gegen Prod lauffähig: Pflichtfeld `timeout`,
  bereits vorhandene Org `examcraft` zählt nicht mehr als Fehler,
  Fehlerausgabe ohne Personendaten (#435).
- Fehlende Übersetzung `gradeStatus.proposed` im Abgabe-Fenster der
  Portfolio-Bewertung ergänzt (#440).

## [1.16.0] - 2026-11-18

### Added

- **Ein Login über tessera/Zitadel:** Die Anmeldung läuft über den
  zentralen Identity Provider (OIDC mit Server-Session), die alten
  Login-Masken sind zurückgebaut. Das Frontend ist auf den neuen Ablauf
  umgestellt, inklusive des Links «Mit anderem Konto anmelden» und
  sichtbarer Auth-Fehler auf der Login-Seite (EXAMCRAFT-120 bis
  EXAMCRAFT-126, EXAMCRAFT-135, EXAMCRAFT-143).
- **MCP-OAuth über Zitadel:** Neue Permission `mcp:use`; die Rolle wird
  per Migration angelegt (EXAMCRAFT-127, EXAMCRAFT-140).
- **DSGVO-Löschung und Export beziehen Zitadel-User ein:** Beim Löschen
  wird auch der Zitadel-User entfernt. Die Health-Prüfung überwacht die
  Zitadel-Konfiguration (EXAMCRAFT-128, EXAMCRAFT-134).
- **Bulk-Import-Skript und Cutover-Runbook** für die Migration der
  bestehenden Benutzer nach Zitadel (EXAMCRAFT-130).
- **`just verify-prod`:** Gleicht pro Fly-App die gesetzten Secrets mit
  `infra/required-secrets.toml` ab, ohne Werte zu lesen (EXAMCRAFT-86).
- **Release-Notes-Gate** für die «Was ist neu»-Einträge (EXAMCRAFT-89).

### Changed

- Neue Spalte `users.zitadel_sub` und Tabelle `auth_sessions`
  (Migrationen EXAMCRAFT-121, EXAMCRAFT-125, EXAMCRAFT-127; additiv).
- Generation-Job-Zustand in einem Modul gebündelt (EXAMCRAFT-88).
- Compliance: tessera/Zitadel als Subprozessor in Datenschutzerklärung,
  TOM 5 und AVV §12 (EXAMCRAFT-131).

### Fixed

- Impersonation setzt nach dem Step-up fort; Login-Feinschliff nach der
  Cookie-Session-Umstellung (EXAMCRAFT-139, EXAMCRAFT-144).
- Eigener Fehlercode `account_not_migrated` statt `email_conflict`
  (EXAMCRAFT-142).
- Kein WebSocket-Reconnect bei abgelaufener Session (EXAMCRAFT-136).
- Der Rollen-Seed füllt handgemachte Rollen nicht mehr auf
  (EXAMCRAFT-140, EXAMCRAFT-150).
- **«Was ist neu» zeigt wieder die aktuelle Version:** Die Einträge für
  1.12.0 bis 1.15.1 sind nachgetragen, in Deutsch, Englisch, Französisch
  und Italienisch (EXAMCRAFT-90).

## [1.15.1] - 2026-10-30

### Changed

- **Aussagekräftige Fragetitel im ILIAS-Export:** Fragen erscheinen
  nach dem Import in ILIAS mit Nummer und Thema, zum Beispiel
  «01 – Hobelarten», statt nur als «Frage 1», «Frage 2». Ohne
  hinterlegtes Thema bleibt der bisherige Titel erhalten.

## [1.15.0] - 2026-10-23

### Added

- **Tarifgrenzen vorab sichtbar:** Aktionen in der Auswertung, die der
  aktuelle Tarif nicht umfasst, erscheinen von Anfang an deaktiviert,
  mit einem Hinweis, ab welchem Tarif sie verfügbar sind. Bisher wurden
  sie angeboten und erst beim Ausführen abgelehnt.
- **Standardtexte in der App-Sprache:** Eingebaute Texte von
  Bedienelementen wie «Schliessen» oder Tabellen-Seitenangaben folgen
  jetzt der gewählten Sprache (Deutsch, Englisch,
  Französisch, Italienisch). Deutsch erscheint in Schweizer
  Orthografie.

### Changed

- **Weniger Personendaten in KI-Anfragen:** Vor jeder Anfrage an ein
  KI-Modell werden E-Mail-Adressen, AHV-Nummern und die Namen der
  betroffenen Lernenden entfernt. Das gilt für alle KI-Funktionen, auch
  für die Korrektur. Importierte Moodle-Versuche speichern keine
  E-Mail-Adresse mehr als Kennung; bestehende Kennungen werden beim
  Update umgewandelt.
- **Keine automatische Newsletter-Anmeldung:** Wer die E-Mail-Adresse
  bestätigt, wird nicht mehr automatisch für den Newsletter angemeldet.
- **Prüfung der KI-Anbindung beim Start:** Server und Hintergrunddienste
  prüfen beim Start, ob alle benötigten KI-Modelle freigeschaltet sind,
  und melden fehlende Freigaben sofort statt erst bei der ersten
  Anfrage.

### Fixed

- **Lesbare Musterlösungen:** Bei Freitextfragen mit gegliederter
  Musterlösung oder Punkteraster erschien in der Fragen-Review teilweise
  roher JSON-Text. Musterlösung und Bewertungskriterien werden jetzt als
  formatierter Text angezeigt.
- **Tarifgrenzen durchgesetzt:** Sammelfreigabe im Fragen-Review und
  eigene Notenmodelle sind wie vorgesehen nur in den Tarifen verfügbar,
  die sie enthalten.
- **Startzeit laufender Generierungen:** Die Liste der laufenden
  Generierungen zeigte die Startzeit um eine bzw. zwei Stunden zu früh
  an.
- **Letzte Anmeldung im Profil:** Das Profil zeigt unter «Letzte
  Anmeldung» wieder die Anmeldung vor der aktuellen Sitzung.
- **Seitenwechsel in der Dokumentbibliothek:** Ein Link auf eine
  bestimmte Seite der Dokumentbibliothek oder ein Neuladen der Seite
  sprang auf Seite 1 zurück.
- **Fehlermeldungen beim Import:** Schlägt ein Import fehl, erscheint
  eine verständliche Meldung statt technischer Fehlerdetails.
- **Barrierefreiheit im Fragen-Assistenten:** Die Auswahl des
  Kompetenzrahmens ist für Screenreader korrekt beschriftet.

## [1.14.0] - 2026-10-01

### Added

- **Portfolio-Bewertung:** Lehrpersonen können Portfolios von
  Lernenden mehrphasig bewerten lassen. Templates mit Phasen und
  Bewertungskriterien lassen sich anlegen und bearbeiten. Portfolios
  werden als ZIP-Datei hochgeladen oder aus einem GitHub-Repository
  importiert. Die KI schlägt vor, welche Datei zu welcher Phase gehört.
  Die Lehrperson prüft und korrigiert diese Zuordnung und bestätigt sie.
  Danach bewertet die KI jede Phase anhand der Kriterien. Die Lehrperson
  übernimmt jedes Phasenergebnis oder passt es an. Die Gesamtpunkte sind
  bis dahin als vorläufiger KI-Vorschlag gekennzeichnet. Eine Note
  erscheint erst, wenn alle Phasen geprüft sind. Eine abgebrochene
  Bewertung lässt sich fortsetzen. Die Funktion muss pro Rolle
  freigeschaltet werden.
- **Passwort zurücksetzen:** Wer das Passwort vergessen hat, kann per
  E-Mail einen Link anfordern, der eine Stunde gültig ist und nur
  einmal funktioniert. Nach dem Zurücksetzen werden alle bestehenden
  Anmeldungen beendet.
- **Kennzeichnung von KI-Inhalten:** Von der KI erzeugte oder
  vorgeschlagene Inhalte sind in der Oberfläche und in den Exporten als
  solche gekennzeichnet, z. B. im Fragen-Review, in der Prüfungsansicht,
  bei der Korrektur, in den Chats und im Prompt-Assistenten.

### Changed

- **Fragengenerierung mit wenig Material:** Reicht das ausgewählte
  Material voraussichtlich nicht für die gewünschte Anzahl Fragen,
  erscheint vor dem Start ein Hinweis. Die Liste der laufenden
  Generierungen zeigt, wie viele der angeforderten Fragen erzeugt
  wurden. Fortschritts- und Fehlermeldungen erscheinen in der
  eingestellten Sprache der Oberfläche.
- **Verständlichere Fehlermeldungen:** Fehlermeldungen des Servers
  erscheinen in der Sprache der Oberfläche.

### Fixed

- **Keine doppelten Fragen nach Unterbrüchen:** Wird eine
  Fragengenerierung durch einen Serverneustart unterbrochen, entstehen
  beim erneuten Anlauf keine doppelten Fragen mehr.
- **Lange Verarbeitungen laufen zuverlässig durch:** Aufträge, die
  länger als eine halbe Stunde dauern, z. B. umfangreiche
  Portfolio-Bewertungen, werden nicht mehr abgebrochen und doppelt
  gestartet.
- **Rückmeldungen im Hilfe-Bereich:** Schlägt das Ausblenden eines
  Hinweises oder das Senden einer Rückmeldung fehl, erscheint jetzt
  eine Fehlermeldung, statt dass die Aktion scheinbar gelingt.

## [1.13.4] - 2026-09-30

### Security

- **Wissenssuche nur noch in eigenen Dokumenten (TF-980):** Die
  semantische Suche über die MCP-Schnittstelle lehnt Dokumente ab, die
  nicht dem Benutzer gehören, statt sie stillschweigend zu ignorieren.
  Eine leere Dokumentauswahl liefert keine Treffer mehr, statt über alle
  Dokumente zu suchen.

## [1.13.3] - 2026-09-30

### Security

- **Dokumentauswahl bei KI-Generierung und Chat durchgängig geprüft
  (TF-969):** Fragengenerierung, Kontextvorschau, erneute Generierung,
  Chat und die MCP-Fragengenerierung verwenden nur noch Dokumente, die
  für den jeweiligen Benutzer sichtbar sind. `document_ids` ist bei
  `POST /api/v1/rag/generate-exam` und `/api/v1/rag/retrieve-context`
  jetzt Pflicht (mindestens ein Dokument, sonst 422). Eine erneute
  Generierung prüft die gespeicherte Dokumentauswahl erneut und wird mit
  `rag_retry_documents_unavailable` abgelehnt, wenn Dokumente fehlen
  oder nicht mehr verfügbar sind.

## [1.13.2] - 2026-09-29

### Fixed

- **Celery: sporadische `PGRES_TUPLES_OK`-Fehler (TF-963):** Seit
  v1.13.1 schlugen Celery-Tasks (u. a. die Maintenance-Watchdogs)
  sporadisch mit `psycopg2.DatabaseError: error with status
  PGRES_TUPLES_OK and no message from the libpq` fehl. Jeder
  geforkte Worker-Prozess erhält jetzt über `worker_process_init`
  einen eigenen Datenbank-Pool (`engine.dispose(close=False)`),
  statt den Pool samt offener Verbindungen vom Parent zu erben.
  SQLAlchemy ist auf `<2.1` begrenzt (zurück auf 2.0.x, wie bis
  v1.13.0), `psycopg2-binary` auf `<2.10`.

## [1.13.1] - 2026-09-29

### Fixed

- **Generische Prompt-Vorlagen wieder nutzbar (TF-958):** Vorlagen mit
  dem Use Case „Fragengenerierung (allgemein)“ (`question_generation`)
  erschienen im Wizard „RAG-basierte Prüfungsfragen erstellen“ bei
  keinem Fragetyp. Sie werden jetzt im Template-Dropdown jedes
  Fragetyps angeboten, nach den typspezifischen Vorlagen und mit
  „(alle Fragetypen)“ gekennzeichnet (neuer Listen-Parameter
  `include_generic`, Sichtbarkeitsregeln unverändert). Wird eine
  generische Vorlage verwendet, hängt die Generierung das
  Output-Format des jeweiligen Fragetyps an. Bei der
  Default-Auflösung dient eine generische Vorlage nur als Fallback:
  Institution-spezifisch → Institution-generisch → System-spezifisch
  → System-generisch.
- **SQLAlchemy 2.1: Datenbanktreiber explizit gepinnt (TF-938, #323):**
  Seit SQLAlchemy 2.1.0 ist `psycopg` (v3) der Default-Treiber für
  `postgresql://`-URLs; installiert ist nur `psycopg2`. Die URL wird
  jetzt explizit auf `postgresql+psycopg2://` normalisiert. Aus
  `develop` übernommen, damit Build und Deploy dieses Hotfixes nicht
  mit `ModuleNotFoundError: psycopg` scheitern.

## [1.13.0] - 2026-09-23

### Added

- **Portfolio-Assessment Epic 1: Datenmodell + Template-Verwaltung
  (TF-905/TF-906, #311):** Grundlage für mehrphasige
  Projektarbeit-Bewertung — Design-Spec um Epic-2-Entscheidungen
  ergänzt.
- **Ops-Dashboard Health-Panel von Sentry-API auf Specula/ClickHouse
  umgestellt (TF-918).**
- **SuperAdmin-Endpoint für Prod-Smoke-Test von unbehandelten Exceptions
  (TF-871 Nachzug):** Analog zum bestehenden Worker-Error-Trigger, da
  der Dev-only-Endpoint in Prod 403 liefert.
- **Datenschutz-Review-Checkliste für PRs (TF-922):** Neuer Abschnitt
  „Datenschutzrelevanz?" im PR-Template sowie eine projektlokale
  `privacy-review`-Skill mit konkreten Kriterien (neuer Subprozessor,
  neue Personendatenkategorie, Drittlandtransfer, Lösch-/
  Aufbewahrungslogik, EU-AI-Act-Bezug).

### Changed

- **Import-Endpunkte weitere Etappe auf maschinenlesbare Fehlercodes
  (TF-773 PR 2c, #291):** 23 unterscheidbare Fehlercodes.
- **Doku-Nachzug Sentry→Specula-Cutover (TF-872/TF-873, #306):**
  `SPECULA.md`/`FLY_IO_DEPLOYMENT.md` sowie die Compliance-Doku
  (TOM/Datenschutzerklärung) auf Specula aktualisiert, Sentry als
  Subprozessor entfernt.
- **AVV/TOM: ENTWURF-Hinweis entfernt (TF-920):** Die interne
  Datenschutzbeauftragte hat die AVV-/TOM-Inhalte aus TF-746 geprüft
  und freigegeben — der Hinweis „ENTWURF – juristische Prüfung
  ausstehend" auf `/legal/compliance` (JSON-API, PDF-Export, UI) ist
  damit überholt und entfernt.

### Fixed

- **Specula-Observability-Hardening Nachzug (TF-871/TF-915/TF-916):**
  Die drei Prod-Trigger-Regeln (unhandled exception, Celery-Task-
  Fehler, Frontend-Fehler) feuerten trotz TF-847-Migration nie —
  `OTEL_EXPORTER_ENDPOINT` fehlte in `fly.toml`/`fly.celery.toml`, und
  `SERVICE_NAME_API` matchte als `"examcraft-backend"` nie die
  Collector-Regel `"examcraft-api"`. Zusätzlich taggen der globale
  Exception-Handler und ein neuer Celery-`task_failure`-Signal-Handler
  jetzt `specula_signal_type`, `SpeculaLogHandler` wird nach Celerys
  Root-Logger-Hijack neu angehängt, und `specula-client-python` wurde
  von v0.1.0 (nie über den Pin hinaus deployt) auf v0.1.4 angehoben,
  damit die TF-895-Sicherheitsfixes und der TF-916-Fork-Safety-Fix
  tatsächlich in Prod laufen.
- **`REACT_APP_ENVIRONMENT` im Prod-Build gesetzt (TF-871).**
- **Rekursionslimit für Tests erneut angehoben — 8000 reichte nicht
  mehr (TF-902, #308).**
- **i18n: `QuestionReviewCard`-Bloom-Stufen übersetzt (TF-904, #307).**

## [1.12.0] - 2026-09-22

### Added

- **Sentry → Specula Migration (TF-847-Epic, TF-863–TF-870/TF-872,
  #297–#305/#309):** Backend- und Frontend-Fehler-Tracking laufen jetzt
  über den self-hosted Specula-Stack statt Sentry. Backend-Init über
  `specula-client-python` (TF-865), Frontend-Init über lokales
  Error-Reporting + `specula-client-js`-Äquivalent (TF-866),
  Session-Replay über einen rrweb-Wrapper statt Sentry Replay (TF-867),
  ein neuer `/client-errors`-Proxy-Endpoint nach ADR-012-Muster für
  unauthentifizierte Frontend-Fehlermeldungen (TF-864), die alten
  Sentry-Testrouten wurden durch Specula-Smoke-Test-Routen ersetzt
  (TF-868), `premium/` geprüft (kein eigener SDK-Init nötig, TF-869),
  und abschliessend `sentry-sdk`/`@sentry/*`-Abhängigkeiten,
  Sentry-Env-Vars sowie `SENTRY_DSN`/`SENTRY_AUTH_TOKEN` als
  Fly-Secrets entfernt (TF-870). Doku (`FLY_IO_DEPLOYMENT.md`,
  `SENTRY.md`) auf Specula umgestellt (TF-872).
- **ILIAS-QTI-Export für Prüfungen (TF-782):** Neuer Export-Weg für
  Prüfungen nach ILIAS via QTI-Format, hinter eigenem
  Opt-in-Permission (`ilias:use`).
- **Live Activity im Ops-Dashboard (TF-826/TF-828/TF-833/TF-838,
  #284/#286):** Neuer Activity-Count-Service mit REST-Endpoints sowie
  ein Live-Activity-Tab im Ops-Dashboard mit Heartbeat-Integration.
- **Sidebar ein-/ausklappbar (TF-819, #275).**
- **Mehrsprachiges „Was ist neu"-Dialog mit sprachabhängigen
  Screenshots (TF-802/TF-810, #263/#266).**
- **SubscribeFlow-Marketing für den ersten ExamCraft-Newsletter
  (TF-805/TF-808):** Newsletter-Template und Campaign-Erstellungs-Skript.
- **RAG: Untererfüllte Fragengenerierung sichtbar und dauerhaft
  (TF-736 Teil A+B):** Wenn die RAG-Pipeline weniger Fragen liefert als
  angefordert, ist das jetzt für Nutzende sichtbar statt stillschweigend
  verworfen zu werden.

### Changed

- **Fehlercode-Vereinheitlichung Backend + Frontend, weitere Etappen
  (TF-772/TF-773, #269/#273/#281/#283/#290):** Restliche Core- und
  Premium-Router auf maschinenlesbare `error_code`s umgestellt (u. a.
  44 Wurfstellen/11 Router im Core, 114 Wurfstellen im
  Premium-Backend), Fehlerpfade ohne `str(exc)`-Durchreichung, Du-Anrede
  konsistent im Produkt.
- **i18n-Gates konsolidiert (TF-772 PR 6, TF-775 Teil A+C, #292–#294):**
  Ein Key-Gate, ein Literal-Gate, CI auf gestapelten PRs; 39
  Restliterale aus der Guard-Allowlist entfernt, Hilfetexte erhalten
  `{{ competencies }}` jetzt explizit.
- **LLM-Gateway-Preflight-Check in `just dev` (TF-840, #287):** Prüft
  Erreichbarkeit des LLM-Gateways beim Dev-Start.
- **Backend-Testsuite-Coverage Richtung 90 %, Etappe 1+2 (TF-389,
  #285/#288):** Zusätzliche Tests für Avatar/Storage/Claude/Help sowie
  GDPR/RBAC/Billing/Admin-Module.

### Fixed

- **RabbitMQ Management-API (15672) intern nicht erreichbar
  (TF-817, #270/#272/#276):** `management.tcp.ip` auf `::` gesetzt,
  damit echte IPv6-Verbindungen angenommen werden.
- **Ops-Alert-Telegram nutzte falsche Redis-DB (TF-815, #267/#268):**
  Zunächst auf DB 3 statt der nicht unterstützten DB 4 korrigiert,
  im Follow-up auf die tatsächlich beabsichtigte DB 0.

### Security

- **Redis-DB-Partitionierung für Blacklist/Ratelimit/MCP-OAuth
  behoben (TF-816, #271).**
- **PII-Fluss vom Ops-Chat an den LLM-Subprozessor unterbunden
  (TF-790, #274).**
- **`sanitize_url()` strippt Userinfo-Credentials aus der
  URL-Autorität (TF-895, #299).**

## [1.11.0] - 2026-09-09

### Added

- **Admin-Panel: kategorisierte Navigation + Institution/Plattform-Scope-
  Switcher (TF-799, #257):** Die elf Tabs des Admin-Panels waren für
  Super-Admins in einer einzelnen horizontalen Reihe nicht mehr
  überblickbar. Neu: kategorisierte Unternavigation in einer linken
  Sidebar sowie ein expliziter Institution/Plattform-Scope-Switcher für
  Super-Admins.
- **Admin-Panel Benutzerverwaltung: Aktionen-Spalte zu Kebab-Menü
  zusammengefasst (TF-801, #261):** Die bis zu fünf gleichzeitig
  sichtbaren Text-Links pro Zeile (Bearbeiten, Rollen, Org-Units,
  Deaktivieren/Aktivieren, Impersonieren) sind jetzt in einem einzigen
  Kebab-Menü (⋮) zusammengefasst.

### Changed

- **Fehlerpfad-Vereinheitlichung Backend + Frontend (TF-772/TF-773,
  #249/#251/#253/#254/#255):** Backend und Frontend sprechen jetzt
  dieselbe Fehler-Sprache. Das Backend liefert zu vielen Fehlern
  zusätzlich einen maschinenlesbaren `error_code` (additiv, `detail`
  bleibt wie bisher). Das Frontend übersetzt einen erkannten Code über
  eine typisierte Registry in eine Schweizer-Hochdeutsch-Meldung —
  bislang liess sich roher englischer Fehlertext (z. B. bei einem
  Netzwerkfehler oder einer nicht abgefangenen Backend-Exception) nicht
  zuverlässig von echten, bereits übersetzten Meldungen unterscheiden.
  Betroffen: Authentifizierung, Admin-Verwaltung, RBAC, Dokumente,
  Fragen-Review, Bewertungen, Organisationseinheiten sowie (Premium)
  Prompts, Chat und der Prompt-Wizard.

### Fixed

- **Ops-Dashboard: RabbitMQ/Flower-Tool-Links lokal auf localhost statt
  Fly.io (TF-800, #259):** Deep-Links auf den System-Health-Karten
  zeigten im lokalen Full-Mode-Dev fälschlich auf die
  Fly.io-Produktions-URLs statt auf die lokal laufenden Docker-Services
  (RabbitMQ-Management-UI, Flower).
- **Ops-Dashboard: Sentry-Deep-Link auf System-Health-Karte führte zu
  404 (TF-798, #256):** Die Backend-/Frontend-Sentry-Links wiederholten
  die Org-Slug im Pfad; Sentrys Web-UI erwartet sie dort nicht.
- **Ops-Dashboard KI-Chat: Markdown-Antworten wurden als Rohtext
  angezeigt (TF-794, #252):** Assistant-Nachrichten werden jetzt über
  den bestehenden `MarkdownRenderer` gerendert statt als Plain-Text.
- **RabbitMQ-Crash-Loop bei Celery-Reply-Queues: `rabbitmq.conf` war
  committet, aber nie gemountet (TF-796):** Die Konfigurationszeile
  `deprecated_features.permit.transient_nonexcl_queues=true` lag im
  Repo, war aber nie als `[[files]]`-Mount in `fly.rabbitmq.toml`
  verdrahtet.
- **Compliance-Subprozessoren-Liste: Resend fälschlich noch als aktiv
  gelistet (TF-763, #258):** Seit dem SubscribeFlow/Brevo-Rollout
  (TF-764, TF-776/TF-779) laufen alle Transaktions-E-Mails über
  SubscribeFlow/Brevo; der Resend-Eintrag in den
  Subprozessoren-Listen (Backend + alle vier Frontend-Locales) war
  seither veraltet.

## [1.4.0] - 2026-05-02

### Added

- **TF-333 — Auswertungs-Pipeline Phase 1: Datenmodell + CSV-Import +
  Submissions-Liste (#48):** Neues Datenmodell für Prüfungsauswertungen
  (11 neue Tabellen, 3 Spalten-Erweiterungen). Moodle-CSV-Import mit
  DE/EN-Locale, Pro-Row-Toleranz und Idempotenz (zweiter Import
  derselben Datei erzeugt keine Duplikate). 8 voreingestellte
  Noten-Schemata werden geseedet (Swiss, German, Austrian, French,
  Dutch, ECTS, Prozent, Pass/Fail). Frontend-Seite Auswertungen mit
  Submissions-Liste und Detail-Drawer. Migration `tf333_phase1`,
  reversibel und additiv.
- **TF-334 — Phase 2: LLM-Bewertung offener Fragen + Review-Queue
  (#49):** `LlmGrader` (Claude Sonnet via Anthropic API mit
  Prompt-Caching auf System- und Frage/Musterlösung-Block) bewertet
  offene Antworten. `GradingService` routet MC/W-F → deterministisch,
  `open_ended` → LLM. Schema- oder API-Fehler fallen auf
  0-Punkte-Stub mit Konfidenz 0 zurück, damit ein Grading-Lauf nie
  eine ganze Submission scheitern lässt. Review-Queue im Frontend
  mit Filter (Konfidenz-Range / Frage / Studierende), pro Karte
  Frage + Musterlösung + Antwort + Vorschlag mit
  matched/missing-Aspekten, Aktionen Übernehmen/Anpassen/Im Kontext,
  Bulk-Approve nach Selektion oder Konfidenz-Schwelle.
  `grade_history`-Audit-Trail für jede Status-Transition.
- **TF-335 — Phase 3: Statistik + Notenmodell + Notenexport (#51):**
  `GradingSchemeEvaluator` als pure Function für die drei
  Spec-Config-Typen (`linear` / `linear_segments` / `stepped`).
  GradingSchemes-CRUD-API (`/api/v1/grading-schemes`),
  System-Schemes read-only, In-Use-Guard auf DELETE,
  Default-Promotion. `exam.grading_scheme_id` ist aktiv, neue
  Prüfungen erben den Institution-Default.
  `StatisticsService` mit 3 Endpoints
  (`/api/v1/exams/{id}/stats/overview` und `/per-question`,
  `/api/v1/submissions/{id}/stats`); Trennschärfe als
  Pearson-Korrelation Item ↔ Submission-Prozent, 10-%-Histogramm,
  Lerneffekt-Erkennung. `GradeExportService` mit
  `GET /api/v1/exams/{id}/grades/export/{format}` (csv / moodle_csv /
  pdf), UTF-8-BOM-CSV (Excel-DE-tauglich), Moodle-Reimport-CSV,
  reportlab-PDF mit Header/Tabelle/Lehrperson-Footer.
- **TF-336 — Phase 4: Klassen + Verlauf + Moodle-API-Driver +
  Subscription-Gating (#52):** Klassen-CRUD mit Auto-Zuordnung,
  Cross-Exam-Statistik-Endpoints
  (`/api/v1/student-classes/.../stats`), Klassen- und
  Studierenden-Pages mit Recharts-Verlaufs-Visualisierung.
  `MoodleApiDriver` als Web-Service-Driver mit Question-ID-Round-Trip;
  `moodle_connections`-Tabelle mit Fernet-verschlüsseltem Token
  (Schlüssel aus `MOODLE_TOKEN_ENCRYPTION_KEY`).
  Subscription-Tier-Quotas (Free/Starter/Professional/Enterprise) mit
  HTTP 402 + i18n-Banner. Vollständige RBAC-Integration:
  `submissions:grade`, `grading_schemes:manage` werden geseedet, die
  Reviewer-Rolle erhält automatisch `submissions:grade`. Migration
  `tf336_llm_model` ergänzt `institutions.llm_model_for_grading`.
- **TF-337 — Dashboard-Aktivitäten Pagination + Privacy-Fix +
  dedizierte Aktivitäten-Seite (#53):** Neuer Endpoint
  `GET /api/v1/activity` mit Single-Query auf `audit_logs`,
  `scope=own|institution`, `types=<csv>`, `limit ≤ 100`. Neue Seite
  `/aktivitaeten` im Frontend mit echter DB-Pagination
  (MUI TablePagination 25/50/100), Toggle «Eigene/Alle» und
  Type-Filter-Chips. Dashboard-Widget zeigt nur noch eigene Events
  (Privacy-Fix für alle 7 Quellen in `api/dashboard.py`).
  `AuditService.log_action(action="create_question")` im Retry-Pfad —
  Retry-Generierungen erscheinen jetzt im Activity-Feed. Migration
  `tf337_audit_logs_idx` mit Composite Index
  `(user_id, created_at DESC)` auf `audit_logs`.
- **TF-332 — Original-Preview-Tab im Dokument-Vorschau-Dialog (#47):**
  Neuer Tab «Original» (Default) zwischen «Metadaten» und «Chunks».
  MIME-spezifische Renderer: PDF im Browser-iframe, Markdown- und
  Chat-Export-Dateien als formatierter Text, Plaintext monospace.
  Backend-Endpoint `GET /api/v1/documents/{id}/raw` streamt die
  Original-Datei aus dem Storage mit korrektem MIME-Type und
  Tenant-Filter.

### Fixed

- **Infra — RabbitMQ 4 + Celery 5 transient_nonexcl_queues
  Restart-Loop (#50):** RabbitMQ 4 hat `transient_nonexcl_queues` per
  Default deaktiviert; Celerys pidbox (Reply-Queue für
  inspect/broadcast/control) nutzt das Feature aber, was den Worker
  in einen Restart-Loop schickt
  (`Queue.declare: (541) INTERNAL_ERROR` →
  `RestartFreqExceeded: 5 in 1s`). Workaround: neue
  `infra/rabbitmq/rabbitmq.conf` mit
  `deprecated_features.permit.transient_nonexcl_queues = true`,
  Bind-Mount in `docker-compose.full.yml`. Worker bekommt zusätzlich
  `--without-mingle --without-gossip` als Defense-in-Depth.
- **TF-335 Migration `tf335_fk_restrict` gegen Edge-Cases gehärtet:**
  Offline-Mode (`--sql`) wird explizit mit aussagekräftigem Fehler
  abgelehnt statt opaker Inspector-NotImplementedError. Mehrfach-FKs
  auf gleicher Spalte werden erkennend abgelehnt (vorher konnte stille
  Erste-Übereinstimmung-gewinnt-Logik einen SET-NULL-FK zurücklassen).
  Unbenannte FKs werden explizit abgefangen.
  RuntimeError-Meldung mit gefundenen FKs und drei konkreten
  Recovery-Szenarien angereichert.

### Voraussetzungen / Verhaltensänderungen

- **Neue Pflicht-Env-Variable bei Moodle-Nutzung:**
  `MOODLE_TOKEN_ENCRYPTION_KEY` (44-Zeichen Fernet-Key) muss gesetzt
  sein, damit Moodle-Zugriffs-Tokens entschlüsselt werden können.
  Fehlt sie, fällt die Anwendung auf einen Default-Mechanismus
  zurück, der nicht produktionstauglich ist.
- **RBAC — neue Permissions:** `submissions:grade` und
  `grading_schemes:manage` werden geseedet. Die Reviewer-Rolle
  erhält automatisch `submissions:grade`. Wer Bewerten von Review
  trennen möchte, sollte vor dem Update eine eigene Rolle ohne diese
  Permission definieren.

## [1.3.1] - 2026-04-30

### Fixed

- **TF-331 — DOCX-Vektorisierung extrahiert Tabellen, Header und Footer
  (#44):** `PyMuPDFProcessor._process_docx` iterierte bisher nur
  `doc.paragraphs` (Top-Level-Body) — Tabellen, geschachtelte Tabellen,
  Header, Footer, Textfelder und Fussnoten wurden übersprungen.
  Tabellenlastige `.docx`-Dateien lieferten 0 Chunks → Qdrant
  HTTP 400 "Empty update request" → stiller Fehlschlag mit
  `has_vectors=False`. Neue `_iter_docx_text_blocks()`-Funktion walkt
  alle `<w:t>`-Elemente plus Section-Header/Footer.
  Defense-in-Depth: `process_document_content` und
  `add_document_chunks` lösen jetzt bei 0 Chunks eine Exception aus,
  statt still fehlzuschlagen. Begleitend: `.doc` (OLE2/CFB) wird klar
  abgewiesen ("Bitte als .docx speichern"), `.md`-MIME-Detection
  priorisiert die Datei-Endung über libmagic, `.txt`/`.md`-Encoding-Fallback
  (UTF-8 → Latin-1) mit Mojibake-Schutz.
  Title-Resolver filtert Office-Defaults (`"1"`, `"Untitled"`,
  `Document1`, `Mappe1`, `Tabelle1`, `Sheet1`, …) und User können
  Dokumenten-Titel via Inline-Edit überschreiben (neue
  `documents.display_name`-Spalte, `PATCH /api/v1/documents/{id}`).
  Strukturierte Error-Codes (`legacy_doc_format`, `empty_document`,
  `binary_content`, `unsupported_format`, `vectorization_failed`,
  `file_corrupt`, `unknown_error`) liefern lokalisierte UI-Meldungen
  in DE/EN/FR/IT statt englischer Raw-Strings. Migrationsskript
  `scripts/reprocess_documents_without_vectors.py` reprozessiert
  bestehende ungesicherte Dokumente. ~80 neue Tests, 214 grün.
- **Release-Pipeline überschreibt `http.extraheader` für
  Public-Repo-Pushes (#43):** Beim v1.3.0-Release schlug der Push des
  Tags zum Public-Repo mit 403 fehl, weil der `extraheader`, den
  `actions/checkout` mit dem privaten `github.token` setzt, die
  URL-eingebetteten `MIRROR_GITHUB_TOKEN`-Credentials überschreibt.
  Lösung: `git -c http.https://github.com/.extraheader=` pro
  Push-Kommando — bewahrt den `Create Git Tag`-Step zum privaten
  Repo, fixt aber den Public-Push.

### Changed

- **`.gitignore` neu strukturiert + `scheduled_tasks.lock` ergänzt:**
  Lock-File von Celery-Beat-Singleton-Tasks wird nicht mehr
  versioniert; bestehende Einträge gruppiert (Build-Artefakte, IDE,
  Logs, Caches, Secrets) für bessere Wartbarkeit.

## [1.3.1] - 2026-04-30

### Fixed

- **TF-331 — DOCX-Vektorisierung extrahiert Tabellen, Header und Footer
  (#44):** `PyMuPDFProcessor._process_docx` iterierte bisher nur
  `doc.paragraphs` (Top-Level-Body) — Tabellen, geschachtelte Tabellen,
  Header, Footer, Textfelder und Fussnoten wurden übersprungen.
  Tabellenlastige `.docx`-Dateien lieferten 0 Chunks → Qdrant
  HTTP 400 "Empty update request" → stiller Fehlschlag mit
  `has_vectors=False`. Neue `_iter_docx_text_blocks()`-Funktion walkt
  alle `<w:t>`-Elemente plus Section-Header/Footer.
  Defense-in-Depth: `process_document_content` und
  `add_document_chunks` lösen jetzt bei 0 Chunks eine Exception aus,
  statt still fehlzuschlagen. Begleitend: `.doc` (OLE2/CFB) wird klar
  abgewiesen ("Bitte als .docx speichern"), `.md`-MIME-Detection
  priorisiert die Datei-Endung über libmagic, `.txt`/`.md`-Encoding-Fallback
  (UTF-8 → Latin-1) mit Mojibake-Schutz.
  Title-Resolver filtert Office-Defaults (`"1"`, `"Untitled"`,
  `Document1`, `Mappe1`, `Tabelle1`, `Sheet1`, …) und User können
  Dokumenten-Titel via Inline-Edit überschreiben (neue
  `documents.display_name`-Spalte, `PATCH /api/v1/documents/{id}`).
  Strukturierte Error-Codes (`legacy_doc_format`, `empty_document`,
  `binary_content`, `unsupported_format`, `vectorization_failed`,
  `file_corrupt`, `unknown_error`) liefern lokalisierte UI-Meldungen
  in DE/EN/FR/IT statt englischer Raw-Strings. Migrationsskript
  `scripts/reprocess_documents_without_vectors.py` reprozessiert
  bestehende ungesicherte Dokumente. ~80 neue Tests, 214 grün.
- **Release-Pipeline überschreibt `http.extraheader` für
  Public-Repo-Pushes (#43):** Beim v1.3.0-Release schlug der Push des
  Tags zum Public-Repo mit 403 fehl, weil der `extraheader`, den
  `actions/checkout` mit dem privaten `github.token` setzt, die
  URL-eingebetteten `MIRROR_GITHUB_TOKEN`-Credentials überschreibt.
  Lösung: `git -c http.https://github.com/.extraheader=` pro
  Push-Kommando — bewahrt den `Create Git Tag`-Step zum privaten
  Repo, fixt aber den Public-Push.

### Changed

- **`.gitignore` neu strukturiert + `scheduled_tasks.lock` ergänzt:**
  Lock-File von Celery-Beat-Singleton-Tasks wird nicht mehr
  versioniert; bestehende Einträge gruppiert (Build-Artefakte, IDE,
  Logs, Caches, Secrets) für bessere Wartbarkeit.

## [1.3.0] - 2026-04-29

### Added

- **TF-319 — Dashboard-Statistiken & Aktivitätsfeed (#17):** Neuer
  Dashboard-Endpoint `/api/dashboard/stats` plus `/activity` mit den
  letzten 25 Aktivitäten pro Institution (Dokument-Upload, Fragen-
  Generierung, Review-Approve/Reject, Exam-Erstellung, Lösch-Events).
  Der Activity-Feed liest aus `audit_logs`, sodass auch gelöschte
  Ressourcen sichtbar bleiben.
- **TF-321 — Exam-Composer-Filter nach Quelldokument (#30):**
  Question-Pool im Composer kann jetzt auf einzelne oder mehrere
  Quelldokumente eingeschränkt werden (`?document_ids=1,2`). Neue
  `QuestionSourceDocument`-Join-Tabelle (Migration
  `2026_04_23_tf321_a_question_source_documents.py`) und ein optionales
  `Exam.default_document_ids`-Array für Composer-Vorbelegung.
- **TF-324 — Superuser-Vollzugriff mit Audit-Trail (#31):** Neue
  `is_superuser`-Rolle mit Tenant-übergreifendem Lesezugriff. Jede
  cross-owner-Aktion landet via `AuditService.log_superuser_bypass`
  bzw. `log_admin_cross_owner` im Audit-Log und schlägt fail-loud
  mit HTTP 500 fehl, wenn die Audit-Persistenz selbst kippt
  (DSGVO-Vertrag).
- **TF-329 — Watchdog für stuck PENDING-Jobs (#36):** Celery-Beat-
  Periodic-Task `tasks.maintenance_tasks.reconcile_stuck_jobs` läuft
  alle 5 Minuten und syncen `QuestionGenerationJob.status` mit dem
  echten Celery-Result-Backend. Counter
  `{reconciled, lost, skipped_in_progress, skipped_unexpected, errors}`
  geben Operatoren ehrliches Beat-Health-Signal.
- **HelpIndexState + `/admin/index-state`-Endpoint (#28):** Persistenter
  Status der Docs-Indexierung mit Admin-API für Beobachtbarkeit.
  Status-Übergänge `idle → in_progress → completed | partial | failed`
  mit `last_error`-Feld.
- **Help-Widget UX-Verbesserungen (#27):** Verbesserte
  Onboarding-Tour, klarere Empty-States, präzisere Status-Indikatoren.
- **Generation-Retry-Mechanismus:** Neuer Endpoint
  `POST /rag/retry-generation/{task_id}` plus Retry-Button in der
  `GenerationTasksBar`. Originalparameter werden in
  `QuestionGenerationJob.request_data` (neue JSON-Spalte) persistiert,
  so dass fehlgeschlagene Jobs ohne Datenverlust neu gestartet werden
  können. Exponentielles Backoff für Celery-Task-Retries (perf).
- **Billing — lokalisierte Fehlermeldungen:** Stripe-Checkout-Fehler
  in DE/EN/FR/IT mit spezifischen Stripe-Fehlercodes statt generischen
  Meldungen.

### Fixed

- **TF-325 — `_update_job_status` fail-loud + Retry (#32):** Status-
  Updates auf `QuestionGenerationJob` werden jetzt mit 4 Versuchen
  (Backoffs 2s/5s/10s) durchgeführt; nach Retry-Erschöpfung wird
  `JobStatusUpdateError` geraist statt schweigend weiterzulaufen. Deckt
  das 5-15s-Postgres-Restart-Fenster aus dem 2026-04-28-Incident ab.
- **TF-326 — `/active-tasks` reconcile gegen Celery-State (#33):**
  Jobs, deren DB-Status `PENDING` aber Celery-State `SUCCESS`/`FAILURE`/
  `REVOKED` ist, werden idempotent synchronisiert und aus der Antwort
  ausgefiltert. Eliminiert Phantom-Tasks im UI.
- **TF-327 — SQLAlchemy-Pool-Resilienz (#34):** `pool_recycle=1800`
  und `connect_timeout=5` gegen verlorene Verbindungen unter Last.
  `pool_size=10 + max_overflow=20 = 30 connections per process`.
- **TF-328 — WebSocket-Sticky-Terminal-State (#35):** `FAILURE`/
  `REVOKED` bleibt im Frontend sticky — kein Auto-Recovery in
  `RUNNING` mehr nach einem Late-PROGRESS-Frame. Backend schliesst
  die Verbindung nach Terminal-State.
- **TF-330 — `ReviewQueue` toleriert Legacy-Dict-Shape (#37):**
  `options` mit Letter-Keys (`'A'/'B'/'C'/'D'`) wird zu `List[str]`
  normalisiert; numeric/mixed Keys werden auf `None` gemappt mit
  ERROR-Log. Migration
  `2026_04_29_tf330_normalize_options_dict_to_list.py` zieht Legacy-Rows
  einmalig auf den kanonischen Shape um.
- **TF-331 — Silent-Failure-Patterns aus PR #38 Review beseitigen (#39):**
  Erste Iteration: `_safe_update_job_status` mit CRITICAL-Logs,
  `audit_service.log_action` fail-loud bei Bypass-Audits,
  `docs_indexer_service` Redis-Lock-Failure schlägt jetzt mit 503 durch
  statt locklos weiterzulaufen, `database._run_migrations_or_create_all`
  re-raised unter `AUTO_MIGRATE=true`.
- **TF-332 — PR #38 Second-Pass-Review-Findings (#40):** Zweite
  Iteration:
  - `docs_indexer` SHA-Poisoning beseitigt (per-File-Failures avancieren
    `last_indexed_sha` nicht mehr fälschlich).
  - `_persist_questions` fail-loud bei unrecoverbaren MC-Options.
  - `enforce_resource_access` blockiert Cross-Institution-Zugriff auf
    Orphan-Resources (Tenant-Check vor Orphan-Branch).
  - `retry_generation` bewahrt Original-Owner-Identität bei Superuser-
    Retry.
  - `/active-tasks`-Audit nur noch wenn fremder Job in der Antwort.
  - `QuestionPoolPanel` Error-Banner statt stilles "noQuestions".
  - Watchdog `skipped_unexpected`-Counter gegen State-Drift.
  - Dashboard WARNING bei korruptem `additional_data`-JSON.
- **document-chat:** Dokument-Auswahl im Neuer-Chat-Dialog wieder
  sichtbar.
- **Sidebar:** Versionsnummer und Release-Link auf spezifisches v-Tag
  korrigiert (Hotfixes #25, #26).
- **Docs-Indexer-Follow-ups:** Fail-Surfaces, Git-Robustness,
  Redis-Lock-Cleanup.

### Added — Tests

- 4 neue Test-Cases aus dem Second-Pass-Review (Multi-Doc-Filter UNION,
  REVOKED-WebSocket-Close, active-tasks audit-fail-aborts,
  Watchdog-SLA-Bound).
- 3 neue `enforce_resource_access`-Branch-Tests
  (Cross-Institution-Block, Superuser-Cross-Tenant-mit-Audit,
  Backwards-Compat ohne `institution_id`-Attribut).
- Pre-existing Test-Isolation-Flakes aufgelöst (quota-Fixture filtert
  per Slug, profile-permissions-Fixture filtert per Slug-Set,
  `sys.setrecursionlimit(3000)` für Pydantic-Schema-Rebuild).

### Migration Notes

Migrationen sind additiv und laufen via `AUTO_MIGRATE=true` automatisch
beim Backend-Start:

- `2026_04_23_tf321_a_question_source_documents.py` — neue Join-Tabelle
- `2026_04_23_tf321_b_exam_default_document_ids.py` —
  `Exam.default_document_ids`-Spalte
- `2026_04_29_tf330_normalize_options_dict_to_list.py` —
  Daten-Migration für Legacy-Dict-Shape (idempotent, downgrade
  `NotImplementedError`)
- `2026_04_29_9d70cdf25a49_merge_tf321_and_tf330_heads.py` —
  Alembic-Multi-Head-Merge

---

## [1.2.0] - 2026-04-23

### Added — Docs Deployment Pipeline

- **`docs.examcraft.ch` automatische Publikation:** Neuer GitHub-Actions-Workflow
  `.github/workflows/deploy-docs.yml` baut MkDocs bei jedem Merge auf `develop`
  (wenn `core/docs-site/**` oder Indexer-Code geändert wurde) und publiziert
  nach `talent-factory/examcraft:gh-pages` mit CNAME auf `docs.examcraft.ch`.
  Bisher war die gh-pages-Branch 30 Tage hinter dem Code — ab jetzt synchron
  mit jedem Docs-Merge.
- **LiveBot-Vektorisierung in Production:** `core/backend/Dockerfile.fly` kopiert
  jetzt `core/docs-site/` ins Runtime-Image. Zuvor enthielt das Backend-Image
  keine Docs-Files, der Startup-Indexer (`DocsIndexerService`, siehe
  `backend/main.py:103`) indexierte ins Leere. Nach dem Fix hat der LiveBot
  tatsächlich Zugriff auf die Dokumentation via Qdrant-Collection `docs_help`.
- **Automatischer Backend-Redeploy nach Docs-Change:** Der Deploy-Docs-Workflow
  triggert nach dem gh-pages-Push einen `flyctl deploy` des Backend-Apps. Das
  neue Image enthält die frischen Docs, und der Startup-Indexer läuft
  automatisch — der LiveBot ist innerhalb von ~5 Minuten aktuell.
- **`just reindex-docs`** in Root- und Core-Justfile: restartet den `api`-Container,
  um lokale Docs-Änderungen in Qdrant neu zu vektorisieren. Zeigt anschliessend
  die `Docs indexed: N files`-Zeile aus den Container-Logs.

### Fixed

- `fly.toml` setzt `DOCS_SITE_PATH=/app/docs-site/docs` passend zum neuen
  Dockerfile-Layout. In Production war dieser Pfad zuvor via Code-Default
  auf `core/docs-site/docs` (relativer Pfad, der im Container nicht existierte).

### Improved — Developer Experience

- Migrated Makefile-based developer workflow to [`just`](https://just.systems/).
  Most `make X` commands have a direct `just X` counterpart; see Added/Removed
  sections for diffs. Note that `just test-backend` in the root justfile now
  runs pytest **inside the compose container** (requires a running stack);
  use `just test-file <path>` or `just test-one <target>` for local-uv runs.
  `just --list` shows all recipes grouped by category, replacing the
  hand-maintained `help` target.
- `.env` is auto-loaded for all recipes via `set dotenv-load`; manual
  `--env-file .env` is no longer required for docker-compose invocations.
- `just dev` now includes the auto-detection, `.env` scaffolding, and Alembic
  migration retry logic previously only available via `./start-dev.sh`.

### Added

- `just test-file <path>` — run a single pytest file.
- `just test-one <target>` — run a single pytest function
  (e.g. `path::test_func`).
- `just deploy-app <name>` — deploy any Fly.io app by name (replaces the need
  for one recipe per service).
- `just logs [app]` — follow logs for any Fly.io app (defaults to
  `examcraft-api`).
- `just dev-core` / `just dev-full` preserved as aliases for
  `just dev core` / `just dev full`.

### Removed

- `start-dev.sh` — auto-detection logic moved into `just dev`.
- `stop-dev.sh` — inlined into `just stop` / `just stop-volumes`.
- `seed-dev-data.sh` — inlined into `just seed` (auto-detects full/core).
- Root and `core/` `Makefile` — replaced by `justfile` at each location.

### Fixed

- `make ci-check` (and the pre-push git hook) silently pointed at a
  non-existent `scripts/pre-push-lint-check.sh`. `just ci-check` is now a
  working shebang recipe that actually runs the CI check chain.
- Stale documentation references to `scripts/validate-env.sh` (never existed)
  and `scripts/setup-premium-symlinks.sh` (never existed) removed from
  `core/CLAUDE.md` and `docs/DEPLOYMENT.md`.

### Migration Notes

Install `just` locally before pulling this change:

- macOS: `brew install just`
- Linux: `cargo install just`
- Windows: `winget install --id Casey.Just` (+ Git Bash or WSL2)

The pre-push hook now invokes `just ci-check`; `git push` will fail with a
hook error if `just` is not on `PATH`.

---

## [1.1.0] - 2026-03-23

### Added

- **Exam Composer (TF-56)**: Vollständige Prüfungszusammenstellung mit Drag-and-Drop, Auto-Fill, Export (Markdown/JSON/Moodle XML), Finalisierung und Zwei-Panel-Layout
- **Auto-Composition Engine (TF-299)**: Constraint-basierte automatische Prüfungszusammenstellung mit Schwierigkeitsgrad- und Themenverteilung
- **KI-geführter Prompt Wizard (TF-297)**: Interaktiver Chat-Assistent zur Template-Erstellung mit Quick-Options, Live-Vorschau und Session-Management
- **Internationalisierung i18n (TF-295)**: Vollständige Mehrsprachigkeit (DE/EN/FR/IT) für Backend-Fehlermeldungen und Frontend-UI
- **Sprachauswahl auf Profilseite**: Sprachwechsel von NavBar auf Profilseite verschoben mit Länderflaggen-Emojis
- **Parallele Fragengenerierung (TF-208)**: Async Celery Tasks mit persistenter Fortschrittsanzeige, WebSocket-Updates und Progress-Callback
- **Question Metadata Enrichment (TF-300)**: Bloom-Level und geschätzte Bearbeitungszeit werden automatisch bei Container-Start berechnet und persistiert
- **Admin-Vereinfachung**: Sidebar-Menü auf einzelnen Admin-Link mit 5 RBAC-Tabs reduziert (Users, Audit, Subscription, Institutions, Roles)

### Fixed

- Text-Overflow in MarkdownRenderer und Wizard Template-Preview Layout (word-break, pre-wrap, wrapLongLines)
- Frontend-Tests: i18n-Mock lädt echte deutsche Übersetzungen statt Translation-Keys zurückzugeben
- Google OAuth Login funktioniert jetzt beim ersten Versuch (Exchange-Endpoint repariert)
- CORS: Content-Disposition Header korrekt exponiert für Datei-Downloads
- Export-Dateinamen enthalten Prüfungsname (lowercase) und Timestamp
- Exam-Liste aktualisiert sich nach Statusänderung (Query Invalidation)
- Datum wird zweistellig formatiert (21.03.2026 statt 21.3.2026)
- Prompt-Erstellung: `created_by`-Fehler behoben
- SyntaxHighlighter Mock für Tests erweitert (vscDarkPlus Export)

### Changed

- Deployment: 2-Tier-Architektur (Core/Full) statt separater Premium/Enterprise Compose-Files
- Feature-Kontrolle zu 100 % über RBAC statt Environment-Feature-Flags
- CI/CD: Migration von GitLab zu GitHub Actions mit Fly.io Deployment
- MarkdownRenderer: wrapLongLines und word-break für bessere Code-Darstellung

## [1.0.0] - 2026-03-18

### Added - TF-57: Authentication UI Modernization & Tailwind CSS Integration (2025-01-20)

#### Frontend Improvements

- **Tailwind CSS v3 Integration** - Modern utility-first CSS framework
  - Configured CRACO for Create React App PostCSS integration
  - Added tailwind.config.js for content scanning and theme configuration
  - Configured postcss.config.js for Tailwind and Autoprefixer processing
  - Full utility classes support across all components
  - Production-ready build with CSS purging

- **Authentication UI Modernization**
  - Redesigned LoginForm with modern card-based layout
  - Updated AuthPage with improved visual hierarchy
  - Reduced icon size for better proportions (20x20 → 16x16)
  - Enhanced form inputs with focus states and transitions
  - Added "Welcome back" header with descriptive subtitle
  - Improved color scheme (gray-900 → blue-600 for branding)
  - Consistent spacing and typography throughout auth flow

#### Technical Changes

- **New Configuration Files**:
  - `frontend/tailwind.config.js` - Tailwind CSS configuration
  - `frontend/postcss.config.js` - PostCSS plugins setup
  - `frontend/craco.config.js` - CRA webpack override for PostCSS

- **Dependencies Updated**:
  - Added `tailwindcss@3.3.0` (downgraded from v4 for CRA compatibility)
  - Added `postcss@latest`
  - Added `autoprefixer@latest`
  - Added `@craco/craco@7.1.0` for CRA configuration override

- **CSS Changes**:
  - Updated `frontend/src/index.css` with Tailwind directives
  - Added `@tailwind base/components/utilities` for v3 syntax

#### Component Updates

- **LoginForm.tsx** (`frontend/src/components/auth/LoginForm.tsx`):
  - Removed self-contained card wrapper (delegated to AuthPage)
  - Added modern header section with title and subtitle
  - Enhanced input styling with gray-50 backgrounds and focus states
  - Improved button styling with transitions and hover effects
  - Better spacing with Tailwind utility classes

- **AuthPage.tsx** (`frontend/src/components/auth/AuthPage.tsx`):
  - Reduced document icon size for better visual balance
  - Changed icon background color to blue-600 for brand consistency
  - Maintained card wrapper for all auth forms

#### Bug Fixes

- Fixed Tailwind CSS not loading due to v4 incompatibility with CRA
- Resolved PostCSS configuration conflicts with CRACO
- Fixed double-card structure in authentication flow
- Corrected icon sizing issues in AuthPage

#### Documentation

- Configuration files properly documented inline
- All three config files (tailwind, postcss, craco) committed to repository

---

### Added - TF-111: Document ChatBot Feature (2025-01-09)

#### Features

- **Interactive Document ChatBot** - RAG-powered conversational interface
  - Real-time chat with uploaded documents
  - Context-aware responses using Claude API
  - Source citations with page references
  - Chat history persistence in PostgreSQL
  - Export conversations as Markdown documents

- **Chat-to-Document Export** - Convert conversations to reusable documents
  - Full conversation export with metadata
  - Automatic title generation from chat context
  - Integration with document library
  - Markdown formatting with timestamps
  - User attribution for library visibility

- **Enhanced Document Model** - Improved metadata handling
  - Dynamic `title` property from `doc_metadata`
  - Fallback to `original_filename` if no title
  - Support for chat-export source type
  - Full content storage in metadata for chat exports

#### Technical Changes

- New API Endpoints:
  - `POST /api/v1/chat/sessions` - Create chat session
  - `POST /api/v1/chat/message` - Send message
  - `GET /api/v1/chat/sessions/{id}` - Get session details
  - `POST /api/v1/chat/sessions/{id}/to-document` - Export to document
  - `GET /api/v1/chat/sessions/{id}/download` - Download as Markdown

- Enhanced Services:
  - `backend/services/chatbot_service.py` - PydanticAI-based chat logic
  - `backend/services/chat_export_service.py` - Conversation export
  - `backend/services/document_service.py` - Chat-export handling

- Database Models:
  - `backend/models/chat_db.py` - ChatSession & ChatMessage tables
  - Enhanced `Document` model with `@property title`

#### Frontend Components

- New React Components:
  - `ChatInterface.tsx` - Main chat UI
  - `ChatSidebar.tsx` - Session management
  - `MessageList.tsx` - Conversation display
  - `ChatInput.tsx` - Message input with file upload

#### Testing

- Comprehensive test suite with PostgreSQL integration:
  - `backend/tests/test_chat_api.py` - Chat API tests (3 tests)
  - `backend/tests/test_document_model.py` - Document model tests (6 tests)
  - `backend/tests/test_document_service.py` - Service tests (2 tests)
  - PostgreSQL-based integration tests with transaction isolation
  - 28/28 tests passing (100% pass rate)

#### Bug Fixes

- Fixed Markdown rendering in chat responses
- Fixed PydanticAI message history handling
- Fixed export button functionality (download & save)
- Fixed missing documents in library after export
- Fixed incomplete chat history in document preview
- Fixed SQLAlchemy deprecation warnings
- Removed obsolete test dependencies

#### Documentation

- Updated `backend/tests/README.md` - PostgreSQL test infrastructure
- Added comprehensive test documentation
- Updated `.claude/rules/CLAUDE.md` - Project status

---

### Added - TF-110: IBM Docling Integration (2025-01-06)

#### Features

- **IBM Docling Processor** - Modern document processing with advanced
features
  - Advanced PDF-Layout-Erkennung
  - Tabellen-Extraktion mit Strukturerhaltung
  - Multi-Format-Support (PDF, DOCX, PPTX, XLSX, Images)
  - OCR für gescannte Dokumente
  - Semantic Chunking basierend auf Dokumentstruktur
  - Erweiterte Metadaten-Extraktion (Sektionen, Tabellen, Bilder)

- **Legacy Processor Fallback** - Robust fallback implementation
  - PyPDF für PDF-Verarbeitung
  - python-docx für DOCX-Verarbeitung
  - Markdown-Support
  - Automatischer Fallback wenn Docling nicht verfügbar

- **Factory Pattern** - Dynamic processor selection
  - Environment-basierte Konfiguration (`DOCUMENT_PROCESSOR_TYPE`)
  - Auto-Detection mit Fallback
  - Backwards Compatible API

#### Technical Changes

- Neue Module:
  - `backend/services/document_processors/docling_processor.py`
  - `backend/services/document_processors/legacy_processor.py`
  - `backend/services/document_processors/processor_factory.py`
  - `backend/services/document_analyzers/` (für zukünftige Analyzer)

- Refactored `backend/services/docling_service.py`:
  - Delegiert Processing an Factory-Processor
  - Behält Backwards Compatible API

#### Dependencies

- Added:
  - `docling==2.23.0`
  - `docling-core==2.48.4`
  - `docling-ibm-models==3.9.1`
- Updated:
  - `python-docx==1.1.2` (required by Docling)
  - `numpy>=1.24.3` (flexible version for Docling compatibility)

#### Testing

- Added comprehensive test suite:
  - `backend/tests/test_docling_processor.py` - Unit tests for Docling
  - `backend/tests/test_legacy_processor.py` - Unit tests for Legacy
  - `backend/tests/test_processor_factory.py` - Integration tests
  - `backend/tests/test_processor_performance.py` - Performance benchmarks

#### Documentation

- Added `docs/features/DOCLING-INTEGRATION.md` - Complete integration guide
- Updated `README.md` - Added Docling to core features

#### Bug Fixes

- Fixed import paths in document processors
- Handled docling-core API changes with fallback imports
- Resolved dependency conflicts (python-docx, numpy)

### Added - TF-108: Production Deployment (2025-01-05)

#### Deployment Infrastructure

- **Render.com Multi-Service Architecture**
  - Backend API: <https://api.examcraft.talent-factory.xyz>
  - Frontend: <https://examcraft.talent-factory.xyz>
  - Qdrant Vector Database
  - PostgreSQL Database
  - Redis Cache

- **Environment Variables Management**
  - Environment sync tool (`scripts/sync_env_to_render.py`)
  - Production environment template (`.env.production`)
  - Comprehensive documentation (`docs/deployment/ENVIRONMENT-VARIABLES.md`)

- **Deployment Health Checks**
  - Health check script (`scripts/check_deployment.py`)
  - Automated testing of all endpoints
  - Service status monitoring

#### CI/CD Pipeline

- **GitLab CI/CD**
  - Automated testing on push
  - Pre-commit hooks for code quality
  - Deployment validation

#### Documentation

- Added deployment guides:
  - `docs/deployment/RENDER-DEPLOYMENT.md`
  - `docs/deployment/TESTING.md`
  - `docs/deployment/TROUBLESHOOTING.md`

### Fixed

- Database connection issues (missing password in DATABASE_URL)
- Health endpoint bugs (SQLAlchemy text() wrapper, async issues)
- Build timeout (removed sentence-transformers)
- Import errors (numpy always imported)

---

## [0.9.0] - 2024-12-20

### Added - TF-103: Qdrant Migration

#### Vector Database

- **Migrated from ChromaDB to Qdrant**
  - Better performance and scalability
  - Production-ready vector search
  - Improved embedding management

#### Features

- Qdrant client integration
- Vector search endpoints
- Document reindexing functionality

### Changed

- Removed ChromaDB dependencies
- Updated vector search implementation
- Optimized embedding storage

---

## [0.8.0] - 2024-12-15

### Added - Core Features

#### Document Processing

- PDF processing with PyPDF
- DOCX processing with python-docx
- Markdown support
- Text chunking with overlap

#### RAG System

- Qdrant vector storage
- Semantic search with OpenAI embeddings
- Context retrieval for question generation

#### Question Generation

- Claude API integration via PydanticAI
- Bloom Taxonomy support
- Structured answer generation
- Quality levels (A/B/C)

#### Frontend

- React 18 + TypeScript
- TanStack Query for API state
- Tailwind CSS + shadcn/ui components
- Responsive design

#### Backend

- FastAPI REST API
- PostgreSQL database
- Redis caching
- SQLAlchemy ORM

---

## [0.1.0] - 2024-11-01

### Added - Initial Setup

#### Project Structure

- Backend (FastAPI)
- Frontend (React)
- Database (PostgreSQL)
- Docker Compose setup

#### Basic Features

- Document upload
- Basic text extraction
- Simple question generation

---

## Release Notes

### Version 1.0.0 - Production Release

- Complete feature set implemented
- Production deployment on Render.com
- Comprehensive testing suite
- Full documentation
- CI/CD pipeline

### Version 0.9.0 - Qdrant Migration

- Improved vector search performance
- Production-ready database
- Better scalability

### Version 0.8.0 - Core Features

- RAG-based question generation
- Multi-format document support
- Modern web interface

---

## Roadmap

### Planned Features (TF-110 Continuation)

- [ ] Table Extractor Analyzer
- [ ] Layout Analyzer
- [ ] Metadata Enricher
- [ ] Custom Chunking Strategies
- [ ] Batch Processing
- [ ] Document Caching

### Future Enhancements

- [ ] User Authentication & Authorization (TF-57)
- [ ] Question Review Interface (TF-60)
- [ ] Exam Composition & Export (TF-56)
- [ ] Workshop Demo Materials (TF-58)
- [ ] Multi-language Support
- [ ] Advanced Analytics

---

## Contributors

- Daniel Senften (@dsenften) - Lead Developer
- Talent Factory Team

---

## License

MIT License - See LICENSE file for details
