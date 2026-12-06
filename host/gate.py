"""本机输入门禁：只放行执行器输入，真实长按 Esc 触发人工接管。"""
import sys
from pathlib import Path
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'runtime/app'))
from input_gate import InputGate, AGENT_INPUT_TAG


class HostInputGate(InputGate):
    def __init__(self, on_takeover, hold_s=1.2, clock=time.monotonic):
        super().__init__()
        self.on_takeover = on_takeover
        self.hold_s = hold_s
        self.clock = clock
        self.esc_since = None
        self.triggered = False

    def keyboard(self, message, vk, flags, tag):
        if tag == AGENT_INPUT_TAG:
            return False
        with self.lock:
            if self.owner != 'human' and vk == 0x1B:
                if not (flags & 0x10):
                    if message in (0x101, 0x105):
                        self.esc_since = None
                    elif self.esc_since is None:
                        self.esc_since = self.clock()
                self._blocked('keyboard', message=message, vk=vk, flags=flags)
                return True
        return super().keyboard(message, vk, flags, tag)

    def poll(self):
        notify = False
        with self.lock:
            if (self.owner != 'human' and not self.triggered and self.esc_since is not None
                    and self.clock() - self.esc_since >= self.hold_s):
                self.triggered = True
                notify = True
        # 不在低级钩子回调中做清理、UI 或等待。
        if notify:
            self.on_takeover('长按 Esc，用户接管本机')

