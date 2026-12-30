"""SubscribeFlow templates of the retention emails (EXAMCRAFT-301).

One template per kind and language, because the subject line belongs to the
template. Provisioned by ``scripts/provision_subscribeflow_email.py``, sent by
``EmailService.send_retention_notice``. Wording approved by Daniel, 2026-12-29.
"""

from dataclasses import dataclass, replace
from typing import Any


@dataclass(frozen=True)
class _Copy:
    subject: str
    greeting: str
    # HTML fragments, one block each
    body: tuple[str, ...]
    todo_title: str
    todo: tuple[str, ...]
    button: str
    closing: str


def _bullets(*items: str) -> str:
    return "<ul>" + "".join(f"<li>{item}</li>" for item in items) + "</ul>"


def _if_results(sentence: str) -> str:
    # No dates without results, and no answer date once all answers are emptied.
    return "{% if first_answers and first_results %}" + sentence + "{% endif %}"


_ANNOUNCEMENT = {
    "de": _Copy(
        subject="ExamCraft löscht alte Prüfungsresultate künftig automatisch",
        greeting="Guten Tag",
        body=(
            "ExamCraft bewahrt Resultate von Studierenden künftig nicht mehr "
            "unbegrenzt auf. Nach Ablauf der Frist werden sie automatisch und "
            "endgültig gelöscht. Für {{ institution }} gilt:",
            _bullets(
                "Antworten und KI-Begründungen: {{ answer_days }} Tage nach der Prüfung",
                "Noten, Notizen und Notenhistorie: {{ grade_days }} Tage nach der "
                "Prüfung",
            ),
            "Die Löschung ist ab dem {{ active_from }} aktiv. Prüfungen und Fragen "
            "bleiben bestehen.",
            _if_results(
                "Nach heutigem Stand werden die ersten Antworten am "
                "{{ first_answers }} gelöscht, die ersten Noten am "
                "{{ first_results }}."
            ),
        ),
        todo_title="Das ist zu tun:",
        todo=(
            "Prüfen Sie, ob die Fristen für Ihre Institution passen. Sie lassen "
            "sich zwischen 90 Tagen und 5 Jahren einstellen: Admin-Panel → "
            "Aufbewahrung.",
            "Exportieren Sie Noten, die Sie länger aufbewahren müssen, vor Ablauf "
            "der Frist. Für die Archivierung ist Ihre Institution verantwortlich.",
        ),
        button="ExamCraft öffnen",
        closing="Freundliche Grüsse<br/>Ihr ExamCraft-Team",
    ),
    "en": _Copy(
        subject="ExamCraft will delete old exam results automatically",
        greeting="Hello,",
        body=(
            "ExamCraft will no longer keep student results indefinitely. Once the "
            "retention period ends, they are deleted automatically and "
            "permanently. For {{ institution }}, these periods apply:",
            _bullets(
                "Answers and AI rationales: {{ answer_days }} days after the exam",
                "Grades, notes and grade history: {{ grade_days }} days after the exam",
            ),
            "Deletion is active from {{ active_from }}. Exams and questions are kept.",
            _if_results(
                "As things stand today, the first answers will be deleted on "
                "{{ first_answers }} and the first grades on {{ first_results }}."
            ),
        ),
        todo_title="What you need to do:",
        todo=(
            "Check whether the periods suit your institution. You can set them "
            "between 90 days and 5 years: Admin Panel → Retention.",
            "Export any grades you need to keep longer before the period ends. "
            "Your institution is responsible for archiving.",
        ),
        button="Open ExamCraft",
        closing="Kind regards,<br/>Your ExamCraft team",
    ),
    "fr": _Copy(
        subject="ExamCraft supprimera automatiquement les anciens résultats d'examen",
        greeting="Bonjour,",
        body=(
            "ExamCraft ne conservera plus les résultats des étudiants sans limite "
            "de durée. À l'expiration du délai, ils sont supprimés automatiquement "
            "et définitivement. Pour {{ institution }}, les délais sont les "
            "suivants :",
            _bullets(
                "Réponses et justifications de l'IA : {{ answer_days }} jours après "
                "l'examen",
                "Notes, remarques et historique des notes : {{ grade_days }} jours "
                "après l'examen",
            ),
            "La suppression est active à partir du {{ active_from }}. Les examens "
            "et les questions sont conservés.",
            _if_results(
                "En l'état actuel, les premières réponses seront supprimées le "
                "{{ first_answers }} et les premières notes le {{ first_results }}."
            ),
        ),
        todo_title="Ce que vous devez faire :",
        todo=(
            "Vérifiez que les délais conviennent à votre institution. Ils sont "
            "réglables entre 90 jours et 5 ans : Panneau d'administration → "
            "Conservation.",
            "Exportez avant l'expiration du délai les notes que vous devez "
            "conserver plus longtemps. L'archivage relève de la responsabilité de "
            "votre institution.",
        ),
        button="Ouvrir ExamCraft",
        closing="Meilleures salutations<br/>Votre équipe ExamCraft",
    ),
    "it": _Copy(
        subject="ExamCraft eliminerà automaticamente i vecchi risultati d'esame",
        greeting="Buongiorno,",
        body=(
            "ExamCraft non conserverà più i risultati degli studenti a tempo "
            "indeterminato. Alla scadenza del termine vengono eliminati "
            "automaticamente e in modo definitivo. Per {{ institution }} valgono i "
            "termini seguenti:",
            _bullets(
                "Risposte e motivazioni dell'IA: {{ answer_days }} giorni dopo l'esame",
                "Voti, note e cronologia dei voti: {{ grade_days }} giorni dopo "
                "l'esame",
            ),
            "L'eliminazione è attiva dal {{ active_from }}. Gli esami e le domande "
            "vengono conservati.",
            _if_results(
                "Allo stato attuale, le prime risposte saranno eliminate il "
                "{{ first_answers }} e i primi voti il {{ first_results }}."
            ),
        ),
        todo_title="Che cosa deve fare:",
        todo=(
            "Verifichi se i termini sono adatti alla Sua istituzione. Si possono "
            "impostare tra 90 giorni e 5 anni: Pannello di amministrazione → "
            "Conservazione.",
            "Esporti prima della scadenza i voti che deve conservare più a lungo. "
            "L'archiviazione è responsabilità della Sua istituzione.",
        ),
        button="Apri ExamCraft",
        closing="Cordiali saluti<br/>Il team di ExamCraft",
    ),
}

