#!/usr/bin/env python3
"""Opt-in per-user installation of wrappers, systemd service and tray autostart.

Does not install packages or enable AI access. Only the explicit
--hyprland-autostart and --hyprland-workspace options edit the compositor configuration.
"""
from __future__ import annotations
import argparse
import json
import re
import stat
import tempfile
import os
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON = Path('/usr/bin/python3') if Path('/usr/bin/python3').is_file() else Path(sys.executable).absolute()


def systemd_quote(value: str) -> str:
    if '\n' in value or '\r' in value:
        raise ValueError('Paths cannot contain line breaks')
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%') + '"'


def desktop_exec_quote(value: str) -> str:
    if '\n' in value or '\r' in value:
        raise ValueError('Paths cannot contain line breaks')
    return '"' + value.replace('\\', '\\\\\\\\').replace('"', '\\"').replace('`', '\\`').replace('$', '\\$').replace('%', '%%') + '"'


def write(path: Path, content: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() or path.is_symlink():
        if path.is_symlink() or not path.is_file() or path.read_text() != content:
            raise FileExistsError(f'Refusing to overwrite existing file: {path}')
        return
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, mode)
    with os.fdopen(fd, 'w') as stream:
        stream.write(content)
    print(f'Created {path}')



def install_service(path: Path, wrapper: Path) -> None:
    # ExecStart accepts quoted executable paths. WorkingDirectory= does not
    # interpret the same quotes, so the wrapper handles cd itself.
    legacy = f"""[Unit]
Description=ComputerUser local AI desktop bridge

[Service]
Type=simple
WorkingDirectory={systemd_quote(str(ROOT))}
ExecStart={systemd_quote(str(PYTHON))} -m computeruser.daemon
Restart=on-failure
RestartSec=2
UMask=0077

[Install]
WantedBy=default.target
"""
    current = f"""[Unit]
Description=ComputerUser local AI desktop bridge

[Service]
Type=simple
ExecStart={systemd_quote(str(wrapper))}
Restart=on-failure
RestartSec=2
UMask=0077

[Install]
WantedBy=default.target
"""
    if not path.exists() or path.is_symlink():
        write(path, current)
        return
    if not path.is_file():
        raise OSError(f'Unexpected service path: {path}')
    previous = path.read_text(encoding='utf-8')
    if previous == current:
        return
    if previous != legacy:
        raise FileExistsError(f'Refusing to overwrite customized service: {path}')
    backup = path.with_name(path.name + '.computeruser.bak')
    write(backup, previous, stat.S_IMODE(path.stat().st_mode))
    fd, name = tempfile.mkstemp(prefix='.computeruser-', dir=path.parent)
    staged = Path(name)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(current)
        os.chmod(staged, stat.S_IMODE(path.stat().st_mode))
        if path.is_symlink() or path.read_text(encoding='utf-8') != previous:
            raise OSError('Service changed during migration; aborting')
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)
    print(f'Repaired legacy service: {path}; backup: {backup}')


def add_hyprland_block(config: Path, wrapper: Path, *, workspace: bool = False) -> None:
    """Append a narrowly scoped, backed-up opt-in configuration block."""
    lua = config / 'hypr/hyprland.lua'
    classic = config / 'hypr/hyprland.conf'
    path = lua if lua.is_file() else classic
    if not path.is_file() or path.is_symlink():
        raise OSError('Hyprland config not found or is a symlink; use the provided manual snippet instead')
    is_lua = path == lua
    marker = '--' if is_lua else '#'
    label = 'workspace' if workspace else 'autostart'
    begin, end = f'{marker} >>> ComputerUser {label}', f'{marker} <<< ComputerUser {label}'
    original = path.read_text(encoding='utf-8')
    if begin in original:
        if end not in original:
            raise OSError(f'Incomplete ComputerUser block in {path}; inspect it before proceeding')
        print(f'ComputerUser {label} is already configured in {path}')
        return
    if is_lua and re.search(r'^return(?:\s|$)', original, re.MULTILINE):
        raise OSError('Lua configuration has a top-level return; insert the provided snippet manually')
    command = shlex.quote(str(wrapper))
    if workspace:
        # The tray also moves the window via IPC. This rule prevents it from
        # briefly appearing on the user's normal workspace when first mapped.
        if is_lua:
            statement = (
                'hl.window_rule({name="computeruser-workspace", match={class="^(computeruser|computeruser-tray|ComputerUser)$", title="^ComputerUser Workspace$"}, '
                'workspace="special:computeruser silent", fullscreen=true, border_size=0, rounding=0})\n'
                'hl.workspace_rule({workspace="special:computeruser", gaps_in=0, gaps_out=0, border_size=0, decorate=false})\n'
                'hl.bind("SUPER + SHIFT + A", hl.dsp.exec_cmd(' + json.dumps(command + ' viewer-toggle', ensure_ascii=False) + '))'
            )
        else:
            statement = (
                'windowrulev2 = workspace special:computeruser silent,class:^(computeruser|computeruser-tray|ComputerUser)$,title:^(ComputerUser Workspace)$\n'
                'windowrulev2 = fullscreen,class:^(computeruser|computeruser-tray|ComputerUser)$,title:^(ComputerUser Workspace)$\n'
                'workspace = special:computeruser,gapsin:0,gapsout:0,bordersize:0,decorate:false\n'
                'bind = SUPER SHIFT, A, exec, ' + command + ' viewer-toggle'
            )
    else:
        statement = ('hl.on("hyprland.start", function()\n    hl.exec_cmd(' + json.dumps(command, ensure_ascii=False) + ')\nend)') if is_lua else ('exec-once = ' + command)
    updated = original.rstrip('\n') + '\n\n' + begin + '\n' + statement + '\n' + end + '\n'
    mode = stat.S_IMODE(path.stat().st_mode)
    backup = path.with_name(path.name + ('.computeruser-workspace.bak' if workspace else '.computeruser.bak'))
    # Never overwrite an earlier backup or an unexpected file.
    if not backup.exists():
        write(backup, original, mode)
    elif backup.is_symlink() or not backup.is_file():
        raise OSError(f'Unsafe backup path: {backup}')
    fd, name = tempfile.mkstemp(prefix='.computeruser-', dir=path.parent)
    staged = Path(name)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(updated)
        os.chmod(staged, mode)
        if path.is_symlink() or path.read_text(encoding='utf-8') != original:
            raise OSError('Hyprland config changed during installation; aborting')
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)
    print(f'Added {label} block to {path}; original backup: {backup}')

