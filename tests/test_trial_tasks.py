"""The ten trial tasks: real inputs, real expected outputs, no two of a kind."""

import unittest
from pathlib import Path

from arm.task import Task
from tests.helpers import REPO

TRIALS = REPO / "tasks" / "trials"


class TrialTaskTests(unittest.TestCase):
    def paths(self):
        return sorted(TRIALS.glob("*.task.json"))

    def test_ten_trial_tasks_are_present(self):
        self.assertEqual(len(self.paths()), 10, [p.name for p in self.paths()])

    def test_every_trial_task_loads_with_its_fixtures(self):
        for path in self.paths():
            with self.subTest(task=path.name):
                task = Task.load(path)
                self.assertGreaterEqual(len(task.success), 5, "acceptance.success is too thin")
                source = REPO / task.input_path
                expected = REPO / task.expected_path
                self.assertTrue(source.is_file(), f"missing input fixture {task.input_path}")
                self.assertTrue(expected.is_file(), f"missing expected fixture {task.expected_path}")
                self.assertGreater(source.stat().st_size, 0)
                self.assertGreater(expected.stat().st_size, 0)
                self.assertNotEqual(source.read_bytes(), expected.read_bytes(),
                                    "the expected output is the input, so the task proves nothing")

    def test_ids_and_capabilities_are_unique(self):
        tasks = [Task.load(path) for path in self.paths()]
        ids = [task.id for task in tasks]
        capabilities = [task.need["capability"] for task in tasks]
        self.assertEqual(len(set(ids)), len(ids), "two trial tasks share an id")
        self.assertEqual(len(set(capabilities)), len(capabilities),
                         "two trial tasks would be answered by the same library tool")

    def test_outputs_stay_inside_the_run_directory(self):
        for path in self.paths():
            with self.subTest(task=path.name):
                output = Path(Task.load(path).output_name)
                self.assertFalse(output.is_absolute(), "output must be relative to the run directory")
                self.assertNotIn("..", output.parts, "output must stay inside the run directory")

    def test_trial_tasks_are_kept_out_of_the_ci_run(self):
        # run-all globs *.task.json in the directory it is given, so tasks/trials
        # is only run when it is named explicitly.
        self.assertEqual(list(TRIALS.parent.glob("*.task.json")).__len__(), 2,
                         "a trial task leaked into tasks/ and would run in CI")


if __name__ == "__main__":
    unittest.main()
