"""WAA 的两次审核和时间、步数硬截止。"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Limit:
    seconds: float
    steps: int

    def reached(self, elapsed, steps):
        return elapsed >= self.seconds or steps >= self.steps


DEFAULT_LIMITS = (Limit(480, 40), Limit(840, 70), Limit(1320, 110))


class Budget:
    def __init__(self, limits=DEFAULT_LIMITS):
        self.limits = tuple(limits)
        if len(self.limits) != 3:
            raise ValueError("需要两道审核阈值和一道硬截止")
        previous = Limit(0, 0)
        for limit in self.limits:
            if not (previous.seconds < limit.seconds < float("inf") and previous.steps < limit.steps):
                raise ValueError("时间和步数阈值都必须严格递增且为有限正数")
            previous = limit
        self.reviews = 0
        self.last_review_step = 0

    def terminal(self, elapsed, steps):
        hard = self.limits[-1]
        if elapsed >= hard.seconds:
            return "time_limit"
        if steps >= hard.steps:
            return "step_limit"
        return None

    def next_review(self, elapsed, steps, loop_period):
        if self.terminal(elapsed, steps) or self.reviews == 2:
            return None
        scheduled = self.limits[self.reviews].reached(elapsed, steps)
        early = loop_period and steps - self.last_review_step >= loop_period * 3
        if not (scheduled or early):
            return None
        self.reviews += 1
        self.last_review_step = steps
        return self.reviews, "threshold" if scheduled else "loop"
