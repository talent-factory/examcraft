"""Tests for ``services.compliance_content`` (TF-746).

Pure unit tests — the content module has no DB/network dependency, so
these assert structural invariants (required Art. 28/32 elements are
present, subprocessor list is complete) rather than exact wording.
"""

from __future__ import annotations

import dataclasses
import re

from services.session_service import REAUTH_MAX_AGE, SESSION_MAX_AGE
from services.compliance_content import REVIEW_NOTICE, get_compliance_content

REQUIRED_SUBPROCESSORS = {
    "Anthropic",
    "OpenAI",
    "Fly.io",
    "Tigris",
    "Stripe",
    "PostgreSQL",
    "Redis",
    "Specula",
    "Google",
    "Microsoft",
    "SubscribeFlow",
    "tessera/Zitadel",
    "Brevo",
}

# Art. 28 Abs. 3 DSGVO lit. a-h — every AVV must address each of these.
REQUIRED_AVV_TOPICS = (
    "Gegenstand und Dauer",
    "Weisung",
    "Vertraulichkeit",
    "Art. 32",
    "Unterauftrag",
    "Betroffenenrechte",
    "Löschung",
    "Rückgabe",
    "Nachweis",
)

# Art. 32 DSGVO Schutzziele — every TOM annex must cover each category.
REQUIRED_TOM_CATEGORIES = (
    "Vertraulichkeit",
    "Integrität",
    "Verfügbarkeit",
    "Verfahren",
)


def test_avv_carries_the_review_notice() -> None:
    content = get_compliance_content()

    assert content.avv.draft_notice == REVIEW_NOTICE


def test_tom_carries_the_review_notice() -> None:
    content = get_compliance_content()

    assert content.tom.draft_notice == REVIEW_NOTICE


def test_entwurf_notice_is_no_longer_referenced_anywhere_in_the_compliance_content() -> (
    None
):
    """Regression test (TF-920): the draft/legal-review-pending notice was
    replaced by REVIEW_NOTICE once the internal DPO approved the content —
    "ENTWURF" must no longer appear anywhere in the compliance package.
    """
    content = get_compliance_content()
    full_text = str(dataclasses.asdict(content))

    assert "ENTWURF" not in full_text


def test_avv_covers_every_required_art_28_topic() -> None:
    content = get_compliance_content()
    full_text = " ".join(
        section.heading + " " + " ".join(section.paragraphs)
        for section in content.avv.sections
    )

    for topic in REQUIRED_AVV_TOPICS:
        assert topic in full_text, f"AVV missing required topic: {topic}"


def test_tom_covers_every_schutzziel_category() -> None:
    content = get_compliance_content()
    headings = [section.heading for section in content.tom.sections]

    for category in REQUIRED_TOM_CATEGORIES:
        assert any(category in heading for heading in headings), (
            f"TOM missing Schutzziel category: {category}"
        )


def test_subprocessor_list_includes_every_required_service() -> None:
    content = get_compliance_content()
    names = {sp.name for sp in content.subprocessors}

    for required in REQUIRED_SUBPROCESSORS:
        assert any(required in name for name in names), (
            f"Subprocessor list missing: {required}"
        )


def test_git_import_safeguards_are_documented_in_the_tom() -> None:
    """EXAMCRAFT-290: GitHub is the source of the Git import, not a subprocessor
    (the "not listed" check lives in the TF-926 test). The TOM names the
    safeguards of the import instead.
    """
    content = get_compliance_content()

    tom_text = " ".join(
        paragraph
        for section in content.tom.sections
        for paragraph in section.paragraphs
    )
    assert "Git-Import" in tom_text
    assert "Hooks" in tom_text
    assert "Redirects" in tom_text
    # EXAMCRAFT-291: retention of finished jobs is stated, the audit log is not
    # given a period it does not have.
    assert "90 Tage nach Abschluss" in tom_text
    assert "noch nicht festgelegt" in tom_text


