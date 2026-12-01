"""Chronological splits. Never shuffled; test data always strictly after training data."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd


@dataclass(frozen=True)
class Window:
    name: str
    start: pd.Timestamp
    end: pd.Timestamp

    def __post_init__(self) -> None:
        if self.start > self.end:
            raise ValueError("window start after end")


def chronological_split(sessions: list[pd.Timestamp], train: float = 0.5, validation: float = 0.25) -> dict[str, Window]:
    """Contiguous train / validation / out-of-sample windows by session count (oos = remainder)."""
    if not 0 < train < 1 or not 0 < validation < 1 or train + validation >= 1:
        raise ValueError("need train, validation > 0 and train + validation < 1")
    n = len(sessions)
    i1, i2 = int(n * train), int(n * (train + validation))
    if i1 < 2 or i2 - i1 < 2 or n - i2 < 2:
        raise ValueError("too few sessions to split")
    return {
        "train": Window("train", sessions[0], sessions[i1 - 1]),
        "validation": Window("validation", sessions[i1], sessions[i2 - 1]),
        "oos": Window("oos", sessions[i2], sessions[-1]),
    }


@dataclass(frozen=True)
class Fold:
    index: int
    train: Window
    test: Window


def rolling_folds(sessions: list[pd.Timestamp], train_sessions: int, test_sessions: int,
                  step_sessions: int | None = None, *, anchored: bool = False, embargo: int = 0) -> list[Fold]:
    """Walk-forward folds. Test windows never overlap each other (step defaults to test length) and always
    start after the training window plus an optional embargo of sessions."""
    step = step_sessions or test_sessions
    if min(train_sessions, test_sessions, step) < 1 or embargo < 0:
        raise ValueError("invalid fold sizes")
    folds, start, k = [], 0, 0
    while True:
        tr_end = start + train_sessions
        te_start, te_end = tr_end + embargo, tr_end + embargo + test_sessions
        if te_end > len(sessions):
            break
        tr_start = 0 if anchored else start
        folds.append(Fold(k, Window("train", sessions[tr_start], sessions[tr_end - 1]),
                          Window("test", sessions[te_start], sessions[te_end - 1])))
        start += step
        k += 1
    if not folds:
        raise ValueError("not enough sessions for one fold")
    return folds
