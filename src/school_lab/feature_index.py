from collections.abc import Iterator
from dataclasses import dataclass
from typing import Protocol

from .comparison import PreparedSubmission
from .features import Trigram
from .hashing import stable_hash


class SimilarityIndex(Protocol):
    generation: int

    def get(self, submission_id: str) -> PreparedSubmission | None: ...
    def put(self, item: PreparedSubmission) -> None: ...
    def documents(self, assignment_id: str) -> Iterator[PreparedSubmission]: ...
    def candidate_ids(self, item: PreparedSubmission) -> frozenset[str]: ...
    def fingerprint(self) -> str: ...


@dataclass(frozen=True, slots=True)
class IndexStats:
    documents: int
    unique_features: int
    postings: int
    generation: int
    fingerprint: str


class InMemoryFeatureIndex:
    def __init__(self) -> None:
        self._items: dict[str, PreparedSubmission] = {}
        self._assignments: dict[str, set[str]] = {}
        self._postings: dict[tuple[str, Trigram], set[str]] = {}
        self.generation = 0

    def get(self, submission_id: str) -> PreparedSubmission | None:
        return self._items.get(submission_id)

    def put(self, item: PreparedSubmission) -> None:
        submission = item.submission
        old = self.get(submission.submission_id)
        if (
            old is not None
            and old.content_hash == item.content_hash
            and old.config_hash == item.config_hash
        ):
            return
        if old is not None:
            self.remove(submission.submission_id)
        self._items[submission.submission_id] = item
        self._assignments.setdefault(submission.assignment_id, set()).add(
            submission.submission_id
        )
        for value in item.values:
            self._postings.setdefault((submission.assignment_id, value), set()).add(
                submission.submission_id
            )
        self.generation += 1

    def remove(self, submission_id: str) -> None:
        old = self._items.pop(submission_id, None)
        if old is None:
            return
        assignment_id = old.submission.assignment_id
        self._assignments[assignment_id].discard(submission_id)
        for value in old.values:
            key = (assignment_id, value)
            self._postings[key].discard(submission_id)
            if not self._postings[key]:
                del self._postings[key]
        self.generation += 1

    def documents(self, assignment_id: str) -> Iterator[PreparedSubmission]:
        for submission_id in sorted(self._assignments.get(assignment_id, ())):
            yield self._items[submission_id]

    def candidate_ids(self, item: PreparedSubmission) -> frozenset[str]:
        result: set[str] = set()
        for value in item.values:
            result.update(
                self._postings.get((item.submission.assignment_id, value), ())
            )
        return frozenset(result)

    def fingerprint(self) -> str:
        return stable_hash(
            [
                (key, item.content_hash, item.config_hash)
                for key, item in sorted(self._items.items())
            ]
        )

    def stats(self) -> IndexStats:
        return IndexStats(
            len(self._items),
            len(self._postings),
            sum(len(ids) for ids in self._postings.values()),
            self.generation,
            self.fingerprint(),
        )
