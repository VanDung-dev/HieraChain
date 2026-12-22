from __future__ import annotations

FIXED_NOW = 1_700_000_000.0


class ManualClock:
    def __init__(self, now: float = FIXED_NOW) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += seconds
        return self.now


class TickingClock(ManualClock):
    def __init__(self, now: float = FIXED_NOW, step: float = 0.001) -> None:
        super().__init__(now)
        self.step = step

    def __call__(self) -> float:
        self.now += self.step
        return self.now
