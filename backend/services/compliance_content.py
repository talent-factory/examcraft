"""Static compliance-document content — DSGVO AVV/TOM package (TF-746).

Single source of truth for the AVV (Art. 28 DSGVO), the TOM annex
(Art. 32 DSGVO), the subprocessor list, the VVT text module for
schools, and the state-specific review notes. Both the public
frontend compliance page (``GET /api/v1/legal/compliance``) and the
PDF exporters (``services.compliance_pdf_service``) render from this
one module, so page and PDF content cannot drift apart.

REVIEW STATUS (TF-746 draft, reviewed & signed off under TF-920):
every document carries ``REVIEW_NOTICE`` confirming that the internal
DPO (Datenschutzbeauftragte) has reviewed and approved the content.
Content is grounded in what the codebase actually does today (Fly.io
Frankfurt hosting, force_https, audit_service.py, RBACService, the
backup/restore-rehearsal GitHub Actions workflows) — it does not claim
certifications or measures that are not implemented.
"""

from __future__ import annotations

from dataclasses import dataclass

from services.session_service import SESSION_MAX_AGE

# Keep the "Stand: ..." date below in sync with _LAST_UPDATED whenever the
# content changes — two independent literals that must not drift apart.
REVIEW_NOTICE = (
    "Freigegeben durch die interne Datenschutzbeauftragte der Talent "
    "Factory GmbH (Stand: Januar 2027). Dieses Dokument basiert auf "
    "gängigen DSGVO-Vorlagen (u. a. DSK-Struktur) und ersetzt keine "
    "individuelle Rechtsberatung für den Einzelfall."
)

_LAST_UPDATED = "Stand: Januar 2027"


@dataclass(frozen=True)
class ComplianceSection:
    heading: str
    paragraphs: tuple[str, ...]


@dataclass(frozen=True)
class ComplianceDocument:
    title: str
    last_updated: str
    # Historical name; carries REVIEW_NOTICE since TF-920. Kept unrenamed to
    # avoid rippling into the Pydantic schema, PDF exporter, TS interface and
    # frontend prop for what is a content-only change.
    draft_notice: str
    sections: tuple[ComplianceSection, ...]


@dataclass(frozen=True)
class Subprocessor:
    name: str
    purpose: str
    location: str
    transfer_mechanism: str
    change_notice: str


@dataclass(frozen=True)
class ComplianceContent:
    avv: ComplianceDocument
    tom: ComplianceDocument
    subprocessors: tuple[Subprocessor, ...]
    vvt_text: str
    state_specific_notes: ComplianceSection


