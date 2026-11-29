import unittest
from datetime import datetime
from types import SimpleNamespace

from phase3_tools import (
    Stack,
    linear_search,
    insertion_sort,
    build_attendance_summary,
    build_recent_activity_stack,
)


def make_row(username, subject, section, status, check_in=None):
    student = SimpleNamespace(username=username)
    schedule = SimpleNamespace(subject=subject, section=section)
    record = SimpleNamespace(check_in_time=check_in) if check_in else None
    return {
        "student": student,
        "schedule": schedule,
        "record": record,
        "status": status,
    }


class Phase3ToolsTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            make_row("Mika", "Python", "BSIT 1-1", "Present", datetime(2026, 11, 3, 8, 0)),
            make_row("Ana", "Networking", "BSIT 1-1", "Late", datetime(2026, 11, 3, 8, 5)),
            make_row("Ben", "Python", "BSIT 1-2", "Absent"),
        ]

    def test_linear_search_finds_matching_rows(self):
        result = linear_search(self.rows, "python")
        self.assertEqual(len(result), 2)

    def test_linear_search_empty_keyword_returns_all(self):
        self.assertEqual(len(linear_search(self.rows, "")), 3)

    def test_insertion_sort_orders_student_names(self):
        result = insertion_sort(self.rows, lambda row: row["student"].username.lower())
        self.assertEqual([row["student"].username for row in result], ["Ana", "Ben", "Mika"])

    def test_summary_counts_statuses(self):
        result = build_attendance_summary(self.rows)
        self.assertEqual(result["Present"], 1)
        self.assertEqual(result["Late"], 1)
        self.assertEqual(result["Absent"], 1)

    def test_stack_is_last_in_first_out(self):
        stack = Stack()
        stack.push("first")
        stack.push("second")
        self.assertEqual(stack.peek(), "second")
        self.assertEqual(stack.pop(), "second")
        self.assertEqual(stack.pop(), "first")
        self.assertTrue(stack.is_empty())

    def test_recent_activity_stack_places_latest_checkin_on_top(self):
        stack = build_recent_activity_stack(self.rows)
        self.assertEqual(stack.peek()["student"].username, "Ana")


if __name__ == "__main__":
    unittest.main()
