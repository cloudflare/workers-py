import json
import os
import unittest

from django.test.runner import DiscoverRunner


class ScoringResult(unittest.TextTestResult):
    """Records per-test outcomes; a test passes only if nothing was reported against its id."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.ok_ids = set()
        self.bad = {}
        self.skipped_ids = set()

    def _mark_bad(self, test, kind, err):
        detail = f"{err[0].__name__}: {err[1]}".splitlines()[0][:300] if err else kind
        self.bad.setdefault(test.id(), [kind, detail])

    def addSuccess(self, test):
        super().addSuccess(test)
        self.ok_ids.add(test.id())

    def addError(self, test, err):
        super().addError(test, err)
        self._mark_bad(test, "error", err)

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self._mark_bad(test, "failure", err)

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err is not None:
            self._mark_bad(
                test,
                "failure" if issubclass(err[0], test.failureException) else "error",
                err,
            )

    def addUnexpectedSuccess(self, test):
        super().addUnexpectedSuccess(test)
        self._mark_bad(test, "unexpected_success", None)

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self.skipped_ids.add(test.id())

    def stopTestRun(self):
        super().stopTestRun()
        path = os.environ.get("D1_RESULT_FILE")
        if not path:
            return
        passed = self.ok_ids - self.bad.keys()
        with open(path, "w") as fh:
            json.dump(
                {
                    "passed": len(passed),
                    "skipped": len(self.skipped_ids),
                    "expected_failures": len(self.expectedFailures),
                    "bad": self.bad,
                },
                fh,
            )


class ScoringRunner(DiscoverRunner):
    def get_resultclass(self):
        return ScoringResult