def _build_avv() -> ComplianceDocument:
    sections = (
        ComplianceSection(
            "1. Gegenstand und Dauer der Verarbeitung",
            (
                "Gegenstand dieser Vereinbarung ist die Verarbeitung personen"
                'bezogener Daten durch die Talent Factory GmbH ("Auftrag'
                'nehmer") im Auftrag der Schule bzw. des Schulträgers '
                '("Auftraggeber") im Rahmen der Nutzung der Plattform '
                "ExamCraft AI zur Erstellung, Durchführung, Korrektur und "
                "Auswertung von Prüfungen.",
                "Die Vereinbarung gilt für die Dauer des zugrunde liegenden "
                "Hauptvertrags (Nutzungsvertrag / Lizenzvereinbarung) und "
                "endet automatisch mit dessen Beendigung, vorbehaltlich der "
                "in Abschnitt 7 geregelten Lösch- und Rückgabepflichten.",
            ),
        ),
        ComplianceSection(
            "2. Art und Zweck der Verarbeitung",
            (
                "Die Verarbeitung umfasst: Erfassung und Speicherung von "
                "hochgeladenen Unterrichtsmaterialien, KI-gestützte "
                "Generierung von Prüfungsfragen auf Basis dieser Materialien, "
                "KI-gestützte Bearbeitung von Fragen in der Review (Chat, "
                "Schnellaktionen und automatischer Fragencheck mit Hinweisen "
                "zu Konsistenz und Plausibilität; die Ergebnisse sind "
                "Vorschläge bzw. Hinweise, sperren nie und ersetzen die "
                "fachliche Genehmigung durch eine Lehrperson nicht), "
                "Erfassung und automatisierte Vorbewertung von Prüfungs"
                "antworten (als Vorschlag, nicht als finale Note), Erfassung "
                "und mehrphasige KI-gestützte Vorbewertung von hochgeladenen "
                "Portfolio- bzw. Projektarbeiten (ebenfalls als Vorschlag je "
                "Phase, nicht als finale Bewertung, bis eine Lehrperson jede "
                "Phase geprüft und bestätigt oder korrigiert hat), "
                "Speicherung von Prüfungs- und Portfolio-Bewertungs"
                "ergebnissen sowie Audit-Protokollierung sicherheits"
                "relevanter Vorgänge.",
            ),
        ),
        ComplianceSection(
            "3. Art der personenbezogenen Daten",
            (
                "Kontaktdaten von Lehrpersonen und Institutions-"
                "Administratoren (Name, E-Mail-Adresse, optional ein "
                "Profilbild), pseudonyme "
                "Kennungen von Lernenden (external_id — Klarnamen werden "
                "gemäss Systemdesign standardmässig nicht gespeichert), "
                "Prüfungsantworten und daraus abgeleitete Bewertungen, "
                "hochgeladene Portfolio-/Projektunterlagen (Dokumente "
                "bzw. optional vom Nutzer selbst verknüpfter GitHub-"
                "Repository-Inhalt) und daraus abgeleitete Bewertungen, "
                "technische Zugriffsdaten (IP-Adresse, User-Agent, "
                "Zeitstempel) im Audit-Log sowie Fragetexte, Musterlösungen "
                "und Chat-Nachrichten der KI-Bearbeitung in der Review "
                "(können unbeabsichtigt Personenangaben enthalten; die "
                "Nutzenden werden gebeten, keine Personendaten "
                "einzugeben).",
                "Das optionale Profilbild stammt entweder vom "
                "Anmeldedienst des Nutzers (derzeit Google; Übernahme "
                "beim Login) oder wird vom Nutzer selbst hochgeladen. Es "
                "wird serverseitig auf ein quadratisches PNG von 256 px "
                "umgerechnet (Metadaten wie EXIF/GPS entfallen) und als "
                "Binärdaten im Benutzerkonto in ExamCraft AI gespeichert. "
                "Es ist für den Nutzer selbst, für angemeldete Nutzer "
                "derselben Institution und für die Plattform-"
                "Administration sichtbar. Ein selbst hochgeladenes Bild "
                "wird beim Login nicht durch das Bild des Anmeldedienstes "
                "ersetzt.",
            ),
        ),
        ComplianceSection(
            "4. Kategorien betroffener Personen",
            (
                "Lernende (Schülerinnen und Schüler bzw. Studierende), "
                "Lehrpersonen, Institutions-Administratoren des "
                "Auftraggebers. Ein Profilbild wird nur von "
                "Benutzerkonten (Lehrpersonen, Institutions-"
                "Administratoren) gespeichert, nicht von Lernenden "
                "mit pseudonymer Kennung.",
            ),
        ),
        ComplianceSection(
            "5. Rechte und Pflichten des Auftraggebers",
            (
                "Der Auftraggeber ist im Sinne von Art. 4 Nr. 7 DSGVO "
                "Verantwortlicher für die Verarbeitung. Ihm obliegen die "
                "Prüfung der Rechtsgrundlage (Erforderlichkeit bzw. "
                "Einwilligung), die Information der betroffenen Personen "
                "sowie — soweit landesrechtlich vorgesehen — die Eintragung "
                "in das Verzeichnis von Verarbeitungstätigkeiten (siehe "
                "VVT-Textbaustein).",
            ),
        ),
        ComplianceSection(
            "6. Weisungsgebundenheit (Art. 28 Abs. 3 lit. a DSGVO)",
            (
                "Der Auftragnehmer verarbeitet personenbezogene Daten "
                "ausschliesslich auf dokumentierte Weisung des Auftraggebers, "
                "einschliesslich in Bezug auf Übermittlungen an ein "
                "Drittland, es sei denn, eine gesetzliche Verpflichtung "
                "besteht.",
            ),
        ),
        ComplianceSection(
            "7. Vertraulichkeit (Art. 28 Abs. 3 lit. b DSGVO)",
            (
                "Der Auftragnehmer stellt sicher, dass zur Verarbeitung "
                "befugte Personen sich zur Vertraulichkeit verpflichtet "
                "haben oder einer angemessenen gesetzlichen "
                "Verschwiegenheitspflicht unterliegen.",
            ),
        ),
        ComplianceSection(
            "8. Technische und organisatorische Massnahmen (Art. 32 DSGVO)",
            (
                "Der Auftragnehmer trifft die in der TOM-Anlage (separates "
                "Dokument) beschriebenen technischen und organisatorischen "
                "Massnahmen und passt diese dem Stand der Technik "
                "entsprechend fortlaufend an.",
            ),
        ),
        ComplianceSection(
            "9. Einsatz weiterer Auftragsverarbeiter (Unterauftragsverhältnisse, "
            "Art. 28 Abs. 3 lit. d DSGVO)",
            (
                "Der Auftraggeber erteilt eine allgemeine Genehmigung zum "
                "Einsatz der in der Subprozessoren-Liste (separates "
                "Dokument) genannten Unterauftragsverarbeiter. Der "
                "Auftragnehmer informiert den Auftraggeber vorab über jede "
                "beabsichtigte Änderung in Bezug auf die Hinzuziehung oder "
                "Ersetzung weiterer Auftragsverarbeiter gemäss der dort "
                "dokumentierten Änderungsbenachrichtigungs-Regelung; der "
                "Auftraggeber kann gegen solche Änderungen Einspruch "
                "erheben.",
            ),
        ),
        ComplianceSection(
            "10. Unterstützung bei der Wahrnehmung der Betroffenenrechte",
            (
                "Der Auftragnehmer unterstützt den Auftraggeber, soweit "
                "möglich, mit geeigneten technischen und organisatorischen "
                "Massnahmen bei der Erfüllung von Anträgen auf Wahrnehmung "
                "der in Kapitel III der DSGVO genannten Rechte der "
                "betroffenen Person (Auskunft, Berichtigung, Löschung, "
                "Einschränkung, Datenübertragbarkeit, Widerspruch). Die "
                "Plattform stellt hierfür API-Funktionen für Datenexport "
                "(Art. 20 DSGVO) und Löschantrag (Art. 17 DSGVO) bereit; "
                "diese betreffen Benutzerkonten. Verlangt eine lernende "
                "Person die Löschung, kann der Auftraggeber sie samt "
                "Resultaten und Portfolio-Bewertungen selbst in der "
                "Anwendung löschen (siehe TOM-Anlage Abschnitt 5).",
            ),
        ),
        ComplianceSection(
            "11. Unterstützung bei Sicherheit der Verarbeitung, Meldepflichten "
            "und Datenschutz-Folgenabschätzung (Art. 28 Abs. 3 lit. f DSGVO)",
            (
                "Der Auftragnehmer unterstützt den Auftraggeber unter "
                "Berücksichtigung der Art der Verarbeitung und der ihm zur "
                "Verfügung stehenden Informationen bei der Einhaltung der in "
                "den Art. 32 bis 36 DSGVO genannten Pflichten, insbesondere "
                "bei der Meldung von Datenschutzverletzungen und der "
                "Erstellung einer Datenschutz-Folgenabschätzung.",
            ),
        ),
        ComplianceSection(
            "12. Löschung und Rückgabe personenbezogener Daten",
            (
                "Nach Beendigung der Erbringung der Verarbeitungstätigkeiten "
                "löscht der Auftragnehmer sämtliche personenbezogenen Daten "
                "oder gibt sie nach Wahl des Auftraggebers zurück und löscht "
                "bestehende Kopien, soweit nicht eine gesetzliche "
                "Aufbewahrungspflicht entgegensteht. Nutzerinnen und Nutzer "
                "können die Löschung ihres Kontos jederzeit selbst "
                "beantragen; nach Ablauf einer 30-tägigen Widerrufsfrist "
                "wird die Löschung automatisiert durch einen täglichen "
                "Systemlauf ausgeführt (siehe TOM-Anlage Abschnitt 5). Die "
                "Löschung umfasst auch das Benutzerkonto im selbst "
                "betriebenen Identitätsdienst tessera/Zitadel; dieses wird "
                "zuerst gelöscht, die Daten in ExamCraft AI erst nach "
                "erfolgreicher Löschung. Ein gespeichertes Profilbild wird "
                "mit der Kontolöschung zusammen mit dem Benutzerkonto "
                "entfernt. Nutzerinnen und Nutzer können es zudem selbst "
                "entfernen; danach wird auch bei späteren Logins kein Bild "
                "des Anmeldedienstes mehr übernommen.",
                "Resultate von Lernenden werden bereits während der "
                "Vertragslaufzeit nach den vom Auftraggeber einstellbaren "
                "Fristen gelöscht, auf Verlangen der betroffenen Person auch "
                "vorher durch den Auftraggeber (siehe TOM-Anlage Abschnitt 5). "
                "Ob gesetzliche Aufbewahrungspflichten entgegenstehen, prüft "
                "der Auftraggeber.",
            ),
        ),
        ComplianceSection(
            "13. Nachweis- und Kontrollrechte (Art. 28 Abs. 3 lit. h DSGVO)",
            (
                "Der Auftragnehmer stellt dem Auftraggeber alle "
                "erforderlichen Informationen zum Nachweis der Einhaltung "
                "der in diesem Artikel niedergelegten Pflichten zur "
                "Verfügung und ermöglicht Überprüfungen — einschliesslich "
                "Inspektionen — durch den Auftraggeber oder einen anderen "
                "von ihm beauftragten Prüfer und trägt zu diesen bei.",
            ),
        ),
        ComplianceSection(
            "14. Haftung",
            (
                "Es gelten die gesetzlichen Haftungsregelungen der DSGVO "
                "sowie ergänzend die Haftungsregelungen des Hauptvertrags, "
                "soweit die DSGVO keine abweichenden zwingenden Vorgaben "
                "macht.",
            ),
        ),
        ComplianceSection(
            "15. Schlussbestimmungen",
            (
                "Sollten einzelne Bestimmungen dieser Vereinbarung "
                "unwirksam sein oder werden, bleibt die Wirksamkeit der "
                "übrigen Bestimmungen unberührt. Änderungen und Ergänzungen "
                "bedürfen der Textform.",
            ),
        ),
    )
    return ComplianceDocument(
        title="Muster — Auftragsverarbeitungsvertrag (AVV) nach Art. 28 DSGVO",
        last_updated=_LAST_UPDATED,
        draft_notice=REVIEW_NOTICE,
        sections=sections,
    )