def test_tom_states_the_retention_of_result_import_jobs() -> None:
    """EXAMCRAFT-369: the stated period is the one the sweep applies."""
    from tasks.maintenance_tasks import IMPORT_JOB_RETENTION

    (paragraph,) = [
        paragraph
        for section in get_compliance_content().tom.sections
        for paragraph in section.paragraphs
        if paragraph.startswith("Resultat-Import:")
    ]
    assert f"{IMPORT_JOB_RETENTION.days} Tage nach Abschluss" in paragraph


def test_sentry_is_no_longer_referenced_anywhere_in_the_compliance_content() -> None:
    """Regression test (TF-873): Sentry was replaced by the self-hosted
    Specula stack (TF-847 epic) and must no longer appear anywhere in the
    compliance package — not just the subprocessor list and TOM text, but
    also the AVV, the VVT text and the state-specific notes.
    """
    content = get_compliance_content()
    full_text = str(dataclasses.asdict(content))

    assert "Sentry" not in full_text


def test_tom_names_specula_as_the_self_hosted_error_tracking_system() -> None:
    """Regression test (TF-873): the TOM annex must credit Specula, not
    Sentry, as the (self-hosted) error-tracking system.
    """
    content = get_compliance_content()
    tom_text = " ".join(
        section.heading + " " + " ".join(section.paragraphs)
        for section in content.tom.sections
    )

    assert "Specula" in tom_text
    assert "selbst betrieben" in tom_text


def _document_text(document) -> str:
    return " ".join(
        section.heading + " " + " ".join(section.paragraphs)
        for section in document.sections
    )


def test_avv_and_tom_document_tessera_deletion_and_retention() -> None:
    """EXAMCRAFT-131: AVV §12 and TOM 5 must state that the account in the
    identity service is deleted first, and the TOM must carry the 90-day
    event-log and 30-day snapshot periods from ADR 0008.
    """
    content = get_compliance_content()
    avv_text = _document_text(content.avv)
    tom_text = _document_text(content.tom)

    assert "tessera/Zitadel" in avv_text
    assert "zuerst gelöscht" in avv_text
    assert "erst nach erfolgreicher Löschung" in avv_text
    assert "erst bei Erfolg" in tom_text
    assert "tessera/Zitadel" in tom_text
    assert "nach 90 Tagen" in tom_text
    assert "30 Tage aufbewahrt" in tom_text
    assert "Feldlöschung" in tom_text


def test_tessera_subprocessor_is_complete_and_self_hosted_in_eu() -> None:
    content = get_compliance_content()
    entry = next(sp for sp in content.subprocessors if "tessera/Zitadel" in sp.name)

    assert "selbst betrieben" in entry.name
    assert "Frankfurt" in entry.location
    assert "Kein Drittlandtransfer" in entry.transfer_mechanism
    assert "Art. 6 Abs. 1 lit. b" in entry.purpose


def test_llm_subprocessors_document_the_actual_processing_path() -> None:
    """Regression test (TF-748): the LLM providers are reached via the
    self-hosted gateway in Frankfurt, but inference itself leaves the EU.
    The entries must not drift back to an unspecified "Prüfung offen".
    """
    content = get_compliance_content()
    by_name = {sp.name: sp for sp in content.subprocessors}
    anthropic = next(sp for name, sp in by_name.items() if "Anthropic" in name)
    openai = next(sp for name, sp in by_name.items() if "OpenAI" in name)
    fly = next(sp for name, sp in by_name.items() if name.startswith("Fly.io, Inc."))

    for sp in (anthropic, openai):
        assert "LLM-Gateway" in sp.location
        assert "Frankfurt" in sp.location
        assert "Modelltraining" in sp.transfer_mechanism
        assert "Landesspezifika" not in sp.location
    assert "keine EU-Inferenzoption" in anthropic.location
    assert "Fragencheck" in anthropic.purpose
    assert "LLM-Gateway" in fly.purpose


