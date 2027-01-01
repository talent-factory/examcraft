# Klassen und Studierende

!!! note "Tier-Hinweis"
    Klassen, Studi-Verlaufsstatistik und Cross-Exam-Auswertungen sind Enterprise-Features. Studierende werden jedoch in allen Tiers beim Resultat-Import automatisch angelegt oder von Hand erfasst und können eingesehen werden.

Mit Klassen gruppieren Sie Studierende und erhalten einen prüfungsübergreifenden Überblick über deren Leistungsentwicklung. Routen: `/auswertungen/klassen`, `/auswertungen/klassen/:classId`, `/auswertungen/studierende`, `/auswertungen/studierende/:studentId`.

![Klassen — Übersicht](../screenshots/klassen/klassen-liste.png)

## Klasse erstellen

1. Navigieren Sie zu **Auswertungen → Klassen**
2. Klicken Sie auf **Klasse anlegen**
3. Vergeben Sie einen Namen (z.B. „Informatik B 2026")
4. Optional: Beschreibung und Schuljahr eintragen
5. **Speichern** — die Klasse ist jetzt leer

## Studierende zuweisen

Wählen Sie die Klasse in der Liste und klicken Sie auf **Studierende zuweisen**. Im Dialog können Sie einzelne Studierende per Suche hinzufügen oder alle Prüflinge einer importierten Prüfung übernehmen.

!!! tip "Auto-Zuweisung beim Datei-Import"
    Enthält der Moodle-JSON-Export bei den Studierenden ein Feld `klasse` oder `class`, werden sie beim Import automatisch der passenden Klasse zugewiesen — ohne manuellen Schritt. Klassen, die noch nicht existieren, werden dabei ebenfalls automatisch angelegt.

## Klassen-Detail und Verlauf

![Klassen — Detail mit Verlaufs-Charts](../screenshots/klassen/klassen-detail.png)

Im Klassen-Detail sehen Sie für alle bisher absolvierten Prüfungen:

| Ansicht | Inhalt |
|---------|--------|
| Verlauf-Diagramm | Durchschnittswert pro Prüfung chronologisch |
| Prüfungsliste | Alle Prüfungen mit Datum, Durchschnitt und Erfolgsquote |
| Mitglieder-Liste | Alle Studierenden mit ihrem letzten Ergebnis |

## Studierenden-Übersicht

![Studierende — Stammdaten-Liste](../screenshots/klassen/studierende-liste.png)

Navigieren Sie zu **Auswertungen → Studierende** für eine institutionsweite Übersicht aller Prüflinge mit Name, E-Mail, Klasse(n) und letztem Prüfungsdatum.

### Studierende von Hand erfassen

Mit **Studierende/n erfassen** legen Sie eine Person ohne Resultat-Import an. Dieselbe Erfassung steht im Dialog «Neue Portfolio-Bewertung» bereit, wenn die Suche niemanden findet; die neue Person ist danach ausgewählt. Dort genügt die Berechtigung zum Verwalten von Portfolio-Bewertungen.

- **Externe Kennung** (Pflicht): genau der Wert, den der Resultat-Import liefert, also die E-Mail-Adresse beim Datei-Import oder die Moodle-Nutzer-ID bei der direkten Moodle-Anbindung. Gross- und Kleinschreibung zählt. Stimmt der Wert überein, verwendet ein späterer Import den bestehenden Eintrag; sonst entsteht ein zweiter.
- **Name** (optional): Fehlt er, ergänzt ihn ein späterer Import, sofern dieser einen Namen liefert.

Jede Kennung ist pro Institution nur einmal möglich.

### Studierende korrigieren oder löschen

Mit den Symbolen **Bearbeiten** und **Löschen** in der Liste ändern oder entfernen Sie eine Person. Nötig ist die Berechtigung `students:manage`.

- **Kennung oder Name korrigieren:** Resultate, Klassen und Portfolio-Bewertungen bleiben mit der Person verknüpft. Der Resultat-Import und die Noten-Rückgabe an Moodle finden die Person über die Kennung. Passen Sie sie deshalb genau dem Wert an, den Ihr Importweg liefert (siehe «Externe Kennung» oben). Frühere Namen bleiben beim Eintrag der Person gespeichert, ohne angezeigt zu werden. ExamCraft entfernt sie damit auch künftig aus Antworten und Portfolio-Unterlagen, bevor diese an die KI gehen.
- **Irrtümlich eingetragen:** War die bisherige Angabe falsch, zum Beispiel der Name einer anderen Person, kreuzen Sie das beim Korrigieren an. Sie wird dann nicht als früherer Name gespeichert. Die Angabe gilt für alles, was Sie in diesem Schritt ändern. Kreuzen Sie es nicht an, wenn die Person früher so hiess.
- **Früheren Namen entfernen:** Geben Sie den vollständigen Namen oder die E-Mail-Adresse ein. ExamCraft zeigt, bei welchen Personen diese Angabe als frühere gespeichert ist, und Sie entfernen sie dort einzeln. Teile eines Namens ergeben keinen Treffer. Name, Kennung und Resultate der Person bleiben unverändert.
- **Löschen:** Das geht nur, solange zur Person weder Prüfungsresultate noch Portfolio-Bewertungen vorhanden sind; andernfalls nennt die Meldung deren Anzahl. Klassenzuordnungen werden mitgelöscht. Das Löschen lässt sich nicht rückgängig machen.
- **Auf Verlangen samt allen Daten löschen:** Verlangt eine Person die Löschung ihrer Daten, wählen Sie nach dieser Meldung **Samt allen Daten löschen**. Der Dialog zeigt, was gelöscht wird. Sie bestätigen, dass keine Aufbewahrungspflicht entgegensteht oder die Noten ausserhalb von ExamCraft archiviert sind, und geben die Kennung ein. Liegt Ihre Anmeldung mehr als 10 Minuten zurück, melden Sie sich zuerst neu an.

!!! warning "Vor dem Löschen auf Verlangen"
    Exportieren Sie Noten, die Sie aufbewahren müssen, und erteilen Sie eine verlangte Auskunft vorher. Durchschnitte und Statistiken früherer Prüfungen ändern sich. Entfernen Sie die Person auch in Moodle: Ein erneuter Import derselben Datei legt sie samt Resultaten wieder an. Exportierte Dateien und an Moodle übertragene Noten bleiben bestehen, Sicherungen der Datenbank und der Dateien enthalten die Daten bis zu ihrem Ablauf. Importprotokolle können sie bis 90 Tage enthalten, KI-Anbieter gemäss ihren eigenen Fristen.

In einer persönlichen Institution finden Sie das Löschen auf Verlangen und **Früheren Namen entfernen** unter **Auswertungen → Studierende löschen**.

Läuft gerade ein Import, der die Person verwendet, sind das Löschen und das Ändern der Kennung erst danach möglich. Ergänzt der Import gerade einen fehlenden Namen, gilt das auch für das Ändern des Namens.

## Studierenden-Detail

![Studierende — Verlauf-Detail](../screenshots/klassen/studierende-detail.png)

Das Detail einer Studierenden zeigt:

- **Alle Submissions** chronologisch mit erreichter Punktzahl und Note
- **Verlauf-Chart** über alle Prüfungen
- **Bloom-Taxonomie-Mix** der bearbeiteten Fragen (falls Tags vergeben)
- **Stärken/Schwächen-Heatmap** pro Themengebiet (falls Tags vergeben)

## Nächste Schritte

- [:octicons-arrow-right-24: Moodle-Integration](moodle-integration.md)
- [:octicons-arrow-right-24: Auswertungen](auswertungen.md)
- [:octicons-arrow-right-24: Statistik](statistik.md)
- [:octicons-arrow-right-24: Subscription-Quotas](subscription.md)
