"""Procedural character acting (cut-out / Live2D-style rig motion).

Every character gets a MotionTrack: a pure function of time returning a Pose2D (offset, rotation,
squash/stretch, head tilt, flip, afterimage strength, hit tint...). Motion comes from:
  * idle acting   - head sway, body sway (always on),
  * auto acting   - a short gesture when a line starts, chosen from the expression,
  * script moves  - `Move: enter_left, attack, jump...` written on a line.
Moves are additive; "persistent" moves (enter/exit/walk/turn) keep their end state.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

MOVES = {
    "enter_left", "enter_right", "exit_left", "exit_right", "walk_left", "walk_right",
    "jump", "dash", "attack", "hit", "dodge", "float", "power_up", "turn",
    "tilt", "tilt_left", "tilt_right", "shake_head", "lean_in", "bounce", "recoil", "nod",
}
AUTO_ACTING = {"angry": "lean_in", "shocked": "recoil", "happy": "bounce", "smirk": "tilt", "neutral": "nod"}


def _clamp01(x: float) -> float:
    return 0.0 if x < 0 else 1.0 if x > 1 else x


def _ease(x: float) -> float:
    x = _clamp01(x)
    return x * x * (3 - 2 * x)


def _ease_out(x: float) -> float:
    x = _clamp01(x)
    return 1 - (1 - x) ** 3


def _ease_in(x: float) -> float:
    x = _clamp01(x)
    return x * x * x


def _bump(t: float, s: float, attack: float, hold: float, release: float) -> float:
    """0 -> 1 (attack) -> hold -> 0 (release). Envelope for temporary gestures."""
    if t < s:
        return 0.0
    u = t - s
    if u < attack:
        return _ease_out(u / attack)
    u -= attack
    if u < hold:
        return 1.0
    u -= hold
    return 1.0 - _ease(u / release) if u < release else 0.0


@dataclass
class Pose2D:
    dx: float = 0.0
    dy: float = 0.0
    rot: float = 0.0        # degrees, body lean (positive = clockwise on screen)
    sx: float = 1.0
    sy: float = 1.0
    head: float = 0.0       # degrees, head tilt (mesh warp)
    flip: bool = False
    afterimage: float = 0.0
    tint_red: float = 0.0
    tremor: float = 0.0
    aura: bool = False
    hidden: bool = False


@dataclass
class MoveEvent:
    move: str
    start: float
    end: float
    target_dx: float = 0.0     # signed distance to the target (attack/dash)
    direction: int = 1         # +1 right, -1 left (hit knockback, dodge)
    auto: bool = False


@dataclass
class MotionTrack:
    name: str
    home_x: float
    sprite_w: float
    screen_w: float
    phase: float = 0.0
    events: List[MoveEvent] = field(default_factory=list)
    impacts: List[Tuple[float, str]] = field(default_factory=list)  # (time, target) for attacks

    # ------------------------------------------------------------------ helpers
    def _offscreen(self, side: str) -> float:
        half = self.sprite_w * 0.55 + 60
        return -(self.home_x + half) if side == "left" else (self.screen_w - self.home_x + half)

    def speaking_accent(self, t: float, speaking: bool) -> float:
        return 1.6 * math.sin(2 * math.pi * (t * 0.9 + self.phase)) if speaking else 0.0

    # ------------------------------------------------------------------ evaluation
    def state(self, t: float, speaking: bool = False) -> Pose2D:
        p = Pose2D()
        # idle acting: gentle head + body sway so the character is never frozen
        p.head = 2.2 * math.sin(2 * math.pi * (t / 4.3 + self.phase)) + self.speaking_accent(t, speaking)
        p.rot = 0.7 * math.sin(2 * math.pi * (t / 5.1 + self.phase * 1.7))
        flip = False
        for ev in self.events:
            s, m = ev.start, ev.move
            u = t - s
            if m in ("enter_left", "enter_right"):
                off = self._offscreen("left" if m == "enter_left" else "right")
                k = _ease_out(u / 1.0)
                p.dx += off * (1 - k)
                if 0 <= u < 1.0:  # walking bounce while entering
                    p.dy -= abs(math.sin(u * math.pi * 4)) * 14
                    p.rot += 2.5 * math.sin(u * math.pi * 4)
            elif m in ("exit_left", "exit_right"):
                off = self._offscreen("left" if m == "exit_left" else "right")
                k = _ease_in(u / 0.9)
                p.dx += off * k
                if 0 <= u < 0.9:
                    p.dy -= abs(math.sin(u * math.pi * 4)) * 14
                    p.afterimage = max(p.afterimage, k * 0.6)
            elif m in ("walk_left", "walk_right"):
                dist = self.screen_w * 0.2 * (-1 if m == "walk_left" else 1)
                dur = 1.2
                p.dx += dist * _ease(u / dur)
                if 0 <= u < dur:
                    p.dy -= abs(math.sin(u * math.pi * 3.5)) * 12
                    p.rot += 2.0 * math.sin(u * math.pi * 3.5)
            elif m == "jump":
                dur = 0.75
                if 0 <= u < dur:
                    q = u / dur
                    p.dy -= math.sin(math.pi * _clamp01((q - 0.12) / 0.76)) * 125
                    if q < 0.12 or q > 0.88:  # squash on take-off and landing
                        p.sy *= 0.9
                        p.sx *= 1.06
                    else:
                        p.sy *= 1.05
                        p.sx *= 0.97
            elif m in ("dash", "attack"):
                reach = ev.target_dx - math.copysign(self.sprite_w * 0.55, ev.target_dx) if ev.target_dx else ev.direction * 260
                windup, strike, hold, back = 0.15, 0.13, 0.35, 0.4
                if u < 0:
                    pass
                elif u < windup:  # anticipation: pull back
                    p.dx -= math.copysign(40, reach) * _ease(u / windup)
                    p.rot -= math.copysign(4, reach) * _ease(u / windup)
                elif u < windup + strike:  # strike
                    k = _ease_in((u - windup) / strike)
                    p.dx += -math.copysign(40, reach) * (1 - k) + reach * k
                    p.rot += math.copysign(9, reach) * k
                    p.sx *= 1 + 0.08 * k
                    p.afterimage = max(p.afterimage, 1.0)
                elif u < windup + strike + hold:
                    p.dx += reach
                    p.rot += math.copysign(9, reach)
                elif u < windup + strike + hold + back:
                    k = _ease((u - windup - strike - hold) / back)
                    p.dx += reach * (1 - k)
                    p.rot += math.copysign(9, reach) * (1 - k)
            elif m == "hit":
                k = _bump(t, s, 0.06, 0.12, 0.45)
                p.dx += ev.direction * 70 * k
                p.rot += ev.direction * 7 * k
                p.head += ev.direction * 6 * k
                p.tint_red = max(p.tint_red, _bump(t, s, 0.02, 0.1, 0.2) * 0.55)
                p.tremor = max(p.tremor, k)
            elif m == "dodge":
                k = _bump(t, s, 0.12, 0.25, 0.35)
                p.dx += ev.direction * 140 * k
                p.rot += ev.direction * 6 * k
                if 0 <= u < 0.12:
                    p.afterimage = max(p.afterimage, 0.9)
            elif m == "float":
                k = _ease((t - s) / 0.6) * (1 - _ease((t - ev.end) / 0.6)) if t >= s else 0.0
                p.dy -= (45 + 10 * math.sin(t * 2.2)) * k
            elif m == "power_up":
                if s <= t < ev.end + 0.3:
                    k = _ease((t - s) / 0.5)
                    p.dy -= 25 * k
                    p.sx *= 1 + 0.025 * k * (1 + math.sin(t * 9))
                    p.sy *= 1 + 0.03 * k
                    p.tremor = max(p.tremor, 0.6 * k)
                    p.aura = True
            elif m == "turn":
                if u >= 0.22:
                    flip = not flip
                if 0 <= u < 0.22:  # squash through the turn
                    p.sx *= max(0.05, abs(math.cos(math.pi * u / 0.22)))
            elif m in ("tilt", "tilt_left", "tilt_right"):
                sign = -1 if m == "tilt_left" else 1
                p.head += sign * 8 * _bump(t, s, 0.25, max(0.2, ev.end - s - 0.6), 0.4)
            elif m == "shake_head":
                if 0 <= u < 0.9:
                    p.head += 7 * math.sin(u * math.pi * 6) * (1 - u / 0.9)
            elif m == "lean_in":
                k = _bump(t, s, 0.25, max(0.1, ev.end - s - 0.7), 0.45)
                toward = -1 if self.home_x > self.screen_w / 2 else 1
                p.dx += toward * 35 * k
                p.rot += toward * 3 * k
                p.sx *= 1 + 0.035 * k
                p.sy *= 1 + 0.035 * k
            elif m == "bounce":
                if 0 <= u < 0.6:
                    p.dy -= abs(math.sin(u * math.pi * 2 / 0.6)) * 22
                    p.sy *= 1 + 0.03 * math.sin(u * math.pi * 2 / 0.6)
            elif m == "recoil":
                k = _bump(t, s, 0.08, 0.3, 0.5)
                away = 1 if self.home_x > self.screen_w / 2 else -1
                p.dx += away * 45 * k
                p.dy += 10 * k
                p.sy *= 1 + 0.04 * k
                p.head -= away * 4 * k
            elif m == "nod":
                if 0 <= u < 0.5:
                    p.dy += math.sin(u * math.pi * 2 / 0.5) ** 2 * 6
        p.flip = flip
        # fully off-screen before an enter / after an exit
        x = self.home_x + p.dx
        p.hidden = x < -self.sprite_w or x > self.screen_w + self.sprite_w
        return p


def build_tracks(lines: List[dict], actors: Dict[str, dict], screen_w: float, line_window) -> Dict[str, MotionTrack]:
    """Create one MotionTrack per on-screen actor from the scene's lines.

    actors: name -> {"x": home_x, "sprite_w": width, "phase": 0..1}
    line_window: callable(line) -> (start, end)
    """
    tracks = {n: MotionTrack(n, a["x"], a["sprite_w"], screen_w, a.get("phase", 0.0)) for n, a in actors.items()}
    for ln in lines:
        name = ln["char"]
        if name not in tracks:
            continue
        s, e = line_window(ln)
        moves = [m for m in ln.get("moves", []) if m in MOVES]
        if not moves and ln.get("dialogue"):
            auto = AUTO_ACTING.get(ln.get("expr") or "neutral")
            if auto:
                tracks[name].events.append(MoveEvent(auto, s, e, auto=True))
            continue
        for m in moves:
            ev = MoveEvent(m, s + (0.05 if m in ("attack", "dash") else 0.0), e)
            if m in ("attack", "dash", "dodge", "hit"):
                others = [o for o in tracks if o != name]
                if others:
                    target = min(others, key=lambda o: abs(tracks[o].home_x - tracks[name].home_x))
                    ev.target_dx = tracks[target].home_x - tracks[name].home_x
                    ev.direction = 1 if ev.target_dx > 0 else -1
                    if m in ("dodge", "hit"):
                        ev.direction = -ev.direction  # move away from the opponent
                    if m == "attack":
                        impact = ev.start + 0.15 + 0.13
                        tracks[name].impacts.append((impact, target))
                        tracks[target].events.append(MoveEvent("hit", impact, impact + 0.6,
                                                               direction=ev.direction))
                else:
                    ev.direction = 1 if tracks[name].home_x < screen_w / 2 else -1
            tracks[name].events.append(ev)
    for tr in tracks.values():
        tr.events.sort(key=lambda ev: ev.start)
    return tracks


def first_entry_hidden(lines: List[dict], name: str) -> bool:
    """True when the character's first move in the scene is an entrance (they start off-screen)."""
    for ln in lines:
        if ln["char"] == name and ln.get("moves"):
            return any(m.startswith("enter_") for m in ln["moves"])
    return False