def test_anthropic_purpose_lists_the_transmitted_question_fields() -> None:
    """EXAMCRAFT-383: the list must match what AI editing and the question
    check actually send: no topic and no chat history. The privacy policy
    carries the same list in four languages (pinned in LegalPages.test.tsx).
    """
    content = get_compliance_content()
    anthropic = next(sp for sp in content.subprocessors if "Anthropic" in sp.name)

    assert (
        "übermittelt werden Fragetyp, Schwierigkeit, Fragetext, "
        "Antwortoptionen, Musterlösung und Erklärung, bei der KI-Bearbeitung "
        "zusätzlich die Sprache der Frage und die jeweilige Anweisung der "
        "Lehrperson (Schnellaktion oder Freitext) für den gewählten "
        "Textblock, nicht aber der bisherige Chatverlauf)"
    ) in anthropic.purpose
    assert "Chat-Nachrichten" not in anthropic.purpose


def test_every_subprocessor_documents_location_and_change_notice() -> None:
    content = get_compliance_content()

    for sp in content.subprocessors:
        assert sp.location, f"{sp.name} missing location"
        assert sp.transfer_mechanism, f"{sp.name} missing transfer mechanism"
        assert sp.change_notice, f"{sp.name} missing change-notice policy"


def test_vvt_text_names_the_processor() -> None:
    content = get_compliance_content()

    assert "ExamCraft" in content.vvt_text
    assert "Talent Factory" in content.vvt_text


def test_state_specific_notes_flag_baden_wuerttemberg_and_hessen() -> None:
    content = get_compliance_content()
    text = content.state_specific_notes.heading + " ".join(
        content.state_specific_notes.paragraphs
    )

    assert "Baden-Württemberg" in text
    assert "Hessen" in text


def test_tom_session_lifetime_claim_matches_the_actual_configured_value() -> None:
    """Regression test: the TOM text once claimed "15 Minuten" while the
    code default was 30 — a factual drift a reader could not have caught.
    Derive the expected number from the code so the two can never silently
    diverge again. Also pins that the text no longer claims local passwords
    or JWTs (removed with EXAMCRAFT-132).
    """
    content = get_compliance_content()
    full_text = " ".join(
        section.heading + " " + " ".join(section.paragraphs)
        for section in content.tom.sections
    )

    assert f"Laufzeit von {SESSION_MAX_AGE.days} Tagen" in full_text
    assert "bcrypt" not in full_text
    assert "JWT" not in full_text


def test_avv_deletion_cross_reference_points_to_an_existing_tom_section() -> None:
    """Regression test: the AVV once referenced "TOM-Anlage Abschnitt 4"
    for the Löschautomatik, but that section actually covered CI/restore
    rehearsal — not deletion periods. Assert the cross-reference names a
    TOM section number that actually exists and whose heading is about
    retention/deletion.
    """
    content = get_compliance_content()
    avv_text = " ".join(
        section.heading + " " + " ".join(section.paragraphs)
        for section in content.avv.sections
    )

    match = re.search(r"TOM-Anlage Abschnitt (\d+)", avv_text)
    assert match, "AVV no longer cross-references a TOM-Anlage section number"

    referenced_number = match.group(1)
    tom_headings = [section.heading for section in content.tom.sections]
    referenced_heading = next(
        (h for h in tom_headings if h.startswith(f"{referenced_number}.")),
        None,
    )
    assert referenced_heading is not None, (
        f"AVV references TOM-Anlage Abschnitt {referenced_number}, "
        f"which does not exist (TOM headings: {tom_headings})"
    )
    assert "Löschfristen" in referenced_heading or "Speicherbegrenzung" in (
        referenced_heading
    ), (
        f"AVV's deletion cross-reference points at an unrelated section: {referenced_heading!r}"
    )


def test_question_check_is_documented_in_avv_and_tom() -> None:
    """EXAMCRAFT-233: the Fragencheck (AI hints on a question) must stay
    described as a non-blocking suggestion in the AVV processing
    description and as a human-final-decision measure in the TOM annex.
    """
    content = get_compliance_content()

    processing = next(
        s for s in content.avv.sections if s.heading.startswith("2. Art und Zweck")
    )
    processing_text = " ".join(processing.paragraphs)
    assert "Fragencheck" in processing_text
    assert "sperren nie" in processing_text

    integrity = next(s for s in content.tom.sections if s.heading.startswith("2."))
    human_control = [p for p in integrity.paragraphs if "Letztentscheidung" in p]
    assert human_control, "TOM integrity section lost the human-final-decision measure"
    assert "Fragencheck" in human_control[0]
    assert "Audit-Ereignis" in human_control[0]
    assert "ersetzen die fachliche Genehmigung" in processing_text
    assert "ohne Fragetext" in human_control[0]
    assert "nie automatisch angewendet" in human_control[0]

    retention = next(s for s in content.tom.sections if s.heading.startswith("5."))
    assert any(
        "serverseitig nicht gespeichert" in p and "Anthropic" in p
        for p in retention.paragraphs
    )


