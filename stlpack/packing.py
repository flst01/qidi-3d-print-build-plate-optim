"""STL in millimetres. Choose the build face first, then pack its XY bounds."""
from dataclasses import dataclass
from itertools import combinations
import math
import re

import numpy as np
from shapely import MultiPoint, Point

EPS = 1e-6
AXES = {"z": (0, 0, 1), "-z": (0, 0, -1), "x": (1, 0, 0),
        "-x": (-1, 0, 0), "y": (0, 1, 0), "-y": (0, -1, 0)}


def read_stl(path):
    data = path.read_bytes()
    count = int.from_bytes(data[80:84], "little")
    if len(data) == 84 + 50 * count:
        record = np.dtype([("normal", "<3f4"), ("points", "<f4", (3, 3)), ("attr", "<u2")])
        mesh = np.frombuffer(data, record, offset=84)["points"].astype(float)
    else:
        text = data.decode("ascii")
        rows = re.findall(r"(?im)^\s*vertex[ \t]+([^\r\n]+)", text)
        if not text.lstrip().lower().startswith("solid") or len(rows) != 3 * text.lower().count("endfacet"):
            raise ValueError(f"{path}: invalid STL")
        mesh = np.array([line.split() for line in rows], float).reshape(-1, 3, 3)
    if not mesh.size or not np.isfinite(mesh).all():
        raise ValueError(f"{path}: empty or non-finite STL")
    # Avoid loss of precision for parts exported in assembly coordinates.
    mesh -= mesh.min(axis=(0, 1))
    return mesh


def frame(up):
    """Right-handed axes, preserving XY when Z is already up."""
    z = up / np.linalg.norm(up)
    x = np.eye(3)[np.argmin(np.abs(z))]
    y = np.cross(z, x)
    y /= np.linalg.norm(y)
    return np.array([np.cross(y, z), y, z])


def faces(mesh, mode):
    if mode not in {"auto", "axes"} and mode not in AXES:
        raise ValueError(f"Unknown up axis {mode}, choose auto, axes or {list(AXES)}")
    if mode in AXES:
        return [(0, AXES[mode])]
    a, b, c = mesh.transpose(1, 0, 2)
    normals = np.cross(b - a, c - a)
    area = np.linalg.norm(normals, axis=1)
    if area.sum() < EPS:
        raise ValueError("No nondegenerate triangles")
    # Correct globally reversed winding. Auto also groups oblique facets for
    # STLs saved at arbitrary assembly angles; axes first considers only the
    # six axes and falls back to auto if none has a flat bed contact.
    volumes = (a * normals).sum(axis=1)
    if abs(volumes.sum()) < EPS:
        raise ValueError("STL has no enclosed volume")
    center = np.average(a + b + c, weights=volumes, axis=0) / 4
    diagonal = np.linalg.norm(np.ptp(mesh, axis=(0, 1)))
    if volumes.sum() < 0:
        normals *= -1
    directions = -normals / np.maximum(area[:, None], 1e-14)
    _, ids = np.unique(directions.round(4), axis=0, return_inverse=True)
    weights = np.bincount(ids.ravel(), weights=area)
    candidates = list(AXES.values())
    if mode == "auto":
        for i in weights.argsort()[::-1][:16]:
            if weights[i] < area.sum() * .002:
                break
            normal = normals[ids.ravel() == i].sum(axis=0)
            if np.linalg.norm(normal) > EPS:
                candidates.append(tuple(-normal / np.linalg.norm(normal)))

    ranked = []
    axis_contact = False
    for up in dict.fromkeys(candidates):
        z = mesh @ up
        z -= z.min()
        height = z.max()
        if height < EPS:
            continue
        bottom = z.max(axis=1) < .01
        down = -normals @ up
        contact = np.abs(down[bottom]).sum()
        if contact >= EPS:
            axis_contact = True
        if contact < EPS and mode != "axes":
            continue
        # A part whose centre of mass falls outside the first layer's
        # convex hull needs help to stay upright. Assume uniform density.
        # Axis mode deliberately retains candidates without an exact flat
        # contact facet; supports can make those orientations printable.
        xy = frame(up)[:2].T
        bottom_points = mesh[bottom].reshape(-1, 3) @ xy
        if len(bottom_points) >= 3:
            support = MultiPoint(bottom_points).convex_hull
            unstable = not support.covers(Point(center @ xy))
        else:
            unstable = True
        # Twice the projected area of steep downward faces above the bed.
        # Bridges count too. Use dimensionless penalties across STL scales.
        overhang = down[(~bottom) & (down > area * .7072)].sum()
        score = unstable + (overhang - .15 * contact) / area.sum() + .025 * height / diagonal
        ranked.append((round(score, 6), round(height, 4), up))
    if mode == "axes" and not axis_contact:
        # No axis-aligned flat face: use the full oblique heuristic rather
        # than forcing an unsupported axis orientation with supports alone.
        return faces(mesh, "auto")
    return [(s, up) for s, h, up in sorted(ranked, key=lambda x: x[:2])]


def yaw_matrix(degrees):
    c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])


@dataclass
class Part:
    name: str
    mesh: np.ndarray
    up: tuple
    height: float
    options: list  # (width, depth, yaw)


