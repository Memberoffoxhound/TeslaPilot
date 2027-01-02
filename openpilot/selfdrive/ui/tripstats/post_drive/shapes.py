# Soft-edged CPU raylib shapes with 1 px alpha feathering.
# Adapted from evpilotgo/openpilot (MIT License).
from __future__ import annotations

import math

import numpy as np
import raylib_nb as rl

RING = np.column_stack((np.cos(np.linspace(0, 2 * math.pi, 33)), np.sin(np.linspace(0, 2 * math.pi, 33))))


def pack(rgb, alpha=1.0) -> np.ndarray:
  rgb = np.asarray(rgb, dtype=np.uint32)
  a = np.rint(np.clip(alpha, 0.0, 1.0) * np.float64(255)).astype(np.uint32)
  return (rgb[..., 0] | rgb[..., 1] << 8 | rgb[..., 2] << 16 | a << 24).astype(np.uint32)


def triangles(points: np.ndarray, colors: np.ndarray, mode: int = rl.cpu.TRIANGLE_LIST) -> None:
  if len(points) >= 3:
    rl.cpu.target_raylib()
    rl.cpu.triangles(np.ascontiguousarray(points, dtype=np.float32), np.ascontiguousarray(colors, dtype=np.uint32), mode)


def quads(a, b, c, d, colors_ab, colors_cd) -> None:
  points = np.empty((len(a), 6, 2), dtype=np.float32)
  colors = np.empty((len(a), 6), dtype=np.uint32)
  for i, (corner, color) in enumerate(((a, colors_ab), (b, colors_ab), (c, colors_cd), (a, colors_ab), (c, colors_cd), (d, colors_cd))):
    points[:, i], colors[:, i] = corner, color
  triangles(points.reshape(-1, 2), colors.reshape(-1))


def _strokes(p: np.ndarray, q: np.ndarray, side_p: np.ndarray, side_q: np.ndarray, width: float, rgb: np.ndarray, alpha: float) -> None:
  full, clear = pack(rgb, alpha), pack(rgb, 0.0)
  inner, outer = max(width / 2 - 0.5, 0.0), width / 2 + 0.5
  rails = ((-outer, -inner, clear, full), (-inner, inner, full, full), (inner, outer, full, clear))
  quads(np.concatenate([p + side_p * near for near, *_ in rails]), np.concatenate([q + side_q * near for near, *_ in rails]),
        np.concatenate([q + side_q * far for _, far, *_ in rails]), np.concatenate([p + side_p * far for _, far, *_ in rails]),
        np.concatenate([c for *_, c, _ in rails]), np.concatenate([c for *_, c in rails]))


def _unit(v: np.ndarray) -> np.ndarray:
  return v / np.maximum(np.hypot(v[:, 0], v[:, 1]), 1e-6)[:, None]


def segments(p: np.ndarray, q: np.ndarray, width: float, rgb) -> None:
  side = _unit(np.column_stack((p[:, 1] - q[:, 1], q[:, 0] - p[:, 0])))
  _strokes(p, q, side, side, width, np.tile(rgb, (len(p), 1)), 1.0)


def line(points: np.ndarray, width: float, rgb: np.ndarray, alpha: float = 1.0) -> None:
  if len(points) < 2:
    return
  part = np.diff(points, axis=0)
  normal = _unit(np.column_stack((-part[:, 1], part[:, 0])))
  side = np.concatenate((normal[:1], normal[:-1] + normal[1:], normal[-1:]))
  back = np.hypot(side[:, 0], side[:, 1]) < 0.4
  side[back] = np.concatenate((normal, normal[-1:]))[back]
  side = _unit(side)
  _strokes(points[:-1], points[1:], side[:-1], side[1:], width, rgb, alpha)


def disc(x: float, y: float, r: float, rgb, alpha: float = 1.0) -> None:
  center = np.array([x, y])
  full, clear = pack(rgb, alpha), pack(rgb, 0.0)
  inner, outer = center + RING * max(r - 0.5, 0.0), center + RING * (r + 0.5)
  triangles(np.concatenate((center[None], inner)), np.full(len(inner) + 1, full), rl.cpu.TRIANGLE_FAN)
  n = len(inner) - 1
  quads(inner[:-1], inner[1:], outer[1:], outer[:-1], np.full(n, full), np.full(n, clear))


def rounded(x: float, y: float, w: float, h: float, r_top: float, r_bottom: float, rgb_top, rgb_bottom) -> None:
  if w <= 0 or h <= 0:
    return
  r_top, r_bottom = min(r_top, w / 2, h), min(r_bottom, w / 2, h)
  scale = min(1.0, h / max(r_top + r_bottom, 1e-6))
  r_top, r_bottom = r_top * scale, r_bottom * scale
  turn = np.linspace(0, math.pi / 2, 7)
  corners = ((x + w - r_top, y + r_top, r_top, -math.pi / 2), (x + w - r_bottom, y + h - r_bottom, r_bottom, 0.0),
             (x + r_bottom, y + h - r_bottom, r_bottom, math.pi / 2), (x + r_top, y + r_top, r_top, math.pi))
  way = np.concatenate([np.column_stack((np.cos(turn + a), np.sin(turn + a))) for *_, a in corners])
  edge = np.concatenate([np.tile((cx, cy), (len(turn), 1)) + r * way[i * len(turn):(i + 1) * len(turn)]
                         for i, (cx, cy, r, _) in enumerate(corners)])
  ring, way = np.concatenate((edge, edge[:1])), np.concatenate((way, way[:1]))

  def colors(points, alpha):
    f = np.clip((points[:, 1:] - y) / h, 0.0, 1.0)
    return pack(np.rint(np.asarray(rgb_top) * (1 - f) + np.asarray(rgb_bottom) * f), alpha)

  inner, outer = ring - way * 0.5, ring + way * 0.5
  fan = np.concatenate(([[x + w / 2, y + h / 2]], inner))
  triangles(fan, colors(fan, 1.0), rl.cpu.TRIANGLE_FAN)
  full, clear = colors(inner, 1.0), colors(outer, 0.0)
  strip = np.stack((inner, outer), axis=1).reshape(-1, 2)
  triangles(strip, np.stack((full, clear), axis=1).reshape(-1), rl.cpu.TRIANGLE_STRIP)


def polygon(points: np.ndarray, rgb) -> None:
  triangles(points, np.full(len(points), pack(rgb)), rl.cpu.TRIANGLE_FAN)
  closed = np.concatenate((points, points[:1]))
  line(closed, 1.0, np.tile(rgb, (len(points), 1)))