def test_github_is_documented_as_user_linked_not_as_a_subprocessor() -> None:
    """TF-926: the optional GitHub-repository link in Portfolio-Assessment
    is not a classic subprocessor (Talent Factory does not select or
    commission it — the user links their own account), so it must NOT
    appear in the AVV subprocessor list. The TOM annex must instead
    document the exception and point at the public privacy policy.
    """
    content = get_compliance_content()
    names = {sp.name for sp in content.subprocessors}

    assert not any("GitHub" in name for name in names), (
        "GitHub must not be listed as an AVV subprocessor — it is a "
        "user-linked third-party service, not one Talent Factory selects "
        "or commissions (see TF-926)"
    )

    tom_text = " ".join(
        section.heading + " " + " ".join(section.paragraphs)
        for section in content.tom.sections
    )
    assert "GitHub" in tom_text
    assert "Vom Nutzer selbst verknüpfte Drittdienste" in tom_text


def test_profile_picture_is_documented_in_avv_tom_and_vvt() -> None:
    """EXAMCRAFT-185: the profile picture (users.avatar_data) is a data type
    that must appear in the AVV data categories and deletion clause, the TOM
    deletion section and the VVT building block, and the OAuth subprocessor
    must mention the server-side picture fetch."""
    content = get_compliance_content()

    def section(doc, prefix: str) -> str:
        found = [s for s in doc.sections if s.heading.startswith(prefix)]
        assert len(found) == 1, f"section {prefix!r} not found exactly once"
        return " ".join(found[0].paragraphs)

    assert "Profilbild" in section(content.avv, "3. ")
    assert "Profilbild" in section(content.avv, "12. ")
    # EXAMCRAFT-188: a removed picture is not taken over again at login
    assert "erneut übernommen" not in section(content.avv, "12. ")
    assert "Profilbild" in section(content.tom, "5. ")
    assert "Profilbild" in content.vvt_text
    oauth = next((sp for sp in content.subprocessors if "OAuth" in sp.name), None)
    assert oauth is not None, "OAuth subprocessor missing"
    assert "Profilbild" in oauth.purpose


def test_tom_describes_deletion_of_a_single_document():
    """EXAMCRAFT-436: the approved wording, and the backup section it cites."""
    tom = get_compliance_content().tom.sections
    deletion = next(x for x in tom if x.heading.startswith("5."))
    assert (
        "Löscht eine Nutzerin oder ein Nutzer ein einzelnes Dokument, werden die "
        "Datei, der Datenbankeintrag und die daraus erzeugten Textabschnitte und "
        "Vektoren in der Vektor-Datenbank entfernt. Ist die Vektor-Datenbank "
        "vorübergehend nicht erreichbar, wird die Löschung vorgemerkt und "
        "stündlich wiederholt. Sicherungen (siehe Abschnitt 3) können die Daten "
        "weiterhin enthalten."
    ) in deletion.paragraphs
    backups = next(x for x in tom if x.heading.startswith("3."))
    assert "Backups" in " ".join(backups.paragraphs)


def test_erasure_of_a_student_on_request_is_described():
    """EXAMCRAFT-410: the conditions the endpoint enforces, and what remains."""
    content = get_compliance_content()
    deletion = next(x for x in content.tom.sections if x.heading.startswith("5."))
    (text,) = [p for p in deletion.paragraphs if p.startswith("Löschung auf Verlangen")]
    minutes = int(REAUTH_MAX_AGE.total_seconds() // 60)
    assert f"höchstens {minutes} Minuten alte Anmeldung" in text
    for remains in (
        "Sicherungen der Datenbank und der Dateien",
        "exportierte Dateien",
        "Moodle",
    ):
        assert remains in text
