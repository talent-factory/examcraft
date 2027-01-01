# Classes and Students

!!! note "Tier Note"
    Classes, student progress statistics, and cross-exam evaluations are Enterprise features. Students are, however, created automatically by the results import or added by hand in all tiers and can be viewed at any time.

Use classes to group students and get a cross-exam overview of their performance over time. Routes: `/auswertungen/klassen`, `/auswertungen/klassen/:classId`, `/auswertungen/studierende`, `/auswertungen/studierende/:studentId`.

![Classes — Overview](../screenshots/klassen/klassen-liste.png)

## Create a Class

1. Navigate to **Evaluations → Classes**
2. Click **Create Class**
3. Enter a name (e.g. "Computer Science B 2026")
4. Optional: add a description and academic year
5. **Save** — the class is now empty

## Assign Students

Select the class in the list and click **Assign Students**. In the dialog you can add individual students by search, or import all participants from an existing exam.

!!! tip "Auto-Assignment on File Import"
    If the Moodle JSON export contains a `klasse` or `class` field for the students, they are automatically assigned to the matching class — without any manual step. Classes that do not yet exist are also created automatically.

## Class Detail and History

![Classes — Detail with History Charts](../screenshots/klassen/klassen-detail.png)

The class detail view shows the following for all exams taken so far:

| View | Content |
|------|---------|
| History Chart | Average score per exam in chronological order |
| Exam List | All exams with date, average, and pass rate |
| Members List | All students with their most recent result |

## Students Overview

![Students — Master Data List](../screenshots/klassen/studierende-liste.png)

Navigate to **Evaluations → Students** for an institution-wide overview of all participants, including name, email, class(es), and last exam date.

### Adding a Student by Hand

Use **Add student** to create a person without a results import. The same form is available in the "New portfolio assessment" dialog when the search finds nobody; the new person is then selected. There, the permission to manage portfolio assessments is sufficient.

- **External ID** (required): exactly the value the results import supplies, i.e. the e-mail address for a file import or the Moodle user ID for the direct Moodle connection. Upper and lower case matter. If the value matches, a later import uses the existing entry; otherwise it creates a second one.
- **Name** (optional): if missing, a later import fills it in, provided that import supplies a name.

Each identifier can exist only once per institution.

### Correcting or Deleting a Student

Use the **Edit** and **Delete** icons in the list to change or remove a student. This requires the `students:manage` permission.

- **Correcting the external ID or the name:** results, classes and portfolio assessments stay linked to the student. The results import and the return of grades to Moodle find the student by the external ID, so set it to exactly the value your import supplies (see “External ID” above). Former names stay stored with the student without being shown, so ExamCraft can keep removing them from answers and portfolio documents before these are sent to the AI.
- **Entered by mistake:** if the previous entry was wrong, for example another person's name, tick this when correcting it. It is then not stored as a former name. This applies to everything you change in that step. Do not tick it if the person used to have this name.
- **Remove former name:** enter the full name or the e-mail address. ExamCraft shows for which students it is stored as a former entry, and you remove it there one by one. Parts of a name are not found. The student's name, external ID and results stay unchanged.
- **Deleting:** this is only possible as long as the student has neither exam results nor portfolio assessments; otherwise the message states how many there are. Class memberships are deleted as well. Deleting cannot be undone.
- **Deleting with all data on request:** if a person asks for their data to be erased, choose **Delete with all data** after this message. The dialog shows what will be deleted. You confirm that no retention obligation prevents the deletion or that the grades are archived outside ExamCraft, and enter the external ID. If your last login was more than 10 minutes ago, you log in again first.

!!! warning "Before deleting on request"
    Export grades you have to retain, and answer a request for access first. Averages and statistics of past exams will change. Remove the person in Moodle as well: importing the same file again creates them anew, with their results. Exported files and grades transferred to Moodle remain, and backups of the database and the files contain the data until they expire. Import logs may contain them for up to 90 days, AI providers for as long as their own periods provide.

In a personal institution you find this function in the menu under **Erase students**, together with **Remove former name**.

While an import that uses the student is running, deleting the student or changing the external ID is only possible afterwards. If the import is adding a missing name, this also applies to changing the name.

## Student Detail

![Students — Progress Detail](../screenshots/klassen/studierende-detail.png)

The detail view for a student shows:

- **All Submissions** in chronological order with achieved score and grade
- **Progress Chart** across all exams
- **Bloom Taxonomy Mix** of the questions attempted (if tags are assigned)
- **Strengths/Weaknesses Heatmap** per topic area (if tags are assigned)

## Next Steps

- [:octicons-arrow-right-24: Moodle Integration](moodle-integration.md)
- [:octicons-arrow-right-24: Evaluations](auswertungen.md)
- [:octicons-arrow-right-24: Statistics](statistik.md)
- [:octicons-arrow-right-24: Subscription Quotas](subscription.md)
