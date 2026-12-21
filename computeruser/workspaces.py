"""Host-side workspace presentation adapters (local human UI only).

Never send agent input here: the actual computer-use environment stays on the
private virtual display. Hyprland commands target only our own mapped viewer.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import threading

WORKSPACE = 'special:computeruser'
TITLE = 'ComputerUser Workspace'


class WorkspaceError(RuntimeError):
    pass


class HyprlandWorkspace:
    def __init__(self, executable: str = 'hyprctl', *, runner=subprocess.run, pid=None):
        self.executable = executable
        self.runner = runner
        self.pid = os.getpid() if pid is None else pid
        self.address = None
        self.fullscreen_address = None
        self.lua = None
        self.cancelled = threading.Event()

    def cancel(self):
        self.cancelled.set()

    def _run(self, *args):
        if self.cancelled.is_set():
            raise WorkspaceError("Workspace viewer is closing")
        try:
            result = self.runner([self.executable, *args], capture_output=True, text=True, timeout=1.5, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise WorkspaceError('Hyprland IPC unavailable') from exc
        if result.returncode:
            raise WorkspaceError('Hyprland rejected workspace request')
        return result.stdout.strip()

    def _json(self, name):
        try:
            return json.loads(self._run('-j', name))
        except (ValueError, TypeError) as exc:
            raise WorkspaceError('Invalid Hyprland IPC response') from exc

    def _detect_lua(self):
        if self.lua is None:
            info = self._json('version')
            value = str(info.get('tag') or info.get('version') or '') if isinstance(info, dict) else ''
            match = re.search(r'(\d+)\.(\d+)', value)
            # Current API in Hyprland 0.57+. Older versions may accept classic dispatchers.
            self.lua = bool(match and tuple(map(int, match.groups())) >= (0, 57))
        return self.lua

    def _dispatch(self, lua, legacy):
        response = self._run('dispatch', lua) if self._detect_lua() else self._run('dispatch', *legacy)
        if response.lower() != 'ok':
            raise WorkspaceError('Hyprland did not confirm the workspace dispatch')

    @staticmethod
    def _workspace(client):
        item = client.get('workspace', {})
        return item.get('name') if isinstance(item, dict) else None

    def _own(self, client):
        return (client.get('pid') == self.pid and client.get('title') == TITLE
                and re.fullmatch(r'0x[0-9a-fA-F]+', str(client.get('address', ''))) is not None)

    def _clients(self):
        data = self._json('clients')
        if not isinstance(data, list): raise WorkspaceError('Invalid Hyprland client list')
        return [c for c in data if isinstance(c, dict)]

    def _find(self, *, wait=False):
        deadline = time.monotonic() + (1.7 if wait else 0)
        while True:
            clients = self._clients()
            ours = [c for c in clients if self._own(c)]
            if len(ours) == 1:
                own = ours[0]
                if any(self._workspace(c) == WORKSPACE and c.get('address') != own['address'] for c in clients):
                    raise WorkspaceError('The ComputerUser special workspace contains another window')
                self.address = own['address']
                return own
            if len(ours) > 1:
                raise WorkspaceError('More than one ComputerUser workspace viewer is mapped')
            if time.monotonic() >= deadline:
                raise WorkspaceError('ComputerUser viewer is not mapped in Hyprland')
            time.sleep(.035)

    def _monitors(self):
        data = self._json('monitors')
        if not isinstance(data, list): raise WorkspaceError('Invalid Hyprland monitor list')
        return [m for m in data if isinstance(m, dict)]

    @staticmethod
    def _shows(m):
        special = m.get('specialWorkspace', {})
        return isinstance(special, dict) and special.get('name') in (WORKSPACE, 'computeruser')

    def visible(self):
        return any(self._shows(m) for m in self._monitors())

    def _toggle(self):
        self._dispatch('hl.dsp.workspace.toggle_special("computeruser")', ('togglespecialworkspace', 'computeruser'))

    def _ensure_fullscreen(self, own):
        address = own['address']
        # A normal reopen of the same workspace must not restart a fullscreen
        # animation. Prefer the actual compositor state when it is available.
        state = own.get('fullscreen')
        already_fullscreen = bool(state & 2) if type(state) is int else self.fullscreen_address == address
        if already_fullscreen:
            self.fullscreen_address = address
            return
        if self._detect_lua():
            self._dispatch(f'hl.dsp.window.fullscreen({{window="address:{address}", action="set", mode="fullscreen", layout_aware=false}})', ())
            self.fullscreen_address = address
        # Legacy versions use the Qt fullscreen flag/window rules for sizing.

    def _open(self, own, monitors=None):
        address = own['address']
        if self._workspace(own) != WORKSPACE:
            self._dispatch(f'hl.dsp.window.move({{window="address:{address}", workspace="{WORKSPACE}", follow=false}})',
                           ('movetoworkspacesilent', f'{WORKSPACE},address:{address}'))
            own = self._find(wait=True)
            if self._workspace(own) != WORKSPACE:
                raise WorkspaceError('Viewer did not enter the special workspace')
            self.fullscreen_address = None
            monitors = None  # The move may have changed compositor state.
        if monitors is None:
            monitors = self._monitors()
        already_visible = any(self._shows(m) for m in monitors)
        if not already_visible:
            self._toggle()
        self._ensure_fullscreen(own)
        if not already_visible and not self.visible():
            raise WorkspaceError('ComputerUser special workspace did not become visible')
        return True

    def open(self):
        return self._open(self._find(wait=True))

    def toggle(self):
        # One client validation and one monitor query handle both directions.
        # Avoid querying visibility twice and reapplying fullscreen on every key.
        own = self._find()
        monitors = self._monitors()
        if any(self._shows(m) for m in monitors):
            return self._hide(own, monitors)
        return self._open(own, monitors)

    def _hide(self, own, monitors):
        if self._workspace(own) != WORKSPACE:
            return False
        shown = next((m for m in monitors if self._shows(m)), None)
        if shown is None:
            return False
        if not shown.get('focused') and any(m.get('focused') for m in monitors):
            raise WorkspaceError('Focus the monitor showing the AI workspace before hiding it')
        self._toggle()
        if self.visible():
            raise WorkspaceError('ComputerUser special workspace is still visible')
        return False

    def hide(self):
        # Only toggle if our own mapped window is still on the named workspace.
        return self._hide(self._find(), self._monitors())


def detect_workspace_adapter():
    if os.environ.get('QT_QPA_PLATFORM') in ('offscreen', 'minimal'):
        return None
    if os.environ.get('COMPUTERUSER_NATIVE_WORKSPACE') == '0':
        return None
    desktop = os.environ.get('XDG_CURRENT_DESKTOP', '').lower()
    executable = shutil.which('hyprctl')
    if executable and (os.environ.get('HYPRLAND_INSTANCE_SIGNATURE') or 'hyprland' in desktop):
        return HyprlandWorkspace(executable)
    return None