def orient(name, mesh, mode, size):
    width, depth, limit = size
    for _, up in faces(mesh, mode):
        points = mesh @ frame(up).T
        points -= points.min(axis=(0, 1))
        height = points[:, :, 2].max()
        if not EPS < height <= limit + EPS:
            continue
        hull = MultiPoint(points.reshape(-1, 3)[:, :2]).convex_hull
        if hull.area < EPS:
            continue
        xy = np.array(hull.exterior.coords)
        # GEOS may flag intermediate divisions on axis-aligned edges.
        with np.errstate(divide="ignore", invalid="ignore"):
            box = np.array(hull.minimum_rotated_rectangle.exterior.coords)
        dx, dy = box[1] - box[0]
        angle = -math.degrees(math.atan2(dy, dx)) % 90
        options = []
        # Include diagonal placements, but discard any dominated in both axes.
        for yaw in [0, 90, angle, angle + 90, *range(5, 180, 5)]:
            w, d = np.ptp(xy @ yaw_matrix(yaw)[:2, :2].T, axis=0)
            if w > width + EPS or d > depth + EPS:
                continue
            if any(x <= w + EPS and y <= d + EPS for x, y, _ in options):
                continue
            options = [(x, y, r) for x, y, r in options if x < w - EPS or y < d - EPS]
            options.append((float(w), float(d), yaw))
        if options:
            return Part(name, points, up, float(height), options)
    raise ValueError(f"{name}: no flat, fitting orientation for {size} mm with up={mode}")


@dataclass
class Placement:
    part: Part
    x: float
    y: float
    width: float
    depth: float
    yaw: float

    def triangles(self):
        points = self.part.mesh @ yaw_matrix(self.yaw).T
        return points - points.min(axis=(0, 1)) + [self.x, self.y, 0]


def subtract(free, used):
    """MaxRects split. Free rectangles overlap, so split every intersecting one."""
    left, bottom, right, top = used
    pieces = []
    for x, y, r, t in free:
        if x >= right or y >= top or r <= left or t <= bottom:
            pieces.append((x, y, r, t))
            continue
        if x < left:
            pieces.append((x, y, left, t))
        if y < bottom:
            pieces.append((x, y, r, bottom))
        if r > right:
            pieces.append((right, y, r, t))
        if t > top:
            pieces.append((x, top, r, t))
    def contains(outer, inner):
        return (outer[0] <= inner[0] and outer[1] <= inner[1]
                and outer[2] >= inner[2] and outer[3] >= inner[3])

    return [rect for rect in dict.fromkeys(pieces)
            if not any(other != rect and contains(other, rect) for other in pieces)]


def attempt(parts, width, depth, gap, strategy):
    plates, spaces = [], []
    for part in parts:
        for i in range(len(plates) + 1):
            if i == len(plates):
                plates.append([])
                spaces.append([(0, 0, width + gap, depth + gap)])
            choices = []
            for x, y, r, t in spaces[i]:
                for w, d, yaw in part.options:
                    dx, dy = r - x - w - gap, t - y - d - gap
                    if min(dx, dy) < -EPS:
                        continue
                    scores = [(min(dx, dy), max(dx, dy)), (y + d, x),
                              ((r - x) * (t - y) - (w + gap) * (d + gap), min(dx, dy))]
                    choices.append((scores[strategy], x, y, w, d, yaw))
            if choices:
                _, x, y, w, d, yaw = min(choices)
                plates[i].append(Placement(part, x, y, w, d, yaw))
                spaces[i] = subtract(spaces[i], (x, y, x + w + gap, y + d + gap))
                break
    return plates


def footprint(plate):
    return max(p.x + p.width for p in plate), max(p.y + p.depth for p in plate)


def cost(plates):
    return (len(plates), sum(max(p.part.height for p in plate) for plate in plates),
            sum(math.prod(footprint(plate)) for plate in plates))


def pack(parts, bed, margin, gap):
    width, depth, height = bed
    def key(part):
        w, d, _ = min(part.options, key=lambda o: o[0] * o[1])
        return (w * d, max(w, d), min(w, d), part.height)

    orders = [sorted(parts, key=lambda p: key(p)[i], reverse=True) for i in range(4)]
    best = min((attempt(order, width - 2*margin, depth - 2*margin, gap, s)
                for order in orders for s in range(3)), key=cost)
    if sum(map(len, best)) != len(parts):
        raise ValueError("Incomplete layout")
    for plate in best:
        w, d = footprint(plate)
        bounds = []
        for p in plate:
            p.x += (width - w) / 2
            p.y += (depth - d) / 2
            points = p.triangles()
            lo, hi = points.min(axis=(0, 1)), points.max(axis=(0, 1))
            if (np.any(lo < np.array([margin, margin, 0]) - EPS) or
                    np.any(hi > np.array([width-margin, depth-margin, height]) + EPS)):
                raise ValueError(f"{p.part.name}: outside build volume")
            bounds.append((lo[:2], hi[:2]))
        for (a, b), (c, d) in combinations(bounds, 2):
            if max(np.max(a - d), np.max(c - b)) < gap - EPS:
                raise ValueError("Layout violates object spacing")
    return best
