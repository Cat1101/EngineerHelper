from collections import defaultdict
from math import hypot

from .thread_labels import thread_callout


def delta(first, second):
    return second[0] - first[0], second[1] - first[1]


def dot(first, second):
    return first[0] * second[0] + first[1] * second[1]


def cross(first, second):
    return first[0] * second[1] - first[1] * second[0]


class VectorLines:
    def __init__(self, segments, raster_size):
        self.scale = max(raster_size) / 2400
        self.links = defaultdict(set)
        self.axes = ([], [])
        self.diagonal = []
        for first, last in sorted({tuple(sorted(pair)) for pair in segments}):
            x, y = delta(first, last)
            self.links[first].add(last)
            self.links[last].add(first)
            if abs(y) <= 0.2 * self.scale and abs(x) > self.scale:
                self.axes[0].append((first, last))
            elif abs(x) <= 0.2 * self.scale and abs(y) > self.scale:
                self.axes[1].append((first, last))
            elif min(abs(x), abs(y)) > 2 * self.scale:
                self.diagonal.append((first, last))

    @classmethod
    def from_page(cls, page, raster_size):
        width, height = raster_size
        x_scale, y_scale = width / page.width, height / page.height
        segments = []
        for line in page.lines:
            if len(line.get("pts", ())) != 2:
                continue
            segments.append(
                tuple(
                    (
                        round(x * x_scale, 2),
                        round((y - page.bbox[1]) * y_scale, 2),
                    )
                    for x, y in line["pts"]
                )
            )
        return cls(segments, raster_size)

    def arrow(self, tip, direction):
        length = hypot(*direction)
        if not length:
            return False
        sides = set()
        for end in self.links[tip]:
            wing = delta(tip, end)
            forward = dot(wing, direction) / length
            side = cross(direction, wing) / length
            if (
                3 * self.scale <= forward <= 36 * self.scale
                and 0.55 * self.scale <= abs(side) <= 0.52 * forward
            ):
                sides.add(side > 0)
        return len(sides) == 2

    def dimension(self, box, angle):
        if angle % 90:
            return None
        axis = int(angle % 180 == 90)
        other = 1 - axis
        center = (box[axis] + box[axis + 2]) / 2
        height = box[other + 2] - box[other]
        candidates = []
        for first, last in self.axes[axis]:
            if (
                not min(first[axis], last[axis])
                <= center
                <= max(first[axis], last[axis])
            ):
                continue
            coordinate = (first[other] + last[other]) / 2
            distance = min(
                abs(coordinate - box[other]), abs(coordinate - box[other + 2])
            )
            if (
                distance > 1.15 * height
                or abs(first[axis] - last[axis]) < height
            ):
                continue
            direction = delta(first, last)
            reverse = delta(last, first)
            if (
                self.arrow(first, direction) and self.arrow(last, reverse)
            ) or (self.arrow(first, reverse) and self.arrow(last, direction)):
                candidates.append((distance, (first, last)))
        return self.closest(candidates)

    def trace(self, start, end):
        path = [start, end]
        for _ in range(5):
            previous, tip = path[-2:]
            if self.arrow(tip, delta(tip, previous)):
                return path
            direction = delta(previous, tip)
            possible = []
            for point in self.links[tip]:
                continuation = delta(tip, point)
                length = hypot(*continuation)
                similarity = dot(direction, continuation)
                if (
                    length >= 5 * self.scale
                    and similarity >= 0.985 * hypot(*direction) * length
                ):
                    possible.append(point)
            if len(possible) != 1:
                return None
            path.append(possible[0])
        return None

    def leader(self, box):
        left, top, right, bottom = box
        height = bottom - top
        candidates = []
        for edge in self.diagonal:
            for start, end in (edge, edge[::-1]):
                distance = min(
                    hypot(start[0] - x, start[1] - bottom)
                    for x in (left, right)
                )
                if distance > 1.35 * height or end[1] >= top:
                    continue
                path = self.trace(start, end)
                if path:
                    candidates.append((distance, tuple(path)))
        return self.closest(candidates)

    def closest(self, candidates):
        if not candidates:
            return None
        ordered = sorted(set(candidates))
        if (
            len(ordered) > 1
            and ordered[1][0] - ordered[0][0] < 0.65 * self.scale
        ):
            return None
        return ordered[0][1]


def bind_region(lines, raw, kind, status, region):
    if kind == "angle" or status != "extracted":
        return None
    box = region["box"]
    is_thread = thread_callout(raw)
    if is_thread:
        path = lines.leader(box) if is_thread["count"] else None
        if not path:
            return None
        payload = {"kind": "thread_leader", "count": is_thread["count"]}
    else:
        angle = region["angle"]
        path = lines.dimension(box, angle)
        if not path:
            return None
        if raw.lstrip().startswith(("R", "Р")):
            return None
        payload = {
            "kind": "diameter"
            if raw.lstrip().startswith(("⌀", "Ø", "∅"))
            else "linear",
            "direction": "vertical" if angle % 180 else "horizontal",
        }
    rounded = [[round(x), round(y)] for x, y in path]
    x, y = zip(*rounded)
    bounds = [
        min(box[0], *x),
        min(box[1], *y),
        max(box[2], *x),
        max(box[3], *y),
    ]
    return {**payload, "path": rounded, "box": bounds}