def _build_tom() -> ComplianceDocument:
    sections = (
        ComplianceSection(
            "1. Vertraulichkeit (Art. 32 Abs. 1 lit. b DSGVO)",
            (
                "Zutrittskontrolle: Die Plattform läuft ausschliesslich in "
                "Rechenzentren des Hosting-Anbieters Fly.io am Standort "
                "Frankfurt am Main (EU); physischer Zutritt liegt in der "
                "Verantwortung des Anbieters gemäss dessen eigenen "
                "Sicherheitsmassnahmen.",
                "Zugangskontrolle: Die Authentifizierung erfolgt über den "
                "selbst betriebenen Identitätsdienst tessera/Zitadel (OIDC); "
                "ExamCraft AI speichert keine Passwörter. Eine Sitzung ist "
                "ein serverseitig geführtes Token (httpOnly-Cookie, in der "
                "Datenbank nur als SHA-256-Hash abgelegt) mit einer "
                f"absoluten Laufzeit von {SESSION_MAX_AGE.days} Tagen; der "
                "Status des Kontos wird bei jeder Anfrage geprüft. Alle "
                "Verbindungen werden per erzwungenem HTTPS (force_https) "
                "verschlüsselt.",
                "Zugriffskontrolle: Rollenbasierte Zugriffssteuerung (RBAC) "
                "beschränkt den Datenzugriff auf das jeweils erforderliche "
                "Mass je Rolle (Lehrperson, Institutions-Admin, Superuser); "
                "Mandantentrennung erfolgt auf Institutionsebene.",
                "Git-Import: Der Abruf öffentlicher Repositories ist auf "
                "github.com über https ohne Redirects fixiert und erfolgt "
                "ohne Zugangsdaten. Git läuft mit deaktivierten Hooks und "
                "ohne Symlinks; der Klon erfolgt ohne Checkout in ein "
                "temporäres Verzeichnis, das nach dem Vorgang gelöscht wird. "
                "Grösse, Dateianzahl, Dateigrösse, Laufzeit und Parallelität "
                "sind begrenzt. Zusätzlich wird geprüft, dass der Host auf "
                "öffentliche Adressen aufgelöst wird (Zusatzmassnahme, kein "
                "vollständiger Schutz gegen DNS-Rebinding).",
            ),
        ),
        ComplianceSection(
            "2. Integrität (Art. 32 Abs. 1 lit. b DSGVO)",
            (
                "Weitergabekontrolle: Datenübertragung erfolgt ausschliesslich "
                "TLS-verschlüsselt (erzwungenes HTTPS); Datenübermittlungen "
                "an Subprozessoren sind in der Subprozessoren-Liste "
                "dokumentiert.",
                "Eingabekontrolle: Sicherheitsrelevante Vorgänge (u. a. "
                "DSGVO-Aktionen wie Datenexport und Löschanträge, "
                "administrative Änderungen, Notenänderungen) werden "
                "durchgängig mit Zeitstempel, IP-Adresse und User-Agent "
                "protokolliert und sind über ein Audit-Log nachvollziehbar.",
                "Lesezugriffe auf Dokumente, die Dokumentsuche für "
                "KI-Funktionen in der Webanwendung sowie Exporte von "
                "Prüfungen, Prüfungsnoten, Chats und Prompts werden mit "
                "Zeitpunkt, "
                "Nutzerkennung, Institution, Endpunkt, Dokument-IDs und "
                "Trefferzahl sowie IP-Adresse und User-Agent protokolliert, "
                "jedoch ohne Suchtext, Titel und Dateinamen. Diese "
                "Zugriffsprotokolle sind nur für die Plattform-"
                "Administration einsehbar; Notenexporte sind zusätzlich für "
                "die Administration der Institution sichtbar. Der "
                "Datenexport einer Person enthält ihre eigenen Einträge.",
                "Menschliche Letztentscheidung bei KI-Funktionen: Ergebnisse "
                "der KI (u. a. KI-Bearbeitung und Fragencheck in der "
                "Review) sind Hinweise bzw. Vorschläge. Sie werden nie "
                "automatisch angewendet und sperren keine Frage; Änderungen "
                "und die Genehmigung einer Frage erfolgen ausschliesslich "
                "durch eine Lehrperson. Die Nutzung wird als Audit-Ereignis "
                "(KI-Bearbeitung übernommen, Fragencheck ausgeführt) "
                "protokolliert, mit Ereignistyp, Zeitpunkt, Nutzerkennung, "
                "Frage-ID und den technischen Zugriffsdaten des übrigen "
                "Audit-Logs, aber ohne Fragetext, Chat- und Hinweistexte.",
            ),
        ),
        ComplianceSection(
            "3. Verfügbarkeit und Belastbarkeit (Art. 32 Abs. 1 lit. b/c DSGVO)",
            (
                "Regelmässige automatisierte Backups der Datenbank, der "
                "Vektor-Datenbank und der hochgeladenen Dateien werden über eine geplante, tägliche "
                "Backup-Pipeline erstellt; zur Überprüfung der "
                "Wiederherstellbarkeit ist eine eigenständige, monatlich "
                "geplante Restore-Rehearsal-Pipeline eingerichtet.",
                "Die Infrastruktur ist containerbasiert und horizontal "
                "skalierbar; Fehler und Ausfälle werden über ein "
                "selbst betriebenes Error-Tracking-System (Specula, "
                "Frankfurt am Main/EU; ohne standardmässige Übermittlung "
                "personenbezogener Inhalte) überwacht.",
            ),
        ),
        ComplianceSection(
            "4. Verfahren zur regelmässigen Überprüfung, Bewertung und "
            "Evaluierung (Art. 32 Abs. 1 lit. d DSGVO)",
            (
                "Codeänderungen durchlaufen verpflichtend eine "
                "Continuous-Integration-Pipeline (automatisierte Tests, "
                "Linting) sowie eine Pull-Request-Review vor dem Deployment. "
                "Für die Wiederherstellbarkeit von Backups ist zusätzlich "
                "die in Abschnitt 3 genannte, monatlich geplante "
                "Restore-Rehearsal-Pipeline eingerichtet. Diese TOM-Anlage "
                "wird regelmässig auf ihre Aktualität geprüft.",
            ),
        ),
        ComplianceSection(
            "5. Speicherbegrenzung und Löschfristen (Art. 32 i.V.m. "
            "Art. 5 Abs. 1 lit. e DSGVO)",
            (
                "Chatverlauf und Fragencheck-Hinweise der KI-Bearbeitung "
                "werden von ExamCraft serverseitig nicht gespeichert; sie "
                "werden nur im Browser der Lehrperson gehalten. Es gibt "
                "dafür keine eigene Aufbewahrungsfrist und keine Änderung "
                "an der Löschautomatik. Für die Verarbeitung beim "
                "Subprozessor Anthropic gelten dessen in der "
                "Subprozessoren-Liste genannten Aufbewahrungsregeln.",
                "Nutzerinnen und Nutzer können die Löschung ihres Kontos "
                "über die Plattform selbst beantragen (Art. 17 DSGVO); nach "
                "einer 30-tägigen Widerrufsfrist wird das Konto samt "
                "personenbezogener Daten automatisiert gelöscht. Ein "
                "täglicher, geplanter Systemlauf ermittelt fällige "
                "Löschungen und führt sie aus, ohne dass eine manuelle "
                "Aktion durch den Auftragnehmer erforderlich ist. Die "
                "Löschung erfasst zuerst das Benutzerkonto im selbst "
                "betriebenen Identitätsdienst tessera/Zitadel und erst bei "
                "Erfolg die Daten in ExamCraft AI. Das Profilbild liegt in "
                "der Benutzerzeile und wird dabei mit gelöscht; "
                "Datenbank-Sicherungen (siehe Abschnitt 3) können es bis zu "
                "ihrem Ablauf weiterhin enthalten.",
                "Löscht eine Nutzerin oder ein Nutzer ein einzelnes Dokument, "
                "werden die Datei, der Datenbankeintrag und die daraus "
                "erzeugten Textabschnitte und Vektoren in der Vektor-Datenbank "
                "entfernt. Ist die Vektor-Datenbank vorübergehend nicht "
                "erreichbar, wird die Löschung vorgemerkt und stündlich "
                "wiederholt. Sicherungen (siehe Abschnitt 3) können die Daten "
                "weiterhin enthalten.",
                "Im Identitätsdienst verbleiben technische Anmeldedaten "
                "(IP-Adresse, User-Agent, Spracheinstellung des Browsers) "
                "in den Ereignisprotokollen; ein geplanter Löschlauf "
                "entfernt sie nach 90 Tagen. Die Profildaten gelöschter "
                "Konten bleiben in den Ereignisprotokollen bestehen, bis "
                "eine Feldlöschung die Felder leert (Einträge werden nicht "
                "gelöscht). Tägliche Sicherungen des "
                "Identitätsdienstes werden 30 Tage aufbewahrt; nach einer "
                "Wiederherstellung werden Löschlauf und Feldlöschung erneut "
                "ausgeführt.",
                "Git-Import: Beendete Importaufträge (Repository-URL, "
                "Branch, Commit, ausgewählte Dateipfade, Ergebnisse) werden "
                "90 Tage nach Abschluss durch einen täglichen, geplanten "
                "Systemlauf gelöscht; laufende Aufträge bleiben unberührt. "
                "Die Herkunftsangabe am importierten Dokument folgt dem "
                "Dokument. Der Audit-Protokolleintrag des Imports enthält "
                "keinen Dateipfad; eine allgemeine Aufbewahrungsfrist für "
                "das übrige Audit-Protokoll (ohne Zugriffsprotokolle) ist "
                "noch nicht festgelegt und wird separat geklärt "
                "(EXAMCRAFT-297).",
                "Zugriffsprotokolle werden nach 12 Monaten durch einen "
                "täglichen, geplanten Systemlauf gelöscht. Notenexporte "
                "und Datenexporte nach DSGVO zählen zum übrigen "
                "Audit-Protokoll.",
                "Resultat-Import: Beendete Importaufträge für "
                "Prüfungsresultate (Dateiname oder Moodle-Quiz-Angaben, "
                "auslösende Person, Zähler sowie Warnungen und "
                "Fehlermeldungen, die importierte Werte enthalten können) "
                "werden 90 Tage nach Abschluss durch einen "
                "täglichen, geplanten Systemlauf gelöscht; laufende "
                "Aufträge bleiben unberührt. Die importierten Resultate und "
                "Bewertungen sind davon nicht betroffen.",
                "Resultate von Lernenden: Ein täglicher, geplanter Systemlauf "
                "löscht Antworten, Rohdaten des Imports und KI-Begründungen "
                "standardmässig nach 12 Monaten (365 Tagen) und das ganze "
                "Resultat samt Noten, Notizen und Notenhistorie nach 24 "
                "Monaten (730 Tagen). Die Frist beginnt mit dem Prüfungsdatum "
                "oder der letzten Abgabe, je nachdem, was später ist, sonst "
                "mit dem Import; in den ersten 90 Tagen nach dem Import wird "
                "nichts gelöscht. Der Auftraggeber kann beide Fristen "
                "zwischen 90 Tagen und 5 Jahren festlegen; nach einer "
                "Verkürzung ruht die Löschung 30 Tage. Für Institutionen, die "
                "bei der Einführung dieser Fristen bereits bestanden, beginnt "
                "die Löschung 60 Tage danach. Benutzerinnen und Benutzer der "
                "Institution, die diese Fristen einstellen dürfen, bei "
                "persönlichen Institutionen deren Inhaberin oder Inhaber, "
                "werden bei der Einführung und danach höchstens einmal pro "
                "Monat per E-Mail informiert, wenn in den nächsten 60 Tagen "
                "Resultate ablaufen. Die E-Mail enthält den Namen der "
                "Institution, Fristen, Anzahlen und Daten, aber keine Angaben "
                "zu Lernenden oder einzelnen Prüfungen. Nach dem Löschen der "
                "Antworten bleibt bis zur Löschung des Resultats ein "
                "technischer Schlüssel bestehen: bei Datei-Importen ein "
                "Prüfwert (SHA-256), der ohne Startzeit auch aus den Antworten "
                "berechnet ist, bei der Moodle-Direktverbindung die "
                "Versuchsnummer von Moodle. Er dient nur dazu, bereits "
                "importierte Versuche zu erkennen. Datenbank-Sicherungen (siehe "
                "Abschnitt 3) können gelöschte Resultate bis zu ihrem Ablauf "
                "weiterhin enthalten.",
                "Noch keine automatische Aufbewahrungsfrist während der "
                "Vertragslaufzeit besteht für Stammdaten der Lernenden "
                "(Kennung, Anzeigename, Klassenzugehörigkeit) und für "
                "Portfolio-Bewertungen. Sie bleiben bestehen, bis sie "
                "von Hand oder nach Vertragsende gelöscht werden.",
                "Studierende: Berechtigte Personen der Institution können "
                "Kennung und Namen von Studierenden berichtigen und Einträge "
                "löschen, zu denen weder Prüfungsresultate noch "
                "Portfolio-Bewertungen vorhanden sind. Das Audit-Protokoll "
                "hält den Vorgang ohne Kennung und Namen fest. "
                "Nach einer Berichtigung bleiben frühere Namen beim Eintrag "
                "gespeichert, soweit sie nötig sind, um sie vor der "
                "Übermittlung an KI-Dienste aus Texten der Person zu "
                "entfernen. Als irrtümlich bezeichnete Angaben werden nicht "
                "als frühere Namen gespeichert. Frühere Namen werden in der "
                "Anwendung nicht angezeigt. Berechtigte Personen können einen "
                "ihnen bekannten Namen eingeben, sehen, bei welchen Einträgen "
                "er gespeichert ist, und ihn dort entfernen. Sonst werden "
                "frühere Namen mit dem Eintrag gelöscht. "
                "Datenbank-Sicherungen (siehe Abschnitt 3) können gelöschte "
                "Einträge bis zu ihrem Ablauf weiterhin enthalten.",
                "Zusammenführen: Berechtigte Personen können zwei Einträge "
                "derselben Person zusammenführen. Prüfungsresultate, "
                "Klassenzuordnungen und Portfolio-Bewertungen gehen auf den "
                "verbleibenden Eintrag über, der andere wird gelöscht. Für die "
                "Namen des gelöschten Eintrags gilt dasselbe wie nach einer "
                "Berichtigung. Der Vorgang lässt sich nicht rückgängig machen. "
                "Das Audit-Protokoll hält ihn ohne Kennung und Namen fest.",
                "Löschung auf Verlangen (Art. 17 DSGVO): Dieselben Personen, "
                "bei persönlichen Institutionen deren Inhaberin oder Inhaber, "
                "können Studierende samt Prüfungsresultaten (Antworten, "
                "Noten, Notizen, Notenhistorie), Klassenzuordnungen und "
                "Portfolio-Bewertungen einschliesslich der Dateien löschen. "
                "Voraussetzung sind eine höchstens 10 Minuten alte Anmeldung, "
                "die Eingabe der Kennung und die Bestätigung, dass keine "
                "Aufbewahrungspflicht entgegensteht oder die Noten ausserhalb "
                "der Plattform archiviert sind. Während laufender Importe, "
                "Bewertungen und Übertragungen an Moodle ist die Löschung "
                "gesperrt. Das Audit-Protokoll "
                "hält interne Nummer und Anzahl der gelöschten Daten fest, bei "
                "Versuchen, die an der Anmeldung, der Kennung, einem laufenden "
                "Vorgang oder einem Fehler scheitern, auch den Grund; Kennung "
                "und Namen enthält es nicht. Nicht "
                "erfasst sind Sicherungen der Datenbank und der Dateien bis zu "
                "ihrem Ablauf, "
                "Importprotokolle (90 Tage), Kopien bei KI-Anbietern gemäss "
                "deren Fristen, "
                "bereits exportierte Dateien und an Moodle übertragene Noten. "
                "Ein erneuter Import derselben Moodle-Daten legt die Person "
                "wieder an.",
            ),
        ),
        ComplianceSection(
            "6. Auftragskontrolle",
            (
                "Der Auftragnehmer verarbeitet Daten ausschliesslich auf "
                "dokumentierte Weisung des Auftraggebers (siehe AVV Abschnitt "
                "6). Der Einsatz von Subprozessoren ist vertraglich an die "
                "gleichen datenschutzrechtlichen Pflichten gebunden und in "
                "der Subprozessoren-Liste dokumentiert.",
                "Ausgenommen von diesem AVV/TOM-Paket sind optionale "
                "Drittdienste, die eine Nutzerin oder ein Nutzer selbst mit "
                "dem eigenen Konto verknüpft (z. B. eine GitHub-Repository-"
                "Anbindung bei der Portfolio-Bewertung) — hierfür besteht "
                "keine Auftragsverarbeitung durch Talent Factory; siehe die "
                'öffentliche Datenschutzerklärung, Abschnitt "Vom Nutzer '
                'selbst verknüpfte Drittdienste".',
            ),
        ),
    )
    return ComplianceDocument(
        title="Anlage — Technische und organisatorische Massnahmen (TOM) "
        "nach Art. 32 DSGVO",
        last_updated=_LAST_UPDATED,
        draft_notice=REVIEW_NOTICE,
        sections=sections,
    )


