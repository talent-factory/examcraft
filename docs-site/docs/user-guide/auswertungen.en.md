# Results & Grading

!!! note "Prerequisite"
    To evaluate exam results, you need a completed exam in the [Exam Composer](exam-composer.md). Results are exported as a CSV file from your learning platform (e.g. Moodle) and imported here.

The grading pipeline takes you from submission to grade list in five steps: **Import → Automatic Scoring → Review of Open Questions → Statistics → Grade Export**. Route: `/auswertungen`.

![Results — Overview](../screenshots/auswertungen/auswertungen-overview.png)

## Starting the Grading Pipeline

Navigate to **Results** in the main navigation. The table lists all your exams. Click **Import Results** next to the desired exam.

## Importing Exam Results

The import dialog guides you through the CSV import in two steps.

### Step 1: Upload CSV File

![Import Dialog — Select Source](../screenshots/auswertungen/auswertungen-import-dialog.png)

Select **CSV File** as the source and upload the export file from your learning platform. Moodle exports (DE and EN locale) are recognised automatically. For direct API import from Moodle, see the [Moodle Integration](moodle-integration.md) section.

### Step 2: Review Column Mapping

![Import — Mapping Preview](../screenshots/auswertungen/auswertungen-import-preview.png)

The system automatically maps the CSV columns to the questions in your exam. Review the mapping:

| Column | Meaning |
|--------|---------|
| Students | Name or email of the exam participant |
| Question Columns | Answer per question — assigned by Moodle question ID or column position |
| Total Points | Calculated from individual scores, not taken from the CSV column |

Warnings appear if a question cannot be mapped. You can still complete the import — unmapped questions are skipped.

!!! note "Idempotent Import"
    A second import of the same CSV file does not create duplicates. Already imported submissions are updated; missing ones are created anew.

Click **Import** to complete the process.

## Submissions Overview

![Submissions — List](../screenshots/auswertungen/auswertungen-submissions-tab.png)

After the import, all submissions appear in the **Submissions** tab. The list shows:

| Column | Description |
|--------|-------------|
| Students | Name and email |
| Points | Points achieved / maximum possible points |
| Percent | Percentage score |
| Status | Grading status (see below) |

### Status Badges

| Badge | Meaning |
|-------|---------|
| `pending_review` | Open questions are still awaiting review |
| `partially_reviewed` | Some open questions have been reviewed, others have not |
| `fully_reviewed` | All open questions graded — grade export is possible |

## Submission Detail

![Submission Detail — Drawer](../screenshots/auswertungen/auswertungen-submission-drawer.png)

Click on a row to open the detail drawer. It shows all answers with question text, answer type (MC, True/False, Open), submitted answer, grading status, and points achieved. For open questions: AI suggestion with confidence badge.

## Retention and Deletion

ExamCraft does not keep results indefinitely:

| Data | Default period | What happens |
|---|---|---|
| Answers, raw import data, AI rationales | 12 months (365 days) | The contents are deleted; points and notes are kept. |
| Grades, notes and grade history | 24 months (730 days) | The entire result is deleted. |

The period starts at the exam date or the last submission, whichever is later. If neither is known, the import date counts. Nothing is deleted within 90 days of the import. Exams, questions, students and classes are kept.

!!! warning "Export before the period ends"
    Deletion is permanent, and the exam's statistics are empty afterwards. If the law requires your institution to keep grades for longer, archive them yourself: with the [grade export](notenexport.md) or by sending them back to [Moodle](moodle-integration.md).

Once the answers are deleted, re-grading is no longer possible. You can still adjust points manually.

**Changing the period:** Administrators set the periods under **Admin Panel → Retention**, between 90 days and 5 years. People who have the `manage_settings` permission through another role can do the same. The page shows how many results are past their period and which exams are affected within the next 60 days. After a period is shortened, deletion is paused for your institution for 30 days. During that time you can undo the change.

**Advance notice by email:** If results expire within the next 60 days, ExamCraft informs everyone who may set the periods by email, at most once a month. If you use ExamCraft on your own, without a shared institution, you receive the email yourself. The email gives the numbers and the earliest deletion date, but no exams and no students.

## Next Steps

- [:octicons-arrow-right-24: Review Open Questions](review-grading.md)
- [:octicons-arrow-right-24: View Statistics](statistik.md)
- [:octicons-arrow-right-24: Export Grades](notenexport.md)
- [:octicons-arrow-right-24: Moodle Integration](moodle-integration.md)
- [:octicons-arrow-right-24: Subscription Quotas](subscription.md)