_EXPIRY = {
    "de": _Copy(
        subject="ExamCraft: Prüfungsresultate werden demnächst gelöscht",
        greeting="Guten Tag",
        body=(
            "In den nächsten 60 Tagen laufen bei {{ institution }} "
            "Aufbewahrungsfristen ab. So viele Resultate sind betroffen:",
            _bullets(
                "Nur Antworten und KI-Begründungen werden gelöscht: {{ answers }}",
                "Das ganze Resultat samt Noten, Notizen und Notenhistorie wird "
                "gelöscht: {{ results }}",
            ),
            "Die Löschung beginnt frühestens am {{ first_deletion }} und ist "
            "endgültig. Prüfungen und Fragen bleiben bestehen.",
        ),
        todo_title="Das ist zu tun:",
        todo=(
            "Sehen Sie nach, welche Prüfungen betroffen sind: Admin-Panel → "
            "Aufbewahrung.",
            "Exportieren Sie Noten, die Sie länger aufbewahren müssen, oder "
            "verlängern Sie dort die Frist.",
        ),
        button="ExamCraft öffnen",
        closing="Freundliche Grüsse<br/>Ihr ExamCraft-Team",
    ),
    "en": _Copy(
        subject="ExamCraft: exam results will be deleted soon",
        greeting="Hello,",
        body=(
            "Retention periods at {{ institution }} will end within the next 60 "
            "days. This is the number of results affected:",
            _bullets(
                "Only answers and AI rationales will be deleted: {{ answers }}",
                "The entire result will be deleted, including grades, notes and "
                "grade history: {{ results }}",
            ),
            "Deletion starts on {{ first_deletion }} at the earliest and is "
            "permanent. Exams and questions are kept.",
        ),
        todo_title="What you need to do:",
        todo=(
            "See which exams are affected: Admin Panel → Retention.",
            "Export any grades you need to keep longer, or extend the period there.",
        ),
        button="Open ExamCraft",
        closing="Kind regards,<br/>Your ExamCraft team",
    ),
    "fr": _Copy(
        subject="ExamCraft : des résultats d'examen seront bientôt supprimés",
        greeting="Bonjour,",
        body=(
            "Des délais de conservation expirent chez {{ institution }} au cours "
            "des 60 prochains jours. Nombre de résultats concernés :",
            _bullets(
                "Seules les réponses et les justifications de l'IA seront "
                "supprimées : {{ answers }}",
                "Le résultat entier sera supprimé, avec les notes, les remarques et "
                "l'historique des notes : {{ results }}",
            ),
            "La suppression commence au plus tôt le {{ first_deletion }} et est "
            "définitive. Les examens et les questions sont conservés.",
        ),
        todo_title="Ce que vous devez faire :",
        todo=(
            "Consultez la liste des examens concernés : Panneau d'administration → "
            "Conservation.",
            "Exportez les notes que vous devez conserver plus longtemps, ou "
            "prolongez-y le délai.",
        ),
        button="Ouvrir ExamCraft",
        closing="Meilleures salutations<br/>Votre équipe ExamCraft",
    ),
    "it": _Copy(
        subject="ExamCraft: alcuni risultati d'esame saranno presto eliminati",
        greeting="Buongiorno,",
        body=(
            "Nei prossimi 60 giorni scadono dei termini di conservazione presso "
            "{{ institution }}. Numero di risultati interessati:",
            _bullets(
                "Vengono eliminate solo le risposte e le motivazioni dell'IA: "
                "{{ answers }}",
                "Viene eliminato l'intero risultato, con voti, note e cronologia dei "
                "voti: {{ results }}",
            ),
            "L'eliminazione inizia non prima del {{ first_deletion }} ed è "
            "definitiva. Gli esami e le domande vengono conservati.",
        ),
        todo_title="Che cosa deve fare:",
        todo=(
            "Veda quali esami sono interessati: Pannello di amministrazione → "
            "Conservazione.",
            "Esporti i voti che deve conservare più a lungo oppure prolunghi lì il "
            "termine.",
        ),
        button="Apri ExamCraft",
        closing="Cordiali saluti<br/>Il team di ExamCraft",
    ),
}