def add_hyprland_autostart(config: Path, wrapper: Path) -> None:
    add_hyprland_block(config, wrapper)

def install_application_launcher(data_home: Path, wrapper: Path) -> Path:
    path = data_home / "applications/computeruser.desktop"
    write(path, f"""[Desktop Entry]
Type=Application
Name=ComputerUser
Comment=Open the isolated AI workspace
Exec={desktop_exec_quote(str(wrapper))} --show-workspace
Icon=input-mouse
Terminal=false
Categories=Utility;
StartupNotify=false
StartupWMClass=ComputerUser
""")
    return path


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--enable', action='store_true', help='Enable and start the user daemon; tray starts at next login')
    p.add_argument('--autostart-tray', action='store_true', help='Create an XDG tray autostart entry (if supported by your session)')
    p.add_argument('--hyprland-autostart', action='store_true', help='Explicitly append a backed-up tray autostart hook to the existing Hyprland configuration')
    p.add_argument('--hyprland-workspace', action='store_true', help='Add the special workspace rules and Super+Shift+A shortcut to the existing Hyprland config')
    p.add_argument('--persistent-profile', action='store_true', help='Keep separate AI browser profiles across workspace restarts (opt-in)')
    a = p.parse_args()
    home = Path.home()
    config = Path(os.environ.get('XDG_CONFIG_HOME') or home / '.config')
    bin_dir = home / '.local/bin'
    data_home = Path(os.environ.get('XDG_DATA_HOME') or home / '.local/share')
    try:
        for name, module in {'computeruserctl':'cli', 'computeruser-daemon':'daemon', 'computeruser-mcp':'mcp', 'computeruser-tray':'tray'}.items():
            write(bin_dir / name, f'#!/bin/sh\ncd {shlex.quote(str(ROOT))} || exit 1\nexec {shlex.quote(str(PYTHON))} -m computeruser.{module} "$@"\n', 0o755)
        install_service(config / 'systemd/user/computeruser.service', bin_dir / 'computeruser-daemon')
        install_application_launcher(data_home, bin_dir / 'computeruser-tray')
        if a.persistent_profile:
            sys.path.insert(0, str(ROOT))
            from computeruser.profiles import enable_persistent_profile, profile_setting
            enable_persistent_profile(config)
            print(f'Persistent AI browser profile enabled: {profile_setting(config)}')
        if a.autostart_tray:
            write(config / 'autostart/computeruser-tray.desktop', f'''[Desktop Entry]\nType=Application\nName=ComputerUser\nComment=Local AI workspace controls\nExec={desktop_exec_quote(str(bin_dir / 'computeruser-tray'))}\nIcon=input-mouse\nTerminal=false\nX-GNOME-Autostart-enabled=true\n''')
        if a.hyprland_autostart:
            add_hyprland_autostart(config, bin_dir / 'computeruser-tray')
        if a.hyprland_workspace:
            add_hyprland_block(config, bin_dir / 'computeruserctl', workspace=True)
        if a.enable:
            subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True)
            subprocess.run(['systemctl', '--user', 'enable', '--now', 'computeruser.service'], check=True)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f'Installation stopped: {exc}', file=sys.stderr)
        return 1
    print('Installation files created. No agent has been authorized. Ensure ~/.local/bin is on PATH.')
    print('Start the daemon with systemctl --user start computeruser.service; then launch computeruser-tray.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
