"""Optional Qt 6 system tray and local viewer for ComputerUser.

The tray is a client of the local daemon, never a desktop input backend.  The
viewer is read-only unless the daemon confirms a human takeover is active.
"""
from __future__ import annotations

import argparse
import base64
import fcntl
import stat
import subprocess
import math
import os
import sys
import time
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable

from .cursor import CursorMotion, CursorFrame
from .framebuffer import read_frame
from .workspaces import TITLE, detect_workspace_adapter


_FALLBACK = (
    "ComputerUser's tray requires PySide6 (or PyQt6), a graphical session, "
    "and a system-tray host. On Fedora, try /usr/bin/python3 -m computeruser.tray "
    "with python3-pyside6 installed. For Hyprland, enable Waybar's tray module.\n"
    "You can use the ComputerUser CLI instead (python3 -m computeruser.cli --help)."
)


_STATE_LABEL = {
    "offline": "Service offline",
    "stopped": "Workspace stopped",
    "ready": "Workspace ready",
    "active": "Agent active",
    "paused": "Agent paused",
    "takeover": "Human takeover",
}
_STATE_COLOR = {
    "offline": "#768291", "stopped": "#768291", "ready": "#40b394",
    "active": "#43c477", "paused": "#f6b84a", "takeover": "#8e9dfc",
}


def _status_label(status: dict[str, Any]) -> str:
    state = status.get("state", "offline")
    label = _STATE_LABEL.get(state, "Unknown state")
    if status.get("agent_enabled") and state in {"ready", "active", "paused"}:
        label += " · access granted"
    return label


def _pixel_at(rect: tuple[float, float, float, float], position: tuple[float, float],
              size: tuple[int, int]) -> tuple[int, int] | None:
    """Map a point in a letterboxed viewer to a desktop screenshot pixel."""
    left, top, width, height = rect
    x, y = position
    sw, sh = size
    if width <= 0 or height <= 0 or sw <= 0 or sh <= 0:
        return None
    if not (left <= x < left + width and top <= y < top + height):
        return None
    return min(sw - 1, int((x - left) * sw / width)), min(sh - 1, int((y - top) * sh / height))


def _import_qt():
    try:
        from PySide6 import QtCore, QtGui, QtWidgets
    except ImportError:
        from PyQt6 import QtCore, QtGui, QtWidgets
    return QtCore, QtGui, QtWidgets


