from collections.abc import Iterable
from dataclasses import asdict, dataclass


@dataclass(frozen=True, slots=True)
class Metrics:
    tp: int
    fp: int
    fn: int
    tn: int
    abstentions: int
    positive_abstentions: int
    precision: float | None
    recall: float | None
    f1: float | None
    operational_recall: float | None
    abstention_rate: float


def ratio(top: int, bottom: int) -> float | None:
    return top / bottom if bottom else None


def metrics(rows: Iterable[tuple[bool, float | None]], threshold: float) -> Metrics:
    tp = fp = fn = tn = abstentions = positive_abstentions = 0
    for label, score in rows:
        if score is None:
            abstentions += 1
            positive_abstentions += label
        elif score >= threshold:
            tp += label
            fp += not label
        else:
            fn += label
            tn += not label
    total = tp + fp + fn + tn + abstentions
    return Metrics(
        tp,
        fp,
        fn,
        tn,
        abstentions,
        positive_abstentions,
        ratio(tp, tp + fp),
        ratio(tp, tp + fn),
        ratio(2 * tp, 2 * tp + fp + fn),
        ratio(tp, tp + fn + positive_abstentions),
        abstentions / total if total else 0.0,
    )


def choose_threshold(rows: list[tuple[bool, float | None]]) -> float:
    # Только tuning. При равном F1 берём больший порог.
    candidates = {0.05, 1.0}
    candidates.update(score for _, score in rows if score is not None and score > 0)
    return max(candidates, key=lambda value: (metrics(rows, value).f1 or 0.0, value))


def metrics_dict(
    rows: list[tuple[bool, float | None]], threshold: float
) -> dict[str, object]:
    return asdict(metrics(rows, threshold))