_CHANGE_NOTICE_STANDARD = (
    "Änderungen an dieser Liste (neuer Subprozessor, Wechsel des "
    "Sitzes/der Region, geänderter Transfermechanismus) werden mindestens "
    "30 Tage im Voraus auf dieser Seite dokumentiert; Institutions-"
    "Administratoren werden zusätzlich per E-Mail an die hinterlegte "
    "Kontaktadresse benachrichtigt."
)


def _build_subprocessors() -> tuple[Subprocessor, ...]:
    return (
        Subprocessor(
            name="Anthropic PBC",
            purpose="KI-gestützte Fragengenerierung, Korrektur- und "
            "Bewertungsvorschläge (inkl. Portfolio-Vorbewertung), "
            "KI-gestützte Bearbeitung von Fragen in der Review (Chat, "
            "Schnellaktionen und Fragencheck mit Hinweisen zu Konsistenz "
            "und Plausibilität; übermittelt werden Fragetyp, "
            "Schwierigkeit, Fragetext, Antwortoptionen, Musterlösung und "
            "Erklärung, bei der KI-Bearbeitung zusätzlich die Sprache der "
            "Frage und die jeweilige Anweisung der Lehrperson (Schnellaktion "
            "oder Freitext) für den gewählten Textblock, nicht aber der "
            "bisherige Chatverlauf), Hilfe- und Dokumenten-Chat sowie Prompt-Assistent "
            "(Claude-Modelle)",
            location="USA; die Anthropic-API verarbeitet Anfragen "
            "standardmässig in Rechenzentren weltweit und bietet keine "
            "EU-Inferenzoption. Anfragen laufen über das selbst betriebene "
            "LLM-Gateway in Frankfurt am Main (Fly.io).",
            transfer_mechanism="EU-Standardvertragsklauseln (SCC); "
            "laut Anbieterrichtlinien (Stand Oktober 2026) werden Ein- und "
            "Ausgaben standardmässig innerhalb von 30 Tagen gelöscht, mit "
            "Ausnahmen u. a. bei Verstössen gegen die Nutzungsrichtlinie, "
            "gesetzlichen Pflichten oder aktiv übermitteltem Feedback, und "
            "standardmässig nicht zum Modelltraining verwendet. "
            "Zero-Data-Retention ist aktuell nicht vertraglich zugesichert.",
            change_notice=_CHANGE_NOTICE_STANDARD,
        ),
        Subprocessor(
            name="OpenAI, L.L.C.",
            purpose="Embeddings für die semantische Dokumentensuche (RAG) "
            "und die Suche in Prompt-Vorlagen",
            location="USA; eine EU-Datenresidenz ist nicht eingerichtet. "
            "Anfragen laufen über das selbst betriebene LLM-Gateway in "
            "Frankfurt am Main (Fly.io).",
            transfer_mechanism="EU-Standardvertragsklauseln (SCC); "
            "laut Anbieterrichtlinien (Stand Oktober 2026) werden Ein- und "
            "Ausgaben standardmässig bis zu 30 Tage zur Missbrauchserkennung "
            "gespeichert (länger bei gesetzlicher Pflicht) und "
            "standardmässig nicht zum Modelltraining verwendet. Ob eine "
            "reduzierte Aufbewahrung (Zero-Data-Retention) vereinbart ist, "
            "wird derzeit geprüft.",
            change_notice=_CHANGE_NOTICE_STANDARD,
        ),
        Subprocessor(
            name="Fly.io, Inc.",
            purpose="Hosting der Plattform (Applikationsserver, "
            "Datenbank, Vektor-Datenbank, Warteschlange, LLM-Gateway)",
            location='Frankfurt am Main, Deutschland (EU) — primary_region "fra"',
            transfer_mechanism="Verarbeitung innerhalb der EU, kein Drittlandtransfer",
            change_notice=_CHANGE_NOTICE_STANDARD,
        ),
        Subprocessor(
            name="Fly.io Tigris (Objektspeicher)",
            purpose="Speicherung hochgeladener Unterrichtsmaterialien und "
            "generierter Exportdateien (S3-kompatibler Objektspeicher)",
            location="Tigris ist standardmässig global-verteilt "
            "(multi-region); eine EU-exklusive Zusicherung erfordert eine "
            "gesonderte Regionsprüfung — siehe Landesspezifika",
            transfer_mechanism="EU-Standardvertragsklauseln (SCC), soweit "
            "die Speicherung ausserhalb der EU erfolgt",
            change_notice=_CHANGE_NOTICE_STANDARD,
        ),
        Subprocessor(
            name="Stripe Payments Europe, Ltd.",
            purpose="Zahlungsabwicklung für kostenpflichtige Abonnements",
            location="EU/Irland (Zahlungsdaten); ggf. Sub-Verarbeitung "
            "ausserhalb der EU gemäss Stripe-eigenem AVV",
            transfer_mechanism="EU-Standardvertragsklauseln (SCC) gemäss "
            "Stripe-Auftragsverarbeitungsvertrag",
            change_notice=_CHANGE_NOTICE_STANDARD,
        ),
        Subprocessor(
            name="PostgreSQL / Redis (selbst betrieben)",
            purpose="Primärdatenbank und Session-/Cache-Speicher",
            location="Frankfurt am Main, Deutschland (EU) — als Fly.io-"
            "App im gleichen Rechenzentrum wie die Applikation betrieben",
            transfer_mechanism="Kein Drittlandtransfer (Selbstbetrieb "
            "innerhalb der EU)",
            change_notice=_CHANGE_NOTICE_STANDARD,
        ),
        Subprocessor(
            name="Specula (selbst betrieben)",
            purpose="Error-Tracking, Traces und strukturiertes Logging "
            "(Backend, Worker, Frontend) sowie Session-Replay-"
            "Aufzeichnungen der Web-Oberfläche (Eingaben und Texte "
            "standardmässig maskiert); ohne standardmässige "
            "Übermittlung weiterer personenbezogener Inhalte",
            location="Frankfurt am Main, Deutschland (EU) — als Fly.io-"
            "App im gleichen Rechenzentrum wie die Applikation betrieben",
            transfer_mechanism="Kein Drittlandtransfer (Selbstbetrieb "
            "innerhalb der EU)",
            change_notice=_CHANGE_NOTICE_STANDARD,
        ),
        Subprocessor(
            name="SubscribeFlow (selbst betrieben)",
            purpose="Newsletter-Anmeldung (Double-Opt-in) und Versand "
            "sämtlicher E-Mails (Newsletter sowie Transaktions-Mails "
            "wie Verifizierung und Benachrichtigungen, seit TF-764)",
            location="Frankfurt am Main, Deutschland (EU) — als Fly.io-"
            "App im gleichen Rechenzentrum wie die Applikation betrieben",
            transfer_mechanism="Kein Drittlandtransfer (Selbstbetrieb "
            "innerhalb der EU)",
            change_notice=_CHANGE_NOTICE_STANDARD,
        ),
        Subprocessor(
            name="tessera/Zitadel (selbst betrieben)",
            purpose="Anmeldung und Benutzerkonto («Talent Factory Login»: "
            "E-Mail, Name, Passwort-Hash, bevorzugte Sprache, technische "
            "Anmeldedaten) sowie Vermittlung der optionalen "
            "Single-Sign-On-Anbieter; Bestandskonten werden einmalig "
            "übernommen (Art. 6 Abs. 1 lit. b DSGVO)",
            location="Frankfurt am Main, Deutschland (EU) — als Fly.io-"
            "App im gleichen Rechenzentrum wie die Applikation betrieben",
            transfer_mechanism="Kein Drittlandtransfer (Selbstbetrieb "
            "innerhalb der EU)",
            change_notice=_CHANGE_NOTICE_STANDARD,
        ),
        Subprocessor(
            name="Brevo (Sendinblue SA)",
            purpose="E-Mail-Versand für Newsletter- und "
            "Transaktions-Mails als Transport-Anbieter von SubscribeFlow",
            location="Frankreich (EU)",
            transfer_mechanism="Sitz und Transfermechanismus mit "
            "Rechtsabteilung/DPO in Abklärung — als EU-Anbieter "
            "voraussichtlich kein Drittlandtransfer, dies ist jedoch "
            "noch nicht rechtlich bestätigt",
            change_notice=_CHANGE_NOTICE_STANDARD,
        ),
        Subprocessor(
            name="Google LLC / Microsoft Corporation (OAuth-Provider)",
            purpose="Optionale Single-Sign-On-Anmeldung, vermittelt über "
            "tessera/Zitadel; verarbeitet nur Identitätsdaten des "
            "anmeldenden Nutzers (E-Mail, Name, ggf. Bild-URL), sofern der "
            "Nutzer diese Anmeldeart aktiv wählt; beim Login ruft der "
            "ExamCraft-Server die vom Anbieter gelieferte Profilbild-URL "
            "ab (die Server-IP-Adresse wird dem Anbieter dabei bekannt)",
            location="USA (OAuth-Identitätsdienste)",
            transfer_mechanism="EU-Standardvertragsklauseln (SCC) gemäss "
            "Google/Microsoft-Datenverarbeitungsbedingungen",
            change_notice=_CHANGE_NOTICE_STANDARD,
        ),
    )