# The owner of a personal institution cannot open the admin panel.
_ANNOUNCEMENT_PERSONAL = {
    "de": (
        "Exportieren Sie Noten, die Sie länger aufbewahren müssen, vor Ablauf der "
        "Frist: Auswertungen → Prüfung wählen → Notenexport.",
        "Für die Archivierung sind Sie selbst verantwortlich.",
    ),
    "en": (
        "Export any grades you need to keep longer before the period ends: "
        "Evaluations → choose an exam → grade export.",
        "You are responsible for archiving them yourself.",
    ),
    "fr": (
        "Exportez avant l'expiration du délai les notes que vous devez conserver "
        "plus longtemps : Évaluations → choisir l'examen → export des notes.",
        "L'archivage relève de votre responsabilité.",
    ),
    "it": (
        "Esporti prima della scadenza i voti che deve conservare più a lungo: "
        "Valutazioni → scegliere l'esame → esportazione dei voti.",
        "L'archiviazione è Sua responsabilità.",
    ),
}
_EXPIRY_PERSONAL = {
    "de": (
        "Sehen Sie unter «Auswertungen» nach. Betroffen sind in der Regel Ihre "
        "ältesten Prüfungen.",
        "Exportieren Sie Noten, die Sie länger aufbewahren müssen, vor dem "
        "{{ first_deletion }}.",
    ),
    "en": (
        "Look under “Evaluations”. Usually, your oldest exams are affected.",
        "Export any grades you need to keep longer before {{ first_deletion }}.",
    ),
    "fr": (
        "Consultez la page « Évaluations ». En général, ce sont vos examens les "
        "plus anciens qui sont concernés.",
        "Exportez avant le {{ first_deletion }} les notes que vous devez conserver "
        "plus longtemps.",
    ),
    "it": (
        "Consulti la pagina «Valutazioni». Di norma sono interessati i Suoi esami "
        "più vecchi.",
        "Esporti prima del {{ first_deletion }} i voti che deve conservare più a "
        "lungo.",
    ),
}


def _personal(copies: dict[str, _Copy], todo: dict[str, tuple[str, str]]):
    return {lang: replace(copy, todo=todo[lang]) for lang, copy in copies.items()}


_VARIABLES = {
    "announcement": (
        "institution",
        "answer_days",
        "grade_days",
        "active_from",
        "first_answers",
        "first_results",
        "app_url",
    ),
    "expiry": ("institution", "answers", "results", "first_deletion", "app_url"),
}


def _mjml(copy: _Copy) -> str:
    def text(content: str) -> str:
        return f'<mj-text font-size="16px" line-height="1.5">{content}</mj-text>'

    todo = "".join(f"<li>{item}</li>" for item in copy.todo)
    blocks = "\n        ".join(
        [
            text(copy.greeting),
            *(text(block) for block in copy.body),
            text(f"<strong>{copy.todo_title}</strong><ol>{todo}</ol>"),
        ]
    )
    # A system font: MJML's default font would be loaded from Google on opening.
    return f"""<mjml>
  <mj-head>
    <mj-attributes>
      <mj-all font-family="Arial, sans-serif" />
    </mj-attributes>
  </mj-head>
  <mj-body background-color="#f9f9f9">
    <mj-section background-color="#667eea" padding="30px">
      <mj-column>
        <mj-text align="center" color="#ffffff" font-size="24px" font-weight="bold">
          ExamCraft
        </mj-text>
      </mj-column>
    </mj-section>
    <mj-section background-color="#f9f9f9" padding="30px">
      <mj-column>
        {blocks}
        <mj-button background-color="#667eea" href="{{{{ app_url }}}}" font-weight="bold">
          {copy.button}
        </mj-button>
        {text(copy.closing)}
        <mj-divider border-color="#dddddd" />
        <mj-text align="center" font-size="12px" color="#999999">
          © Talent Factory GmbH
        </mj-text>
      </mj-column>
    </mj-section>
  </mj-body>
</mjml>"""


RETENTION_TEMPLATES: list[dict[str, Any]] = [
    {
        "name": f"result-retention-{kind}{audience}-{language}",
        "subject": copy.subject,
        "variables_schema": dict.fromkeys(_VARIABLES[kind], "string"),
        "mjml_content": _mjml(copy),
    }
    for kind, audience, copies in (
        ("announcement", "", _ANNOUNCEMENT),
        ("expiry", "", _EXPIRY),
        (
            "announcement",
            "-personal",
            _personal(_ANNOUNCEMENT, _ANNOUNCEMENT_PERSONAL),
        ),
        ("expiry", "-personal", _personal(_EXPIRY, _EXPIRY_PERSONAL)),
    )
    for language, copy in copies.items()
]