def _build_ui(QtCore, QtGui, QtWidgets, request: Callable[..., Any]):
    Qt = QtCore.Qt

    def icon(state: str):
        pix = QtGui.QPixmap(64, 64)
        pix.fill(Qt.GlobalColor.transparent)
        painter = QtGui.QPainter(pix)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QtGui.QColor("#202837"))
        painter.drawRoundedRect(QtCore.QRectF(3, 3, 58, 58), 13, 13)
        painter.setBrush(QtGui.QColor("#dbe6fa"))
        painter.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(x, y) for x, y in
            [(19, 13), (19, 45), (29, 36), (36, 51), (42, 48), (35, 33), (49, 31)]]))
        painter.setBrush(QtGui.QColor(_STATE_COLOR.get(state, "#768291")))
        painter.drawEllipse(QtCore.QRectF(44, 44, 15, 15))
        painter.end()
        return QtGui.QIcon(pix)

    def control_icon(kind):
        pix = QtGui.QPixmap(20, 20)
        pix.fill(Qt.GlobalColor.transparent)
        p = QtGui.QPainter(pix)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        pen = QtGui.QPen(QtGui.QColor("#a7c1dc"), 1.65)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        if kind == "close":
            p.drawLine(6, 6, 14, 14)
            p.drawLine(14, 6, 6, 14)
        else:
            for x, y, dx, dy in ((5,5,4,4),(15,5,-4,4),(5,15,4,-4),(15,15,-4,-4)):
                if kind == "restore":
                    p.drawLine(x, y+dy, x+dx, y+dy)
                    p.drawLine(x+dx, y+dy, x+dx, y)
                else:
                    p.drawLine(x, y+dy, x, y)
                    p.drawLine(x, y, x+dx, y)
        p.end()
        return QtGui.QIcon(pix)

    special_keys = {getattr(Qt.Key, "Key_" + key): value for key, value in {
        "Escape": "Escape", "Tab": "Tab", "Backtab": "Tab", "Backspace": "BackSpace",
        "Return": "Return", "Enter": "KP_Enter", "Insert": "Insert", "Delete": "Delete",
        "Home": "Home", "End": "End", "Left": "Left", "Up": "Up", "Right": "Right",
        "Down": "Down", "PageUp": "Page_Up", "PageDown": "Page_Down", "Space": "space",
        **{f"F{i}": f"F{i}" for i in range(1, 13)},
    }.items()}

    class Canvas(QtWidgets.QWidget):
        def __init__(self, viewer):
            super().__init__(viewer)
            self.viewer = viewer
            self.pixmap = QtGui.QPixmap()
            self.draw_rect = QtCore.QRectF()
            self.motion = CursorMotion()
            self.cursor_frame = CursorFrame(None)
            self.animation = QtCore.QTimer(self)
            self.animation.setTimerType(Qt.TimerType.PreciseTimer)
            self.animation.setInterval(16)
            self.animation.timeout.connect(self.animate_cursor)
            self.last_move = 0.0
            self.drag_origin = None
            self.setMinimumSize(320, 180)
            self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.setMouseTracking(True)

        def paintEvent(self, event):
            painter = QtGui.QPainter(self)
            painter.fillRect(self.rect(), QtGui.QColor("#090d14"))
            if self.pixmap.isNull():
                painter.setPen(QtGui.QColor("#e1e6f0"))
                painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Waiting for screenshot…")
                self.draw_rect = QtCore.QRectF()
            else:
                scale = min(self.width() / self.pixmap.width(), self.height() / self.pixmap.height())
                w, h = self.pixmap.width() * scale, self.pixmap.height() * scale
                self.draw_rect = QtCore.QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)
                painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform)
                painter.drawPixmap(self.draw_rect, self.pixmap, QtCore.QRectF(self.pixmap.rect()))
                frame = self.cursor_frame
                if frame.position is not None:
                    x, y = frame.position
                    if 0 <= x < self.pixmap.width() and 0 <= y < self.pixmap.height():
                        cx, cy = self.draw_rect.left() + x * scale, self.draw_rect.top() + y * scale
                        painter.save()
                        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
                        painter.setClipRect(self.draw_rect)
                        painter.translate(cx, cy)
                        if frame.ripple is not None:
                            fade = 1 - frame.ripple
                            radius = 7 + 22 * frame.ripple
                            painter.setBrush(Qt.BrushStyle.NoBrush)
                            painter.setPen(QtGui.QPen(QtGui.QColor(56, 149, 255, int(195 * fade)), 1.8))
                            painter.drawEllipse(QtCore.QPointF(1, 1), radius, radius)
                        painter.scale(frame.scale, frame.scale)
                        # Small rounded pointer, with its hotspot exactly on the target.
                        path = QtGui.QPainterPath()
                        path.moveTo(1, 1)
                        path.quadTo(0, -1, 3, 0.7)
                        path.lineTo(20, 12.5)
                        path.quadTo(23, 15, 19.5, 15.5)
                        path.lineTo(12, 16)
                        path.quadTo(10, 16.2, 8.5, 18)
                        path.lineTo(4, 22)
                        path.quadTo(1, 24, 1, 20.5)
                        path.closeSubpath()
                        for width, alpha in ((12, 21), (8, 42), (5, 83)):
                            pen = QtGui.QPen(QtGui.QColor(38, 133, 255, alpha), width)
                            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                            painter.setPen(pen)
                            painter.setBrush(Qt.BrushStyle.NoBrush)
                            painter.drawPath(path)
                        gradient = QtGui.QLinearGradient(0, 0, 18, 25)
                        gradient.setColorAt(0, QtGui.QColor("#79c1ff"))
                        gradient.setColorAt(.55, QtGui.QColor("#3c94ff"))
                        gradient.setColorAt(1, QtGui.QColor("#1768e6"))
                        edge = QtGui.QPen(QtGui.QColor("#060a12"), 1.9)
                        edge.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                        painter.setPen(edge)
                        painter.setBrush(QtGui.QBrush(gradient))
                        painter.drawPath(path)
                        painter.restore()
            painter.end()

        def set_cursor(self, point, events=None, session=None):
            self.motion.observe(point, events, session)
            self.animate_cursor()
            if self.cursor_frame.moving and self.viewer.visible_to_user() and not self.animation.isActive():
                self.animation.start()

        def animate_cursor(self):
            frame = self.motion.sample()
            if frame != self.cursor_frame:
                self.cursor_frame = frame
                self.update()
            if not frame.moving or not self.viewer.visible_to_user():
                self.animation.stop()

        def set_image(self, data: bytes):
            pix = QtGui.QPixmap()
            if not pix.loadFromData(data, "PNG"):
                raise ValueError("Invalid screenshot PNG")
            self.pixmap = pix
            self.update()

        def point(self, event):
            rect = self.draw_rect
            pos = event.position()
            return _pixel_at((rect.x(), rect.y(), rect.width(), rect.height()),
                             (pos.x(), pos.y()), (self.pixmap.width(), self.pixmap.height()))

        def mousePressEvent(self, event):
            if not self.viewer.controlling:
                return
            self.setFocus()
            point = self.point(event)
            button = {Qt.MouseButton.LeftButton: "left", Qt.MouseButton.MiddleButton: "middle",
                      Qt.MouseButton.RightButton: "right"}.get(event.button())
            if point and button:
                self.drag_origin = (point, button)
                if self.viewer.live_buttons:
                    self.viewer.input("human.button_down", {"x": point[0], "y": point[1], "button": button})

        def mouseReleaseEvent(self, event):
            origin = self.drag_origin
            self.drag_origin = None
            if not self.viewer.controlling or not origin:
                return
            (x1, y1), button = origin
            point = self.point(event)
            if self.viewer.live_buttons:
                if point is None:
                    self.viewer.input("human.release_pointer", {})
                else:
                    self.viewer.input("human.button_up", {"x": point[0], "y": point[1], "button": button})
                return
            if point is None:
                return
            x2, y2 = point
            if abs(x2 - x1) > 4 or abs(y2 - y1) > 4:
                self.viewer.input("human.drag", {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "button": button})
            else:
                self.viewer.input("human.click", {"x": x2, "y": y2, "button": button})

        def mouseMoveEvent(self, event):
            if (self.drag_origin and not self.viewer.live_buttons) or not self.viewer.controlling or time.monotonic() - self.last_move < 0.025:
                return
            point = self.point(event)
            if point:
                self.last_move = time.monotonic()
                self.viewer.input("human.move", {"x": point[0], "y": point[1]}, motion=True)

        def wheelEvent(self, event):
            if not self.viewer.controlling:
                return
            delta = event.angleDelta()
            point = self.point(event)
            if not point or not (delta.x() or delta.y()):
                return
            self.viewer.input("human.move", {"x": point[0], "y": point[1]})
            # Positive Qt wheel delta means up, unlike the IPC's positive-down convention.
            dx = -int(math.copysign(max(1, abs(delta.x()) // 120), delta.x())) if delta.x() else 0
            dy = -int(math.copysign(max(1, abs(delta.y()) // 120), delta.y())) if delta.y() else 0
            self.viewer.input("human.scroll", {"dx": dx, "dy": dy})

        def event(self, event):
            # Keep Tab inside the remote desktop during human takeover.
            if (self.viewer.controlling and event.type() == QtCore.QEvent.Type.KeyPress
                    and event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab)):
                self.keyPressEvent(event)
                return True
            return super().event(event)

        def keyPressEvent(self, event):
            if not self.viewer.controlling:
                return super().keyPressEvent(event)
            mods = event.modifiers()
            key = event.key()
            flags = [(Qt.KeyboardModifier.ControlModifier, "ctrl"),
                     (Qt.KeyboardModifier.AltModifier, "alt"),
                     (Qt.KeyboardModifier.MetaModifier, "super"),
                     (Qt.KeyboardModifier.ShiftModifier, "shift")]
            shortcut = any(mods & flag for flag, _ in flags[:3])
            name = special_keys.get(key)
            if name is None and not shortcut and event.text() and event.text().isprintable():
                # Printable Unicode, including non-US layouts, uses text rather than keycodes.
                self.viewer.input("human.type", {"text": event.text()})
                return
            if name is None and shortcut:
                if Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
                    name = chr(key).lower()
                elif Qt.Key.Key_0 <= key <= Qt.Key.Key_9:
                    name = chr(key)
            if name:
                prefix = [value for flag, value in flags if mods & flag]
                if key == Qt.Key.Key_Backtab and "shift" not in prefix:
                    prefix.append("shift")
                self.viewer.input("human.key", {"combo": "+".join(prefix + [name])})
            event.accept()

    class Viewer(QtWidgets.QWidget):
        def __init__(self, tray):
            super().__init__()
            self.tray = tray
            self.controlling = False
            self.workspace_mode = False
            self.native_workspace = False
            self.workspace_visible = False
            self.workspace_opening = False
            self.frame_cursor = None
            self.frame_events = None
            self.frame_session = None
            self.frame_hash = None
            self.setWindowTitle("ComputerUser — AI workspace")
            screen = QtGui.QGuiApplication.primaryScreen()
            available = screen.availableGeometry() if screen else QtCore.QRect(0, 0, 1280, 900)
            width = min(1280, max(640, available.width() - 70))
            height = min(835, max(390, available.height() - 80), round(width * .625) + 35)
            self.resize(width, height)
            self.setMinimumSize(420, 290)
            self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cu-input")
            self.capture_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cu-frames")
            self.metadata_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cu-pointer")
            self.metadata: Future | None = None
            self.raw_capture: Future | None = None
            self.raw_path = None
            self.raw_previous = None
            self.failed_framebuffer = None
            self.last_metadata = 0.0
            self.pending_motion = None
            self.live_buttons = False
            self.screenshot: Future | None = None
            self.inputs: list[Future] = []
            self.last_screenshot = 0.0
            self.last_error = ""
            self.status_line = QtWidgets.QLabel("Viewing")
            self.status_line.setObjectName("viewerStatus")
            self.status_line.setTextFormat(Qt.TextFormat.PlainText)
            self.dot = QtWidgets.QLabel("●")
            self.dot.setFixedWidth(13)
            self.mode_button = QtWidgets.QPushButton("Take control")
            self.mode_button.setObjectName("primaryControl")
            self.mode_button.clicked.connect(self.toggle_control)
            self.pause_button = QtWidgets.QPushButton("Pause")
            self.pause_button.clicked.connect(self.toggle_pause)
            self.launch_button = QtWidgets.QToolButton()
            self.launch_button.setText("Apps")
            self.launch_button.setMenu(self.tray.launch_menu)
            self.launch_button.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
            self.fullscreen_button = QtWidgets.QToolButton()
            self.fullscreen_button.setIcon(control_icon("fullscreen"))
            self.fullscreen_button.setToolTip("Toggle fullscreen")
            self.fullscreen_button.clicked.connect(self.toggle_fullscreen)
            self.close_button = QtWidgets.QToolButton()
            self.close_button.setIcon(control_icon("close"))
            self.close_button.setToolTip("Hide viewer")
            self.close_button.clicked.connect(self.request_hide)
            for button in (self.fullscreen_button, self.close_button):
                button.setFixedWidth(30)
            toolbar = self.toolbar = QtWidgets.QFrame()
            toolbar.setObjectName("viewerBar")
            toolbar.setFixedHeight(36)
            controls = QtWidgets.QHBoxLayout(toolbar)
            controls.setContentsMargins(8, 3, 5, 3)
            controls.setSpacing(5)
            controls.addWidget(self.dot)
            controls.addWidget(self.status_line, 1)
            for control in (self.mode_button, self.pause_button, self.launch_button, self.fullscreen_button, self.close_button):
                control.setFixedHeight(28)
                control.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                controls.addWidget(control)
            layout = self.main_layout = QtWidgets.QVBoxLayout(self)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(0)
            layout.addWidget(toolbar)
            self.canvas = Canvas(self)
            layout.addWidget(self.canvas, 1)
            self.reveal_tab = QtWidgets.QToolButton(self)
            self.reveal_tab.setObjectName("workspaceHandle")
            self.reveal_tab.setText("•••")
            self.reveal_tab.setToolTip("Show workspace controls")
            self.reveal_tab.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.reveal_tab.clicked.connect(self.reveal_controls)
            self.reveal_tab.hide()
            self.overlay_timer = QtCore.QTimer(self)
            self.overlay_timer.setSingleShot(True)
            self.overlay_timer.timeout.connect(self.hide_controls)
            self.setStyleSheet("""
                QToolButton#workspaceHandle { background: #182332; color: #a7c1dc; border: 1px solid #263648; border-top: 0; border-bottom-left-radius: 6px; border-bottom-right-radius: 6px; font-size: 11px; }
                QToolButton#workspaceHandle:hover { background: #25476d; }
                QWidget#viewerBar { background: #101721; border-bottom: 1px solid #253140; }
                QLabel#viewerStatus { color: #b7c8dc; font-size: 11px; }
                QWidget#viewerBar QPushButton, QWidget#viewerBar QToolButton {
                    color: #c8d6e8; background: #182332; border: 1px solid #263648;
                    border-radius: 6px; padding: 2px 8px; font-size: 11px; font-weight: 500;
                }
                QWidget#viewerBar QPushButton:hover, QWidget#viewerBar QToolButton:hover { background: #24354a; border-color: #4270a2; }
                QWidget#viewerBar QPushButton:pressed, QWidget#viewerBar QToolButton:pressed { background: #142438; }
                QWidget#viewerBar QPushButton:disabled, QWidget#viewerBar QToolButton:disabled { color: #535f70; background: #141b25; border-color: #202a36; }
                QWidget#viewerBar QPushButton#primaryControl { background: #1d3653; color: #a7d2ff; border: 1px solid #315c89; }
                QWidget#viewerBar QPushButton#primaryControl:hover { background: #25476d; }
                QWidget#viewerBar QPushButton#primaryControl:disabled { color: #596a81; background: #17212d; border-color: #263545; }
            """)
            self.timer = QtCore.QTimer(self)
            self.timer.setInterval(16)
            self.timer.timeout.connect(self.tick)
            self.timer.start()

        def visible_to_user(self):
            return self.isVisible() and (not self.native_workspace or self.workspace_visible)

        def release_drag(self):
            self.pending_motion = None
            if self.controlling and self.live_buttons and self.canvas.drag_origin:
                self.executor.submit(request, "human.release_pointer", {})
            self.canvas.drag_origin = None

        def set_workspace_visible(self, visible):
            self.workspace_opening = False
            self.workspace_visible = visible
            if not visible:
                self.release_drag()
                self.hide_controls(force=True)

        def set_workspace_mode(self, enabled, native=False):
            if (self.workspace_mode, self.native_workspace) == (enabled, native):
                return
            self.hide()
            self.workspace_mode, self.native_workspace = enabled, native
            self.workspace_opening = False
            self.workspace_visible = False
            self.setWindowTitle(TITLE if native else "ComputerUser — AI workspace")
            self.setWindowFlag(Qt.WindowType.FramelessWindowHint, enabled)
            if enabled:
                self.main_layout.removeWidget(self.toolbar)
                self.toolbar.hide()
                self.reveal_tab.show()
                self.fullscreen_button.setIcon(control_icon("restore"))
                self.fullscreen_button.setToolTip("Open windowed preview")
            else:
                self.overlay_timer.stop()
                self.reveal_tab.hide()
                self.main_layout.insertWidget(0, self.toolbar)
                self.toolbar.show()
                self.fullscreen_button.setIcon(control_icon("fullscreen"))
                self.fullscreen_button.setToolTip("Open fullscreen workspace")
            self.position_overlay()

        def position_overlay(self):
            if not self.workspace_mode:
                return
            width = min(self.width(), max(435, self.toolbar.sizeHint().width()))
            self.toolbar.setGeometry((self.width() - width) // 2, 0, width, 36)
            self.reveal_tab.setGeometry((self.width() - 34) // 2, 0, 34, 17)
            self.toolbar.raise_()
            self.reveal_tab.raise_()

        def resizeEvent(self, event):
            super().resizeEvent(event)
            if hasattr(self, "toolbar") and hasattr(self, "reveal_tab"):
                self.position_overlay()

        def reveal_controls(self):
            if not self.workspace_mode:
                return
            self.reveal_tab.hide()
            self.toolbar.show()
            self.position_overlay()
            self.overlay_timer.start(2400)

        def hide_controls(self, force=False):
            if not self.workspace_mode:
                return
            if not force and (self.toolbar.underMouse() or self.tray.launch_menu.isVisible()):
                self.overlay_timer.start(1200)
                return
            self.overlay_timer.stop()
            self.toolbar.hide()
            self.reveal_tab.show()
            self.position_overlay()

        def request_hide(self):
            self.tray.hide_workspace()

        def toggle_pause(self):
            method = "human.resume" if self.tray.status.get("state") == "paused" else "human.pause"
            self.tray.action(method)

        def toggle_fullscreen(self):
            if self.workspace_mode:
                self.tray.open_windowed_preview()
            else:
                self.tray.open_viewer()

        def toggle_control(self):
            method = "human.finish_takeover" if self.controlling else "human.takeover"
            self.tray.action(method)

        def sync(self, status):
            controlling = status.get("state") == "takeover" and bool(status.get("running"))
            self.live_buttons = bool(status.get("viewer", {}).get("live_buttons"))
            if controlling != self.controlling:
                self.controlling = controlling
                if not controlling:
                    self.canvas.drag_origin = None
                    self.pending_motion = None
                    for future in self.inputs:
                        future.cancel()
                else:
                    self.canvas.setFocus()
            running = bool(status.get("running"))
            cursor = self.frame_cursor if self.frame_cursor is not None else (status.get("desktop", {}).get("cursor") if isinstance(status.get("desktop"), dict) else None)
            show_cursor = running and status.get("agent_enabled") and not self.controlling
            session = status.get("session_id")
            if self.frame_session is not None and session != self.frame_session:
                self.frame_cursor = None
                self.frame_events = None
                self.frame_hash = None
                self.raw_previous = None
                cursor = status.get("desktop", {}).get("cursor")
            self.frame_session = session
            self.canvas.set_cursor(cursor if show_cursor else None, self.frame_events, session)
            state = status.get("state", "offline")
            available = running and self.tray.pending is None
            self.mode_button.setEnabled(available)
            self.launch_button.setVisible(self.controlling)
            self.launch_button.setEnabled(self.controlling and bool(status.get("available_apps")) and available)
            self.pause_button.setVisible(bool(status.get("agent_enabled")) and not self.controlling)
            approval = status.get("approval")
            pending_approval = isinstance(approval, dict) and approval.get("status") == "pending"
            self.pause_button.setEnabled(available and state in ("active", "paused") and not pending_approval)
            self.pause_button.setText("Resume" if state == "paused" else "Pause")
            self.mode_button.setText("Finish control" if self.controlling else "Take control")
            dot_style = "color: " + _STATE_COLOR.get(state, "#768291") + "; font-size: 11px;"
            if self.dot.styleSheet() != dot_style:
                self.dot.setStyleSheet(dot_style)
            if not running:
                message = "Workspace offline"
                self.frame_cursor = self.frame_events = self.frame_hash = None
                if not self.canvas.pixmap.isNull():
                    self.canvas.pixmap = QtGui.QPixmap()
                    self.canvas.update()
            elif self.controlling:
                message = "Manual control"
            elif state == "active":
                message = "Agent active"
            elif state == "paused":
                message = "Agent paused"
            else:
                message = "Workspace ready"
            if pending_approval:
                message = "Approval required"
            if self.last_error:
                message = self.last_error[:70]
            if self.status_line.text() != message:
                self.status_line.setText(message)
            self.status_line.setToolTip("Manual input enabled; agent is paused" if self.controlling else "Read-only workspace view")

        def input(self, method, params, motion=False):
            if not self.controlling or not self.visible_to_user() or self.tray.pending is not None:
                return
            # Keep the latest pointer position instead of queuing stale mouse moves.
            if motion and self.inputs:
                self.pending_motion = (method, params)
                return
            self.pending_motion = None
            if len(self.inputs) >= 32 and method not in ("human.button_up", "human.release_pointer"):
                self.last_error = "Input queue busy; wait before entering more text."
                return
            self.inputs.append(self.executor.submit(request, method, params))

        def tick(self):
            remaining = []
            for future in self.inputs:
                if not future.done():
                    remaining.append(future)
                elif not future.cancelled():
                    try:
                        future.result()
                    except Exception:
                        # Do not echo request text or a potentially sensitive remote error.
                        self.last_error = "Input could not be delivered."
            self.inputs = remaining
            if not self.inputs and self.pending_motion and self.controlling:
                method, params = self.pending_motion
                self.pending_motion = None
                self.input(method, params, motion=True)
            status = self.tray.status
            viewer_info = status.get("viewer", {})
            fast_path = viewer_info.get("framebuffer") if isinstance(viewer_info, dict) else None
            if not isinstance(fast_path, str) or fast_path == self.failed_framebuffer:
                fast_path = None
            # Prepare the first image concurrently with the host workspace
            # opening, but do not grant manual input until visibility is confirmed.
            visible = (self.visible_to_user() or
                       (self.native_workspace and self.workspace_opening and self.isVisible())) and status.get("running")
            now = time.monotonic()
            if self.raw_capture is not None and self.raw_capture.done():
                future = self.raw_capture
                self.raw_capture = None
                try:
                    frame = future.result()
                    if visible and self.raw_path == fast_path and frame != self.raw_previous:
                        # RGB32 matches Xvfb's native pixel layout; copy before releasing frame bytes.
                        img = QtGui.QImage(frame.pixels, frame.width, frame.height, frame.stride, QtGui.QImage.Format.Format_RGB32)
                        if img.isNull(): raise ValueError("Invalid framebuffer pixels")
                        self.canvas.pixmap = QtGui.QPixmap.fromImage(img)
                        self.raw_previous = frame
                        self.canvas.update()
                    if self.raw_path == fast_path:
                        self.last_error = ""
                except Exception:
                    self.failed_framebuffer = self.raw_path
                    fast_path = None
                    self.raw_previous = None
            if self.metadata is not None and self.metadata.done():
                future = self.metadata
                self.metadata = None
                try:
                    result = future.result()
                    if visible and result.get("session_id") == status.get("session_id"):
                        self.frame_cursor = result.get("cursor")
                        self.frame_events = result.get("cursor_events")
                        self.frame_session = result.get("session_id")
                except Exception:
                    pass
            if visible and fast_path:
                if self.raw_capture is None and now - self.last_screenshot >= .030:
                    self.last_screenshot = now
                    self.raw_path = fast_path
                    self.raw_capture = self.capture_executor.submit(read_frame, fast_path)
                if self.metadata is None and now - self.last_metadata >= .070:
                    self.last_metadata = now
                    self.metadata = self.metadata_executor.submit(request, "human.viewer_state")
            if self.screenshot is not None and self.screenshot.done():
                future = self.screenshot
                self.screenshot = None
                try:
                    result = future.result()
                    if result.get("mime_type") != "image/png":
                        raise ValueError("Invalid image format")
                    if visible and not fast_path:
                        if not result.get("unchanged"):
                            encoded = result["data"]
                            if not isinstance(encoded, str) or len(encoded) > 40_000_000:
                                raise ValueError("Invalid screenshot size")
                            self.canvas.set_image(base64.b64decode(encoded, validate=True))
                        self.frame_hash = result.get("sha256")
                        self.frame_cursor = result.get("cursor")
                        self.frame_events = result.get("cursor_events")
                        self.frame_session = result.get("session_id", self.tray.status.get("session_id"))
                    self.last_error = ""
                except Exception:
                    self.last_error = "Screenshot unavailable."
            if visible and not fast_path and self.screenshot is None and now - self.last_screenshot > .12:
                self.last_screenshot = now
                self.screenshot = self.capture_executor.submit(request, "human.screenshot", {"if_changed_since": self.frame_hash} if self.frame_hash and not self.canvas.pixmap.isNull() else None)
            self.sync(self.tray.status)

        def hideEvent(self, event):
            self.release_drag()
            super().hideEvent(event)

        def closeEvent(self, event):
            # Closing the viewer never implicitly hands the session back to the agent.
            event.ignore()
            self.request_hide()

        def shutdown(self):
            self.timer.stop()
            self.overlay_timer.stop()
            self.canvas.animation.stop()
            # Discard queued manual events instead of replaying them after exit.
            self.pending_motion = None
            self.canvas.drag_origin = None
            self.hide()
            self.executor.shutdown(wait=False, cancel_futures=True)
            self.capture_executor.shutdown(wait=False, cancel_futures=True)
            self.metadata_executor.shutdown(wait=False, cancel_futures=True)

    class TaskDialog(QtWidgets.QDialog):
        """Display handoffs as untrusted text; resolution is always a human action."""
        def __init__(self):
            super().__init__()
            self.setWindowTitle("ComputerUser — Agent handoffs")
            self.resize(600, 440)
            self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cu-tasks")
            self.future = None
            self.operation = "list"
            self.last_poll = 0.0
            self.tasks = []
            self.status = QtWidgets.QLabel("Loading handoffs…")
            self.task_list = QtWidgets.QListWidget()
            self.description = QtWidgets.QPlainTextEdit()
            self.description.setReadOnly(True)
            self.description.setPlaceholderText("Select a handoff to see its requested task.")
            self.result = QtWidgets.QLineEdit()
            self.result.setPlaceholderText("Optional result or rejection reason")
            self.complete = QtWidgets.QPushButton("Mark completed")
            self.reject_button = QtWidgets.QPushButton("Reject")
            self.complete.clicked.connect(lambda: self.resolve("completed"))
            self.reject_button.clicked.connect(lambda: self.resolve("rejected"))
            self.task_list.currentRowChanged.connect(self.selection_changed)
            buttons = QtWidgets.QHBoxLayout()
            buttons.addWidget(self.complete)
            buttons.addWidget(self.reject_button)
            layout = QtWidgets.QVBoxLayout(self)
            layout.addWidget(self.status)
            layout.addWidget(self.task_list, 1)
            layout.addWidget(self.description, 2)
            layout.addWidget(self.result)
            layout.addLayout(buttons)
            self.timer = QtCore.QTimer(self)
            self.timer.setInterval(200)
            self.timer.timeout.connect(self.tick)
            self.timer.start()
            self.selection_changed(-1)

        def selected_task(self):
            row = self.task_list.currentRow()
            return self.tasks[row] if 0 <= row < len(self.tasks) else None

        def selection_changed(self, row):
            task = self.selected_task()
            pending = bool(task and task.get("status") not in {"completed", "rejected"})
            self.complete.setEnabled(pending and self.future is None)
            self.reject_button.setEnabled(pending and self.future is None)
            if task:
                self.description.setPlainText(str(task.get("task", "")))
            else:
                self.description.clear()

        def resolve(self, status):
            task = self.selected_task()
            if self.future or not task or task.get("status") in {"completed", "rejected"}:
                return
            self.operation = "resolve"
            self.future = self.executor.submit(request, "human.task_resolve", {
                "task_id": task.get("task_id"), "status": status, "result": self.result.text(),
            })
            self.selection_changed(0)

        def update_list(self, tasks):
            if not isinstance(tasks, list) or not all(isinstance(item, dict) for item in tasks):
                raise ValueError("Invalid handoff list")
            if tasks == self.tasks:
                return
            selected = self.selected_task()
            selected_id = selected.get("task_id") if selected else None
            self.tasks = tasks
            self.task_list.blockSignals(True)
            self.task_list.clear()
            row = -1
            for i, task in enumerate(self.tasks):
                self.task_list.addItem(
                    f"{task.get('status', 'unknown')} · {str(task.get('target', 'human'))[:80]} · "
                    f"{str(task.get('task', ''))[:100].replace(chr(10), ' ')}")
                if task.get("task_id") == selected_id:
                    row = i
            self.task_list.blockSignals(False)
            self.task_list.setCurrentRow(row if row >= 0 else (0 if tasks else -1))
            self.selection_changed(0)

        def tick(self):
            if self.future and self.future.done():
                try:
                    result = self.future.result()
                    if self.operation == "list":
                        self.update_list(result)
                        self.status.setText(f"{len(self.tasks)} handoff(s)")
                    else:
                        self.status.setText("Handoff updated")
                        self.result.clear()
                        self.last_poll = 0
                except Exception:
                    self.status.setText("Unable to load or update handoffs. Check the daemon.")
                self.future = None
                self.selection_changed(0)
            if self.isVisible() and self.future is None and time.monotonic() - self.last_poll >= 2:
                self.operation = "list"
                self.last_poll = time.monotonic()
                self.future = self.executor.submit(request, "human.task_list")

        def shutdown(self):
            self.timer.stop()
            self.close()
            self.executor.shutdown(wait=False, cancel_futures=True)

    class Tray(QtCore.QObject):
        def __init__(self, app):
            super().__init__()
            self.app = app
            self.status: dict[str, Any] = {"state": "offline", "running": False}
            self.last_state = "offline"
            self.last_view_counter = None
            self.open_on_status = False
            self.last_task_count = 0
            self.last_approval_id = None
            self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cu-tray")
            self.poll: Future | None = None
            self.last_poll = 0.0
            self.pending: Future | None = None
            self.pending_method = ""
            self.viewer: Viewer | None = None
            self.workspace_adapter = detect_workspace_adapter()
            self.workspace_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cu-workspace")
            self.workspace_future: Future | None = None
            self.workspace_operation = ""
            self.workspace_next = None
            self.shortcut_listener = None
            self.shortcut_notifier = None
            self.workspace_timer = QtCore.QTimer(self)
            self.workspace_timer.setInterval(10)
            self.workspace_timer.timeout.connect(self.tick_workspace)
            self.last_workspace_poll = 0.0
            self.task_dialog: TaskDialog | None = None
            self.tray = QtWidgets.QSystemTrayIcon(icon("offline"), self)
            self.menu = QtWidgets.QMenu()
            self.tray.setContextMenu(self.menu)
            self.header = self.menu.addAction("ComputerUser — connecting…")
            self.header.setEnabled(False)
            self.menu.addSeparator()
            self.start = self.add("Start AI workspace", "human.start")
            self.stop = self.add("Stop AI workspace", "human.stop", confirm=True)
            self.view = self.menu.addAction("View AI workspace")
            self.view.triggered.connect(self.open_viewer)
            self.preview = self.menu.addAction("Open windowed preview")
            self.preview.triggered.connect(self.open_windowed_preview)
            self.menu.addSeparator()
            self.enable = self.add("Grant agent access", "human.enable_agent", confirm=True)
            self.pause = self.add("Pause agent", "human.pause")
            self.resume = self.add("Resume agent", "human.resume")
            self.takeover = self.add("Take control", "human.takeover")
            self.launch_menu = self.menu.addMenu("Launch app (takeover)")
            self.launch_apps = ()
            self.finish = self.add("Finish takeover", "human.finish_takeover")
            self.revoke = self.add("Revoke agent access", "human.revoke")
            self.menu.addSeparator()
            self.approval = self.menu.addAction("Review agent approval…")
            self.approval.triggered.connect(self.review_approval)
            self.handoffs = self.menu.addAction("Agent handoffs…")
            self.handoffs.triggered.connect(self.open_tasks)
            self.connection = self.menu.addAction("MCP connection instructions…")
            self.connection.triggered.connect(self.instructions)
            self.quit = self.menu.addAction("Quit tray (workspace stays running)")
            self.quit.triggered.connect(self.quit_tray)
            self.tray.activated.connect(self.activated)
            self.render()
            self.tray.show()
            self.timer = QtCore.QTimer(self)
            self.timer.setInterval(150)
            self.timer.timeout.connect(self.tick)
            self.timer.start()

        def install_shortcut_listener(self, directory=None):
            from .tray_shortcut import ShortcutListener
            self.shortcut_listener = ShortcutListener(directory)
            self.shortcut_notifier = QtCore.QSocketNotifier(
                self.shortcut_listener.fileno(), QtCore.QSocketNotifier.Type.Read, self)
            self.shortcut_notifier.activated.connect(self.on_shortcut)

        def on_shortcut(self, *_):
            from .tray_shortcut import MESSAGE, OPEN_MESSAGE
            if self.shortcut_listener is None:
                return
            commands = self.shortcut_listener.drain_commands()
            if OPEN_MESSAGE in commands:
                # The launcher is idempotent: open, never toggle a visible viewer.
                # Any toggles arriving after the last open still take effect.
                self.request_open()
                commands = commands.rsplit(OPEN_MESSAGE, 1)[-1]
            if commands.count(MESSAGE) % 2:
                self.toggle_viewer()

        def request_open(self):
            if self.status.get("running"):
                self.open_viewer()
            else:
                self.open_on_status = True
                self.last_poll = 0.0

        def add(self, label, method, confirm=False):
            action = self.menu.addAction(label)
            action.triggered.connect(lambda _checked=False: self.action(method, confirm=confirm))
            return action

        def action(self, method, confirm=False, params=None):
            if self.pending is not None:
                return
            if confirm:
                title, prompt = {
                    "human.start": ("Start workspace", "Start a new isolated workspace?"),
                    "human.stop": ("Stop workspace", "Stop the AI workspace and its applications?"),
                    "human.enable_agent": ("Grant agent access", "Allow an authenticated local MCP agent to control the isolated workspace?"),
                }[method]
                if QtWidgets.QMessageBox.question(None, title, prompt) != QtWidgets.QMessageBox.StandardButton.Yes:
                    return
            self.pending_method = method
            self.pending = self.executor.submit(request, method, params)
            self.render()

        def notify(self, title, text, warning=False):
            kind = QtWidgets.QSystemTrayIcon.MessageIcon.Warning if warning else QtWidgets.QSystemTrayIcon.MessageIcon.Information
            self.tray.showMessage(title, text, kind, 5000)

        def instructions(self):
            QtWidgets.QMessageBox.information(None, "ComputerUser — MCP",
                "Start the isolated workspace and grant agent access in this menu. "
                "Granting access creates a private local capability; the tray never displays its value.\n\n"
                "Configure an MCP-compatible local client to launch the ComputerUser MCP stdio server "
                "(python3 -m computeruser.mcp). Refer to the project's README for the full setup.\n\n"
                "Revoke access from this menu at any time. The agent cannot grant itself access.")

        def ensure_viewer(self):
            if not self.status.get("running"):
                return False
            if self.viewer is None:
                self.viewer = Viewer(self)
            self.viewer.sync(self.status)
            return True

        def run_workspace(self, operation):
            if self.workspace_future is not None:
                # Coalesce user requests while a compositor IPC call is in progress.
                if operation != "poll":
                    self.workspace_next = (None if operation == self.workspace_next == "toggle" else operation)
                return
            self.workspace_operation = operation
            if operation in ("open", "toggle") and not self.viewer.workspace_visible:
                self.viewer.workspace_opening = True
            adapter = self.workspace_adapter
            job = {"open": adapter.open, "hide": adapter.hide,
                   "preview": adapter.hide, "poll": adapter.visible,
                   "toggle": adapter.toggle}[operation]
            self.workspace_future = self.workspace_executor.submit(job)
            self.workspace_timer.start()

        def open_viewer(self):
            if not self.ensure_viewer():
                return
            if self.workspace_adapter is None:
                self.viewer.set_workspace_mode(True)
                self.viewer.showFullScreen()
                self.viewer.raise_()
                self.viewer.activateWindow()
                return
            if not self.viewer.native_workspace:
                self.viewer.set_workspace_mode(True, native=True)
                self.viewer.show()
            self.run_workspace("open")

        def hide_workspace(self):
            if self.viewer is None:
                return
            if self.viewer.native_workspace:
                self.run_workspace("hide")
            else:
                self.viewer.hide()

        def open_windowed_preview(self):
            if not self.ensure_viewer():
                return
            if self.viewer.native_workspace:
                self.run_workspace("preview")
                return
            self.show_preview()

        def show_preview(self):
            self.viewer.set_workspace_mode(False)
            self.viewer.showNormal()
            self.viewer.raise_()
            self.viewer.activateWindow()

        def tick_workspace(self):
            if self.workspace_future is not None and self.workspace_future.done():
                future, operation = self.workspace_future, self.workspace_operation
                self.workspace_future = None
                self.workspace_timer.stop()
                self.viewer.workspace_opening = False
                try:
                    visible = future.result()
                    self.viewer.set_workspace_visible(bool(visible))
                    if operation == "preview":
                        self.show_preview()
                    elif visible and operation in ("open", "toggle") and self.workspace_adapter.lua is False:
                        self.viewer.showFullScreen()
                except Exception:
                    if operation == "open":
                        # Unmap the native viewer before remapping as a regular fullscreen window.
                        self.workspace_adapter = None
                        self.workspace_next = None
                        self.viewer.set_workspace_mode(True)
                        self.viewer.showFullScreen()
                        self.notify("ComputerUser", "Special workspace unavailable. Using fullscreen preview.", warning=True)
                    elif operation != "poll":
                        self.notify("ComputerUser", "Cannot hide special workspace. Focus its monitor and try again.", warning=True)
                    else:
                        self.viewer.set_workspace_visible(False)
                queued, self.workspace_next = self.workspace_next, None
                if queued and self.viewer.native_workspace and self.workspace_adapter:
                    self.run_workspace(queued)
            if (self.workspace_adapter is not None and self.viewer is not None
                    and self.viewer.native_workspace and self.workspace_future is None
                    and time.monotonic() - self.last_workspace_poll >= .6):
                self.last_workspace_poll = time.monotonic()
                self.run_workspace("poll")

        def review_approval(self):
            approval = self.status.get("approval")
            if not isinstance(approval, dict) or approval.get("status") != "pending":
                return
            dialog = QtWidgets.QMessageBox()
            dialog.setWindowTitle("ComputerUser — approval required")
            dialog.setTextFormat(Qt.TextFormat.PlainText)
            dialog.setText("Allow this proposed action?\n\n" + str(approval.get("action", "")))
            dialog.setInformativeText("The agent remains paused until you explicitly resume it.")
            dialog.setStandardButtons(QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No)
            dialog.setDefaultButton(QtWidgets.QMessageBox.StandardButton.No)
            answer = dialog.exec()
            self.action("human.approval_resolve", params={"approval_id": approval.get("approval_id"), "decision": "approved" if answer == QtWidgets.QMessageBox.StandardButton.Yes else "rejected"})

        def open_tasks(self):
            if self.task_dialog is None:
                self.task_dialog = TaskDialog()
            self.task_dialog.show()
            self.task_dialog.raise_()
            self.task_dialog.activateWindow()

        def toggle_viewer(self):
            if self.viewer is not None and self.viewer.native_workspace:
                if self.status.get("running"):
                    self.run_workspace("toggle")
                elif self.viewer.workspace_visible:
                    self.hide_workspace()
            elif self.viewer is not None and self.viewer.isVisible():
                self.viewer.hide()
            else:
                self.open_viewer()

        def quit_tray(self):
            # A parentless modal could be hidden behind the compositor's special
            # workspace. This explicit action closes only the tray, not the daemon.
            # Hide the icon immediately, then exit after the menu callback returns.
            self.tray.hide()
            QtCore.QTimer.singleShot(0, self.app.quit)

        def activated(self, reason):
            if reason == QtWidgets.QSystemTrayIcon.ActivationReason.DoubleClick:
                self.open_viewer()

        def render(self):
            state = self.status.get("state", "offline")
            running = bool(self.status.get("running"))
            enabled = bool(self.status.get("agent_enabled"))
            available = state != "offline" and self.pending is None
            label = _status_label(self.status)
            if self.pending:
                label += " · working…"
            self.tray.setIcon(icon(state))
            self.tray.setToolTip("ComputerUser — " + label)
            self.header.setText(label)
            self.start.setEnabled(available and not running)
            self.stop.setEnabled(available and running)
            self.view.setEnabled(running)
            self.preview.setEnabled(running)
            self.enable.setEnabled(available and running and not enabled and state != "takeover")
            self.pause.setEnabled(available and enabled and state in {"active", "ready"})
            approval = self.status.get("approval")
            pending_approval = isinstance(approval, dict) and approval.get("status") == "pending"
            self.approval.setEnabled(available and pending_approval)
            self.resume.setEnabled(available and enabled and state == "paused" and not pending_approval)
            self.takeover.setEnabled(available and running and state != "takeover")
            app_names = self.status.get("available_apps", [])
            allowed = ("browser", "firefox", "chromium", "editor", "calculator", "files")
            apps = tuple(name for name in allowed if isinstance(app_names, list) and name in app_names)
            if apps != self.launch_apps:
                self.launch_menu.clear()
                for name in apps:
                    app_action = self.launch_menu.addAction(name.capitalize())
                    app_action.triggered.connect(lambda _checked=False, app=name: self.action("human.launch", params={"app": app}))
                self.launch_apps = apps
            self.launch_menu.setEnabled(available and running and state == "takeover" and bool(apps))
            self.finish.setEnabled(available and running and state == "takeover")
            # Revoke while an action is pending is not queued behind an uncertain state change.
            # A global stop can still be issued independently via the CLI.
            self.revoke.setEnabled(available and enabled)
            count = self.status.get("task_queue_count", 0)
            self.handoffs.setText(f"Agent handoffs ({count})…" if isinstance(count, int) and count > 0 else "Agent handoffs…")
            self.handoffs.setEnabled(state != "offline")
            if self.viewer:
                self.viewer.sync(self.status)

        def tick(self):
            self.tick_workspace()
            if self.poll is not None and self.poll.done():
                try:
                    result = self.poll.result()
                    if not isinstance(result, dict):
                        raise ValueError("Invalid status")
                    self.status = result
                except Exception:
                    self.status = {"state": "offline", "running": False}
                self.poll = None
                state = self.status.get("state", "offline")
                if state == "takeover" and self.last_state != "takeover" and self.status.get("takeover_reason"):
                    self.notify("ComputerUser", "The agent needs human input. Open the AI workspace to continue.")
                self.last_state = state
                if self.open_on_status and state != "offline":
                    self.open_on_status = False
                    if self.status.get("running"):
                        self.open_viewer()
                    else:
                        self.notify("ComputerUser", "Start AI workspace from the tray first.")
                if state != "offline":
                    counter = self.status.get("viewer_toggle_count")
                    if isinstance(counter, int):
                        if self.last_view_counter is not None and counter > self.last_view_counter and (counter - self.last_view_counter) % 2:
                            self.toggle_viewer()
                        self.last_view_counter = counter
                    approval = self.status.get("approval")
                    if isinstance(approval, dict) and approval.get("status") == "pending" and approval.get("approval_id") != self.last_approval_id:
                        self.last_approval_id = approval.get("approval_id")
                        self.notify("ComputerUser", "The agent requests approval for a sensitive operation.")
                    count = self.status.get("task_queue_count", 0)
                    if isinstance(count, int):
                        if count > self.last_task_count:
                            self.notify("ComputerUser", "An agent has requested a handoff. Open Agent handoffs to review it.")
                        self.last_task_count = count
                self.render()
            if self.pending is not None and self.pending.done():
                method = self.pending_method
                try:
                    result = self.pending.result()
                    if isinstance(result, dict) and "state" in result and "running" in result:
                        if result.get("session_id") == self.status.get("session_id") and "viewer" not in result:
                            result = {**result, "viewer": self.status.get("viewer", {})}
                        self.status = result
                    if method == "human.enable_agent":
                        self.notify("ComputerUser", "Local agent access granted.")
                    elif method == "human.revoke":
                        self.notify("ComputerUser", "Agent access revoked.")
                    elif method == "human.takeover":
                        # Poll before enabling input; only daemon status grants control.
                        self.open_viewer()
                except Exception:
                    self.notify("ComputerUser", "Action failed. Check service status with the CLI.", warning=True)
                self.pending = None
                self.last_poll = 0
                self.render()
            # Status polling is now independent of the event-driven shortcut.
            # Keep the older daemon-counter route for older CLI clients.
            interval = .35 if self.status.get("running") else 1.0
            if self.pending is None and self.poll is None and time.monotonic() - self.last_poll >= interval:
                self.last_poll = time.monotonic()
                self.poll = self.executor.submit(request, "human.status")

        def shutdown(self):
            self.timer.stop()
            self.workspace_timer.stop()
            if self.shortcut_notifier is not None:
                self.shortcut_notifier.setEnabled(False)
            if self.shortcut_listener is not None:
                self.shortcut_listener.close()
                self.shortcut_listener = None
            self.tray.hide()
            if self.workspace_adapter is not None:
                self.workspace_adapter.cancel()
            self.workspace_executor.shutdown(wait=False, cancel_futures=True)
            if self.viewer:
                self.viewer.shutdown()
            if self.task_dialog:
                self.task_dialog.shutdown()
            self.executor.shutdown(wait=False, cancel_futures=True)

    return Tray


def _apply_theme(app, QtGui, QtWidgets):
    app.setStyle("Fusion")
    palette = QtGui.QPalette()
    roles = QtGui.QPalette.ColorRole
    for name, color in {
        "Window": "#101721", "WindowText": "#d8e4f2", "Base": "#0b111a",
        "AlternateBase": "#151e2b", "ToolTipBase": "#162333", "ToolTipText": "#dbe9f5",
        "Text": "#d8e4f2", "Button": "#1b2838", "ButtonText": "#d8e4f2",
        "BrightText": "#ffffff", "Highlight": "#2569ad", "HighlightedText": "#ffffff",
        "PlaceholderText": "#6e8096", "Link": "#73b8ff",
    }.items():
        palette.setColor(getattr(roles, name), QtGui.QColor(color))
    app.setPalette(palette)
    app.setStyleSheet("""
        QMenu { background: #101721; color: #d7e3f2; border: 1px solid #293849; padding: 5px; }
        QMenu::item { padding: 5px 24px 5px 10px; border-radius: 5px; }
        QMenu::item:selected { background: #203954; color: #dceeff; }
        QMenu::item:disabled { color: #63758a; }
        QMenu::separator { height: 1px; background: #293849; margin: 3px 6px; }
        QToolTip { color: #dbe9f5; background: #172635; border: 1px solid #304762; padding: 4px; }
    """)


def _get_tray_lock():
    from .ipc import ensure_private_dir, runtime_dir
    directory = ensure_private_dir(runtime_dir())
    path = directory / "tray.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise OSError("Unsafe tray lock file")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _start_daemon_if_needed():
    """Start the background daemon once, not the agent authorization."""
    from .ipc import request, IPCError, default_socket_path
    try:
        request("human.status", timeout=1.5)
        return None
    except IPCError as exc:
        # Do not try another route around a permissions failure. The daemon's
        # exclusive lock also prevents racing another service instance.
        if default_socket_path().exists() and "Connection refused" not in str(exc):
            return None
    return subprocess.Popen([sys.executable, "-m", "computeruser.daemon"],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="ComputerUser tray")
    parser.add_argument("--show-workspace", action="store_true", help="Open the AI workspace from the application launcher")
    args = parser.parse_args(argv)
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        print(_FALLBACK, file=sys.stderr)
        return 2
    try:
        QtCore, QtGui, QtWidgets = _import_qt()
    except ImportError:
        print(_FALLBACK, file=sys.stderr)
        return 2
    from .ipc import request, RequestGroup
    app = QtWidgets.QApplication(["computeruser-tray"])
    app.setApplicationName("ComputerUser")
    app.setDesktopFileName("computeruser")
    app.setQuitOnLastWindowClosed(False)
    deadline = time.monotonic() + 12.0
    while not QtWidgets.QSystemTrayIcon.isSystemTrayAvailable() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.2)
    if not QtWidgets.QSystemTrayIcon.isSystemTrayAvailable():
        print("No system tray found.\n" + _FALLBACK, file=sys.stderr)
        return 2
    try:
        lock = _get_tray_lock()
    except BlockingIOError:
        # XDG autostart and a compositor startup hook may both launch the tray.
        if args.show_workspace:
            from .tray_shortcut import send_open
            try:
                if send_open():
                    return 0
            except (OSError, RuntimeError) as exc:
                print(f"Could not open running workspace: {exc}", file=sys.stderr)
            print("ComputerUser tray is running. Use View AI workspace in its menu.", file=sys.stderr)
        else:
            print("ComputerUser tray is already running.", file=sys.stderr)
        return 0
    except (OSError, RuntimeError) as exc:
        print(f"Cannot start ComputerUser tray: {exc}", file=sys.stderr)
        return 2
    try:
        _apply_theme(app, QtGui, QtWidgets)
        daemon_process = _start_daemon_if_needed()
        requests = RequestGroup()
        tray = _build_ui(QtCore, QtGui, QtWidgets, requests.request)(app)
        if args.show_workspace:
            tray.request_open()
        try:
            tray.install_shortcut_listener()
        except (OSError, RuntimeError) as exc:
            # Older daemon counter still works if the direct listener fails.
            print(f"Fast workspace shortcut unavailable: {exc}", file=sys.stderr)
        def close_tray():
            release = bool(tray.viewer and tray.viewer.controlling and tray.viewer.live_buttons)
            tray.shutdown()
            requests.close()
            if release:
                try:
                    request("human.release_pointer", timeout=.8)
                except Exception:
                    pass
        app.aboutToQuit.connect(close_tray)
        result = app.exec()
        # A detached daemon intentionally keeps the workspace running when tray exits.
        if daemon_process is not None:
            daemon_process.poll()
        return result
    finally:
        os.close(lock)


if __name__ == "__main__":
    raise SystemExit(main())