_VVT_TEXT = """Verzeichnis von Verarbeitungstätigkeiten — Textbaustein für Schulen

Bezeichnung der Verarbeitungstätigkeit: Erstellung, Durchführung und
Korrektur von Prüfungen mittels ExamCraft AI

Verantwortlicher: [Schule/Schulträger einsetzen]
Auftragsverarbeiter: Talent Factory GmbH, Hofstattweg 6, 3422 Kirchberg BE
(siehe AVV vom [Datum])

Zweck der Verarbeitung: Digitale Erstellung, Durchführung und
KI-unterstützte Vorkorrektur von Prüfungen für Lernende der Schule;
KI-generierte Bewertungen sind Vorschläge und werden durch eine
Lehrperson geprüft und freigegeben.

Kategorien betroffener Personen: Lernende, Lehrpersonen,
Institutions-Administratoren.

Kategorien personenbezogener Daten: Pseudonyme Lernenden-Kennungen,
Prüfungsantworten, Bewertungen, Kontaktdaten von Lehrpersonen/Admins
(optional mit Profilbild), technische Zugriffsprotokolle.

Empfänger: Talent Factory GmbH als Auftragsverarbeiter; die in der
Subprozessoren-Liste genannten Unterauftragsverarbeiter (u. a. für
KI-Inferenz, Hosting, E-Mail-Versand).

Fristen für die Löschung: Kontolöschung auf Antrag der betroffenen
Person, automatisiert nach einer 30-tägigen Widerrufsfrist (siehe
TOM-Anlage Abschnitt 5); Prüfungsantworten standardmässig nach 12
Monaten, Noten nach 24 Monaten [eigene Fristen der Schule einsetzen],
auf Verlangen der betroffenen Person vorher, soweit keine
Aufbewahrungspflicht entgegensteht;
Stammdaten der Lernenden und Portfolio-Bewertungen ohne automatische
Frist; vollständige Löschung/Rückgabe sämtlicher
Daten nach Vertragsende.

Technische und organisatorische Massnahmen: siehe TOM-Anlage der
Talent Factory GmbH (separates Dokument).

Hinweis: Dieser Textbaustein ersetzt keine Rechtsberatung. Schulen
sollten den Eintrag vor Übernahme in das eigene Verzeichnis von
Verarbeitungstätigkeiten (Art. 30 DSGVO) durch die jeweils zuständige
Datenschutzbeauftragte Person prüfen lassen."""


