"""Offscreen layout smoke test (requires optional Qt, uses no real desktop)."""
import os
import unittest
from unittest.mock import patch
from computeruser.tray import _import_qt, _build_ui, _apply_theme, _start_daemon_if_needed
from computeruser.ipc import IPCError


class TrayStartupTests(unittest.TestCase):
    def test_existing_daemon_not_started_twice(self):
        with patch('computeruser.ipc.request', return_value={'running': True}), patch('computeruser.tray.subprocess.Popen') as popen:
            self.assertIsNone(_start_daemon_if_needed())
            popen.assert_not_called()
    def test_missing_daemon_starts_without_grant(self):
        from pathlib import Path
        with patch('computeruser.ipc.request', side_effect=IPCError('No such file')), patch('computeruser.ipc.default_socket_path', return_value=Path('/nonexistent/compuser-test.sock')), patch('computeruser.tray.subprocess.Popen') as popen:
            _start_daemon_if_needed()
            self.assertEqual(popen.call_args.args[0][-2:], ['-m', 'computeruser.daemon'])


class QtLayoutTests(unittest.TestCase):
    def test_shortcut_wakes_tray_without_status_polling(self):
        import time
        import tempfile
        from pathlib import Path
        from computeruser.tray_shortcut import send_toggle
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        if os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            self.skipTest("Test needs QT_QPA_PLATFORM=offscreen")
        try:
            C, G, W = _import_qt()
        except ImportError:
            self.skipTest("Optional Qt bindings not installed")
        app = W.QApplication.instance() or W.QApplication([])
        status = {"running": True, "agent_enabled": True, "state": "active"}
        tray = _build_ui(C, G, W, lambda *a, **k: status)(app)
        tray.timer.stop()
        tray.status = status
        try:
            with tempfile.TemporaryDirectory() as folder:
                directory = Path(folder)
                tray.install_shortcut_listener(directory)
                self.assertTrue(send_toggle(directory))
                deadline = time.monotonic() + 1
                while tray.viewer is None and time.monotonic() < deadline:
                    app.processEvents()
                    time.sleep(.005)
                self.assertIsNotNone(tray.viewer)
                self.assertTrue(tray.viewer.isVisible())
                tray.viewer.timer.stop()
                self.assertIsNone(tray.poll)  # No daemon counter/status tick needed.
                self.assertTrue(send_toggle(directory))
                deadline = time.monotonic() + 1
                while tray.viewer.isVisible() and time.monotonic() < deadline:
                    app.processEvents()
                    time.sleep(.005)
                self.assertFalse(tray.viewer.isVisible())
                from computeruser.tray_shortcut import send_open
                self.assertTrue(send_open(directory))
                app.processEvents()
                self.assertTrue(tray.viewer.isVisible())
                self.assertTrue(send_open(directory))
                app.processEvents()
                self.assertTrue(tray.viewer.isVisible())  # Launcher does not toggle off.
                with patch.object(C.QTimer, "singleShot") as scheduled, patch.object(W.QMessageBox, "question") as question:
                    tray.quit_tray()
                    scheduled.assert_called_once()
                    question.assert_not_called()
                    self.assertFalse(tray.tray.isVisible())
        finally:
            tray.shutdown()

    def test_compact_viewer(self):
        # Never instantiate a graphical app on the real host in a test.
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        if os.environ.get('QT_QPA_PLATFORM') != 'offscreen':
            self.skipTest('Test needs QT_QPA_PLATFORM=offscreen')
        try:
            C, G, W = _import_qt()
        except ImportError:
            self.skipTest('Optional Qt bindings not installed')
        app = W.QApplication.instance() or W.QApplication([])
        _apply_theme(app, G, W)
        status = {'running':True, 'agent_enabled':True, 'state':'active', 'desktop':{'cursor':[700,360]}, 'session_id':'demo', 'available_apps':['browser']}
        tray = _build_ui(C,G,W,lambda *a, **k:status)(app)
        tray.timer.stop()
        try:
            tray.status = status
            tray.render()
            tray.open_windowed_preview()
            viewer = tray.viewer
            viewer.timer.stop()
            viewer.resize(1000, 661)
            viewer.canvas.pixmap = G.QPixmap(1280, 800)
            viewer.canvas.pixmap.fill(G.QColor('#152335'))
            viewer.canvas.set_cursor([700, 360], [], 'demo')
            app.processEvents()
            self.assertEqual(viewer.canvas.height(), viewer.height() - 36)
            self.assertEqual(viewer.canvas.width(), viewer.width())
            self.assertFalse(viewer.grab().isNull())
            self.assertIsNotNone(viewer.canvas.cursor_frame.position)
            tray.open_viewer()
            app.processEvents()
            self.assertTrue(viewer.isFullScreen())
            self.assertEqual(viewer.canvas.height(), viewer.height())
            self.assertEqual(viewer.canvas.width(), viewer.width())
            self.assertFalse(viewer.toolbar.isVisible())
            self.assertTrue(viewer.reveal_tab.isVisible())
            viewer.reveal_controls()
            app.processEvents()
            self.assertTrue(viewer.toolbar.isVisible())
            self.assertEqual(viewer.canvas.height(), viewer.height())
            viewer.hide_controls(force=True)
            self.assertTrue(viewer.reveal_tab.isVisible())
            viewer.set_workspace_mode(True, native=True)
            viewer.show()
            app.processEvents()
            self.assertFalse(viewer.visible_to_user())
            viewer.set_workspace_visible(True)
            self.assertTrue(viewer.visible_to_user())
            viewer.set_workspace_visible(False)
            self.assertFalse(viewer.visible_to_user())
            tray.show_preview()
            app.processEvents()
            self.assertEqual(viewer.canvas.height(), viewer.height() - 36)
        finally:
            tray.shutdown()


if __name__ == '__main__': unittest.main()
