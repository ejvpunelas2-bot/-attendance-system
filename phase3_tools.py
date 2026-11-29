"""Data structures and algorithms used by the Phase 3 attendance prototype."""


class Stack:
    """A simple Last-In, First-Out (LIFO) stack."""

    def __init__(self):
        self.items = []

    def push(self, item):
        self.items.append(item)

    def pop(self):
        if self.is_empty():
            return None
        return self.items.pop()

    def peek(self):
        if self.is_empty():
            return None
        return self.items[-1]

    def is_empty(self):
        return len(self.items) == 0

    def size(self):
        return len(self.items)


def linear_search(records, keyword):
    """Return records containing keyword. Time complexity: O(n)."""
    keyword = keyword.lower().strip()

    if not keyword:
        return records[:]

    found = []

    for row in records:
        searchable_text = " ".join([
            row["student"].username,
            row["schedule"].subject,
            row["schedule"].section,
            row["status"]
        ]).lower()

        if keyword in searchable_text:
            found.append(row)

    return found


def insertion_sort(records, sort_key):
    """Sort records using insertion sort. Average/worst time: O(n^2)."""
    sorted_records = records[:]

    for index in range(1, len(sorted_records)):
        current = sorted_records[index]
        current_value = sort_key(current)
        position = index - 1

        while position >= 0 and sort_key(sorted_records[position]) > current_value:
            sorted_records[position + 1] = sorted_records[position]
            position -= 1

        sorted_records[position + 1] = current

    return sorted_records


def build_attendance_summary(records):
    """Count attendance statuses using a dictionary."""
    summary = {
        "Present": 0,
        "Late": 0,
        "Absent": 0,
        "Early Checkout": 0
    }

    for row in records:
        status = row["status"]
        if status not in summary:
            summary[status] = 0
        summary[status] += 1

    return summary


def build_recent_activity_stack(records):
    """Push checked-in attendance records onto a LIFO activity stack."""
    activity_stack = Stack()

    checked_in_records = [
        row for row in records
        if row["record"] and row["record"].check_in_time
    ]

    checked_in_records.sort(
        key=lambda row: row["record"].check_in_time
    )

    for row in checked_in_records:
        activity_stack.push(row)

    return activity_stack