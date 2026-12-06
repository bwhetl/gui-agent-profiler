"""根据同一显示器的连续采样估计可见变化；只选择证据帧。"""
from PIL import Image, ImageChops
from system_contract import matches_window_selector

THRESHOLD = [0] * 10 + [255] * 246


def signature(picture):
    # 保留局部菜单、文字等小范围变化，抑制细微色差。
    size = (min(480, picture.width), max(1, round(picture.height * min(480, picture.width) / picture.width)))
    return picture.convert('RGB').resize(size, Image.Resampling.BOX)


def changed_box(first, second):
    if first.size != second.size:
        return (0, 0, second.width, second.height)
    bands = ImageChops.difference(first, second).split()
    mask = ImageChops.lighter(ImageChops.lighter(bands[0], bands[1]), bands[2]).point(THRESHOLD)
    return mask.getbbox() if sum(mask.histogram()[1:]) >= 4 else None


class VisualFeedback:
    def __init__(self, baseline, window, expected=None):
        self.baseline = self.previous = baseline
        self.initial_window = self.previous_window = window
        self.first_change = None
        self.quiet_since = None
        self.samples = 0
        self.history = []
        self.saw_pixels = False
        self.region = None
        self.expected = expected
        self.match_deadline = 5.0 if isinstance(expected,dict) else 2.5
        self.capture_limit = self.match_deadline+2.5 if expected else 1.2

    def matches(self, window):
        if not self.expected:
            return True
        if not window:
            return False
        if self.expected is True:
            return window.get('id') != (self.initial_window or {}).get('id')
        if isinstance(self.expected,dict):
            return matches_window_selector(window,self.expected)
        return self.expected.casefold() in (window.get('title') or '').casefold()

    def sample(self, picture, window, elapsed, coherent, focus_box=None):
        current = signature(picture)
        self.samples += 1
        box = changed_box(self.baseline, current)
        base_view, previous_view, current_view = self.baseline, self.previous, current
        if focus_box:
            scaled = tuple(round(n * current.size[i%2] / picture.size[i%2]) for i,n in enumerate(focus_box))
            if scaled[2]>scaled[0] and scaled[3]>scaled[1]:
                base_view, previous_view, current_view = (im.crop(scaled) for im in (self.baseline,self.previous,current))
        evidence = changed_box(base_view,current_view) if focus_box else box
        visual_change = bool(evidence)
        different = visual_change or window != self.initial_window
        pixel_step = bool(changed_box(previous_view, current_view))
        region_changed = focus_box != self.region
        moving = pixel_step or window != self.previous_window or region_changed
        self.region = focus_box
        if region_changed or window != self.previous_window:
            self.saw_pixels = False
        # 仍记录细线变化，但单独的插入光标闪动不足以提早结束观察。
        substantial = evidence and min(evidence[2]-evidence[0], evidence[3]-evidence[1]) >= 2
        self.saw_pixels |= bool(substantial and coherent)
        self.history.append([round(elapsed * 1000), int(window != self.initial_window),
                             int(visual_change), int(pixel_step), int(coherent)])
        if different and self.first_change is None and coherent:
            self.first_change = elapsed
        if self.quiet_since is None or moving or not coherent:
            self.quiet_since = elapsed
        self.previous, self.previous_window = current, window
        if not coherent:
            return None
        if self.matches(window) and self.saw_pixels and elapsed - self.quiet_since >= .11:
            state = 'settled'
        elif self.expected:
            # 已切换到目标但首帧还在绘制时，给画面独立的收敛预算。
            if elapsed < self.match_deadline + (2 if self.matches(window) else 0):
                return None
            state = 'window_not_ready'
        elif elapsed >= (.85 if self.first_change is not None else .52):
            state = 'deadline' if self.first_change is not None else 'no_change_observed'
        else:
            return None
        bounds = None
        if box:
            bounds = [round(picture.size[i % 2] * n / current.size[i % 2]) for i, n in enumerate(box)]
        return {'state': state, 'sample_changed': bool(evidence),
                'sample_stable': elapsed - self.quiet_since >= .11,
                'samples': self.samples, 'first_change_ms':
                None if self.first_change is None else round(self.first_change * 1000),
                'sample_ms': round(elapsed * 1000), 'changed_box_px': bounds,
                'window_changed': window != self.initial_window,
                **({'expected_window':self.expected,'window_matched':self.matches(window),
                    'window_ready':state=='settled'} if self.expected else {}),
                'focus_box_px': list(focus_box) if focus_box else None,
                'series_ms_window_pixels_motion_coherent': self.history}



class RegionFeedback:
    """在原分辨率结果区先看相对输入前的变化，再等相邻采样收敛。"""
    def __init__(self, picture, window, box):
        self.box = tuple(box)
        self.size = picture.size
        self.initial_window = window
        self.baseline = self.previous = picture.crop(self.box)
        self.samples = 0
        self.first_change = None
        self.quiet_since = None
        self.deadline = 2.5
        self.capture_limit = self.deadline + .5

    def sample(self, picture, window, elapsed, coherent, focus_box=None):
        self.samples += 1
        if not coherent or window != self.initial_window or picture.size != self.size:
            state = 'watch_context_changed'
        else:
            current = picture.crop(self.box)
            changed = changed_box(self.baseline, current)
            moving = changed_box(self.previous, current)
            self.previous = current
            if self.quiet_since is None or moving:
                self.quiet_since = elapsed
            if changed and self.first_change is None:
                self.first_change = elapsed
            if changed and elapsed - self.quiet_since >= .30:
                state = 'settled'
            elif elapsed < self.deadline:
                return None
            elif self.first_change is None:
                state = 'no_change_observed'
            elif not changed and elapsed - self.quiet_since >= .30:
                state = 'returned_to_baseline'
            else:
                state = 'deadline'
        return {'state': state,
                'sample_changed': None if state == 'watch_context_changed' else bool(changed),
                'sample_stable': None if state == 'watch_context_changed' else elapsed - self.quiet_since >= .30,
                'scope': 'watch_region', 'focus_box_px': list(self.box),
                'samples': self.samples, 'sample_ms': round(elapsed * 1000),
                'first_change_ms': None if self.first_change is None else round(self.first_change * 1000)}
