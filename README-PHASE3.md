# Phase 3 additions - Campus Classroom

This update adds a teacher-only Phase 3 tools page at `/teacher/phase3-tools`.
It uses actual attendance records from the existing database. It does not reset
or delete existing accounts, schedules, or attendance rows.

## Data structures

1. **List** - collects attendance rows for the selected date.
2. **Dictionary** - counts records by attendance status.
3. **Stack** - stores checked-in records in chronological order; the newest
   check-in is at the top (LIFO).

## Algorithms

1. **Linear search** - checks attendance rows for a matching student, subject,
   section, or status. Time complexity: O(n).
2. **Insertion sort** - sorts the filtered rows by student, subject, or status.
   Best case: O(n); average and worst case: O(n^2).

## Install and run

Install the dependencies from the project folder:

```bash
python -m pip install -r requirements.txt
python app.py
```

The QR code dependency `qrcode[pil]` is now included in `requirements.txt`.

## Run the algorithm tests

```bash
python -m unittest discover -s tests -v
```

These tests check the search, sort, summary dictionary, and stack helper logic.
They do not replace testing the full Flask website in a browser.

## Suggested manual test

1. Sign in using a teacher account.
2. Open **Phase 3 Tools** in the top navigation.
3. Select a date with attendance data.
4. Search for a student name, subject, section, or status.
5. Change the sort option and confirm the order changes.
6. Review the status totals and recent check-in stack.

The campus radius setting was intentionally left unchanged for the user's
current off-campus testing setup.
