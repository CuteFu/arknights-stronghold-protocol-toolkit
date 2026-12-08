"""Map classification from season colour references and projected tile samples."""
from functools import lru_cache

import cv2
import numpy as np

from routes import assistant_data


@lru_cache(maxsize=2)
def sample_geometry(camera):
    data = assistant_data('garrison_board_refs')
    corners = data['cameras'][camera]
    grid, screen = zip(*corners)
    transform = cv2.getPerspectiveTransform(np.float32(grid), np.float32(screen))
    points = [(col + dx, row + dy) for row in range(5) for col in range(-1, 8)
              for dx, dy in ((.32, .72), (.72, .32))]
    xy = cv2.perspectiveTransform(np.float32([points]), transform)[0]
    # Match the two per-cell RGB samples defined by the season reference file.
    offsets = np.float32([(dx, dy) for dx in (-.025, 0, .025) for dy in (-.03, 0, .03)])
    samples = np.concatenate([(xy - .5) * scale + .5 + offsets[:, None]
                              for scale in (.92, 1, 1.08, 1.16)])
    pixels = (samples * [400, 225]).astype(int)
    maps = data['maps']
    colors = np.float32([refs.get(camera, refs['expanded']) for refs in maps.values()])
    return tuple(maps), colors, pixels


def identify_map(frame, expanded):
    names, colors, points = sample_geometry('expanded' if expanded else 'collapsed')
    view = cv2.resize(frame, (400, 225), interpolation=cv2.INTER_AREA)
    pixels = cv2.blur(view, (5, 5))[points[:, :, 1], points[:, :, 0], ::-1]
    difference = pixels[:, None] - colors
    match = classify(names, difference)
    if match or not expanded:
        return match
    # A uniform colour shift varies with the client's lighting settings.
    # Correct only a small global offset, preserving spatial contrast and the rejection margin.
    tint = np.median(difference, axis=2, keepdims=True).clip(-22, 22)
    return classify(names, difference - tint)


def classify(names, difference):
    distance = np.linalg.norm(difference, axis=-1).clip(max=45)
    scores = distance.mean(axis=2)
    by_map = scores.min(axis=0)
    first, second = by_map.argsort()[:2]
    closest = distance[scores[:, first].argmin(), first]
    trimmed = np.sort(closest)[:63].mean()
    if trimmed > 13 or by_map[second] - by_map[first] < 4:
        return None
    return 'desert-01' if names[first] == 'm01' else names[first]