_STATE_SPECIFIC_NOTES = ComplianceSection(
    "Landesspezifika — Prüfhinweis für Legal",
    (
        "Die schulrechtlichen Vorgaben zum Einsatz digitaler "
        "Lernplattformen und KI-Systeme unterscheiden sich zwischen den "
        "Bundesländern und sind vor einer Landesfassung durch einen "
        "Datenschutz-/IT-Rechtsspezialisten zu prüfen.",
        "Baden-Württemberg: § 115b SchulG regelt die Verarbeitung "
        "personenbezogener Daten durch Schulen bei der Nutzung digitaler "
        "Verfahren; zusätzlich sind die Vorgaben der DSK-Orientierungshilfe "
        '"KI und Datenschutz" sowie ggf. landesspezifische '
        "IT-Sicherheitsvorgaben zu berücksichtigen.",
        "Hessen: landesspezifische Vorgaben zur Auftragsverarbeitung im "
        "Schulbereich (u. a. Anforderungen des Hessischen Kultusministeriums "
        "an digitale Lernmittel) sind gesondert zu prüfen; eine hessische "
        "Landesfassung dieses AVV-Pakets liegt noch nicht vor.",
        "Diese Liste ist nicht abschliessend — weitere Länder sind bei "
        "Bedarf zu ergänzen. Bis zum Vorliegen geprüfter Landesfassungen "
        "gilt ausschliesslich die allgemeine Muster-AVV.",
    ),
)


def get_compliance_content() -> ComplianceContent:
    """Return the full compliance-document package (AVV, TOM, ...)."""
    return ComplianceContent(
        avv=_build_avv(),
        tom=_build_tom(),
        subprocessors=_build_subprocessors(),
        vvt_text=_VVT_TEXT,
        state_specific_notes=_STATE_SPECIFIC_NOTES,
    )
