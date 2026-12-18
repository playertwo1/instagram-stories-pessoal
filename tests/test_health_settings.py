import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from stories_app import health
from stories_app import settings_store as ss


def _svc(tmp: Path, *, which=None, runner=None, vault=None, schedule=None, login=None, stories_module=None):
    vault = {} if vault is None else vault
    return health.HealthService(
        env_path=tmp / '.env', video_dir=tmp / 'cache', state_dir=tmp / 'state',
        session_path=tmp / 'state' / 'session.json', db_path=tmp / 'state' / 'db.sqlite3',
        stories_module=stories_module, which=which or (lambda t: f'/bin/{t}'),
        runner=runner or (lambda *a, **k: subprocess.CompletedProcess(a, 0, 'ffmpeg version 9\n', '')),
        password_get=lambda s, u: vault.get((s, u)),
        password_set=lambda s, u, p: vault.__setitem__((s, u), p),
        schedule_inspector=schedule or (lambda: {'supported': True, 'exists': True, 'enabled': True, 'last_result': 0}),
        login_fn=login,
    )


class SettingsStoreTests(unittest.TestCase):
    def test_validate_rejects_bad_values(self):
        err = ss.validate({'IG_USERNAME': 'SEU_USUARIO', 'POST_TIME': '25:00', 'TIMEZONE': 'Marte/Olimpo',
                           'DRIVE_ENABLED': 'true', 'DRIVE_REMOTE': 'gdrive:'})
        self.assertEqual(set(err), {'IG_USERNAME', 'POST_TIME', 'TIMEZONE', 'DRIVE_REMOTE'})

    def test_drive_remote_ignored_when_drive_off(self):
        ok = {'IG_USERNAME': '@conta.demo', 'POST_TIME': '09:00', 'TIMEZONE': 'America/Sao_Paulo',
              'DRIVE_ENABLED': 'false', 'DRIVE_REMOTE': ''}
        self.assertEqual(ss.validate(ok), {})
        self.assertEqual(ss.normalize(ok)['IG_USERNAME'], 'conta.demo')

    def test_save_preserves_comments_and_unknown_keys(self):
        with tempfile.TemporaryDirectory() as d:
            env = Path(d) / '.env'
            env.write_text('# meu comentário\nOUTRA=1\nPOST_TIME=08:00\n', encoding='utf-8')
            ss.save_settings(env, {'IG_USERNAME': 'conta_demo', 'POST_TIME': '10:30', 'TIMEZONE': 'America/Sao_Paulo',
                                   'DRIVE_ENABLED': 'true', 'DRIVE_REMOTE': 'gdrive:Pasta/X'})
            text = env.read_text(encoding='utf-8')
            self.assertIn('# meu comentário', text)
            self.assertIn('OUTRA=1', text)
            self.assertIn('POST_TIME=10:30', text)
            self.assertNotIn('08:00', text)
            self.assertEqual(ss.read_settings(env)['IG_USERNAME'], 'conta_demo')
            self.assertEqual([p.name for p in Path(d).iterdir() if p.name != '.env'], [])

    def test_save_invalid_does_not_touch_file(self):
        with tempfile.TemporaryDirectory() as d:
            env = Path(d) / '.env'
            env.write_text('POST_TIME=08:00\n', encoding='utf-8')
            with self.assertRaises(ValueError):
                ss.save_settings(env, {'IG_USERNAME': '', 'POST_TIME': '08:00'})
            self.assertEqual(env.read_text(encoding='utf-8'), 'POST_TIME=08:00\n')

    def test_password_goes_to_vault_never_env(self):
        with tempfile.TemporaryDirectory() as d:
            vault = {}
            svc = _svc(Path(d), vault=vault)
            svc.save({'IG_USERNAME': 'conta_demo', 'POST_TIME': '09:00', 'TIMEZONE': 'America/Sao_Paulo',
                      'DRIVE_ENABLED': 'false', 'DRIVE_REMOTE': ''})
            self.assertFalse(svc.has_password())
            svc.save_password('senha-ficticia-123')
            self.assertTrue(svc.has_password())
            self.assertNotIn('senha-ficticia-123', (Path(d) / '.env').read_text(encoding='utf-8'))
            with self.assertRaises(ValueError):
                svc.save_password('')


class HealthTests(unittest.TestCase):
    def _configured(self, tmp: Path, **kw):
        svc = _svc(tmp, **kw)
        svc.save({'IG_USERNAME': 'conta_demo', 'POST_TIME': '09:00', 'TIMEZONE': 'America/Sao_Paulo',
                  'DRIVE_ENABLED': 'true', 'DRIVE_REMOTE': 'gdrive:Pasta/Entrada'})
        return svc

    def test_empty_install_says_what_to_redo(self):
        with tempfile.TemporaryDirectory() as d:
            res = {r.id: r for r in _svc(Path(d)).offline()}
            self.assertEqual(res['env'].status, health.FAIL)
            self.assertEqual(res['ig_username'].status, health.FAIL)
            self.assertEqual(res['ig_username'].tab, 'config')
            level, text = health.summarize(list(res.values()))
            self.assertEqual(level, health.FAIL)
            self.assertIn('Precisa refazer', text)

    def test_fully_configured_is_ok_or_warn_only(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            svc = self._configured(tmp, vault={('InstagramStoriesPessoal', 'conta_demo'): 'x'})
            (tmp / 'cache').mkdir()
            (tmp / 'cache' / 'a.mp4').write_bytes(b'x')
            (tmp / 'state').mkdir(exist_ok=True)
            (tmp / 'state' / 'session.json').write_text('{}', encoding='utf-8')
            res = svc.offline()
            fails = [r for r in res if r.status == health.FAIL]
            self.assertEqual(fails, [], fails)

    def test_missing_binary_and_task_are_failures_with_fix(self):
        with tempfile.TemporaryDirectory() as d:
            svc = self._configured(Path(d), which=lambda t: None if t == 'rclone' else f'/bin/{t}',
                                   schedule=lambda: {'supported': True, 'exists': False})
            res = {r.id: r for r in svc.offline()}
            self.assertEqual(res['bin_rclone'].status, health.FAIL)
            self.assertIn('Instalar', res['bin_rclone'].fix)
            self.assertEqual(res['bin_rclone'].action, 'install:rclone')
            self.assertEqual(res['schedule'].status, health.FAIL)
            self.assertEqual(res['schedule'].action, 'register_task')
            self.assertIn('Ativar agendamento', res['schedule'].fix)
            self.assertNotIn('register_task.ps1', res['schedule'].fix)

    def test_drive_off_makes_rclone_optional(self):
        with tempfile.TemporaryDirectory() as d:
            svc = _svc(Path(d), which=lambda t: None if t == 'rclone' else f'/bin/{t}')
            svc.save({'IG_USERNAME': 'conta_demo', 'DRIVE_ENABLED': 'false'})
            self.assertEqual({r.id: r for r in svc.offline()}['bin_rclone'].status, health.SKIP)

    def test_active_drive_listing_success_empty_and_error(self):
        with tempfile.TemporaryDirectory() as d:
            def runner_factory(stdout, code=0, stderr=''):
                return lambda cmd, **k: subprocess.CompletedProcess(cmd, code, stdout if cmd[0] == 'rclone' else 'ok\n', stderr)
            for out, code, err, expected in (('a.mp4\nb.mp4\n', 0, '', health.OK), ('', 0, '', health.WARN),
                                             ('', 3, 'directory not found', health.FAIL)):
                svc = self._configured(Path(d), runner=runner_factory(out, code, err))
                r = {x.id: x for x in svc.active()}['drive_list']
                self.assertEqual(r.status, expected, (out, code))
            self.assertIn('Conectar Drive', r.fix)
            self.assertEqual(r.action, 'drive_auth')

    def test_active_never_runs_anything_but_read_commands(self):
        with tempfile.TemporaryDirectory() as d:
            seen = []
            def runner(cmd, **k):
                seen.append(cmd[:2])
                return subprocess.CompletedProcess(cmd, 0, 'x\n', '')
            self._configured(Path(d), runner=runner).active()
            self.assertTrue(seen)
            for cmd in seen:
                self.assertIn(cmd[0] if cmd[1] in ('-version', '-v') else tuple(cmd), [*('ffmpeg', 'ffprobe'), ('rclone', 'lsf')])

    def test_login_check_classifies_without_leaking_secrets(self):
        r = health.check_instagram_login(lambda: (_ for _ in ()).throw(RuntimeError('challenge_required password=abc123')))
        self.assertEqual(r.status, health.FAIL)
        self.assertNotIn('abc123', r.detail + r.fix)
        self.assertIn('app oficial', r.fix)
        self.assertEqual(health.check_instagram_login(lambda: object()).status, health.OK)

    def test_corrupt_db_is_reported(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            (tmp / 'state').mkdir()
            (tmp / 'state' / 'db.sqlite3').write_bytes(b'not a database' * 50)
            r = {x.id: x for x in _svc(tmp).offline()}['db']
            self.assertEqual(r.status, health.FAIL)


class SettingsUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_tabs_save_validate_and_diagnose(self):
        from unittest.mock import patch

        from PySide6.QtWidgets import QMessageBox

        from stories_app.ui.settings_tabs import ConfigTab, DiagnosticsTab
        with tempfile.TemporaryDirectory() as d:
            svc = _svc(Path(d))
            cfg, diag = ConfigTab(svc), DiagnosticsTab(svc)
            self.addCleanup(cfg.wait)
            self.addCleanup(diag.wait)
            cfg.wait()
            self.app.processEvents()
            cfg.ed_user.setText('conta_demo')
            cfg.ed_time.setText('99:99')
            cfg._save()
            self.assertIn('HH:MM', cfg.lbl_error.text())
            self.assertFalse((Path(d) / '.env').exists())
            cfg.ed_time.setText('07:45')
            cfg.chk_drive.setChecked(False)
            with patch.object(QMessageBox, 'information'):
                cfg._save()
                cfg.wait()
                self.app.processEvents()
            self.assertEqual(svc.settings()['POST_TIME'], '07:45')
            cfg.ed_pwd.setText('senha-ficticia')
            cfg._save_password()
            cfg.wait()
            self.app.processEvents()
            self.assertTrue(svc.has_password())
            self.assertEqual(cfg.ed_pwd.text(), '')
            levels = []
            diag.finished.connect(levels.append)
            diag.run_all()
            diag.wait()
            self.app.processEvents()
            self.assertEqual(len(levels), 1)
            self.assertTrue(diag.results)
            self.assertIn(levels[0], ('ok', 'warn', 'fail'))


if __name__ == '__main__':
    unittest.main()


class FrozenDefaultCommandTests(unittest.TestCase):
    def _run(self, argv):
        from unittest.mock import patch

        import stories
        calls = []
        with (
            patch.object(sys, 'argv', argv),
            patch.object(sys, 'frozen', True, create=True),
            patch('stories_app.ui.app.run_gui', lambda **kw: calls.append(kw) or 0),
            self.assertRaises(SystemExit) as ctx,
        ):
            stories.main()
        return ctx.exception.code, calls

    def test_demo_and_minimized_open_gui_without_subcommand(self):
        self.assertEqual(self._run(['StoriesPessoal.exe', '--demo']), (0, [{'minimized': False, 'demo': True}]))
        self.assertEqual(self._run(['StoriesPessoal.exe', '--minimized']), (0, [{'minimized': True, 'demo': False}]))
        self.assertEqual(self._run(['StoriesPessoal.exe']), (0, [{'minimized': False, 'demo': False}]))


class ToolsTests(unittest.TestCase):
    def test_install_uses_winget_and_reports_found(self):
        from stories_app import tools
        calls = []
        state = {'installed': False}

        def run(cmd, **k):
            calls.append(cmd)
            state['installed'] = True
            return subprocess.CompletedProcess(cmd, 0, 'ok', '')

        which = lambda t: '/bin/' + t if t == 'winget' or state['installed'] else None  # noqa: E731
        ok, msg = tools.install('ffprobe', run=run, which=which)
        self.assertTrue(ok, msg)
        self.assertEqual(calls[0][:4], ['winget', 'install', '--id', 'Gyan.FFmpeg'])

    def test_install_without_winget_fails_with_reason(self):
        from stories_app import tools
        ok, msg = tools.install('rclone', run=lambda *a, **k: self.fail('não deveria rodar'), which=lambda t: None)
        self.assertFalse(ok)
        self.assertIn('winget', msg)

    def test_install_ran_but_tool_still_missing(self):
        from stories_app import tools
        which = lambda t: '/bin/winget' if t == 'winget' else None  # noqa: E731
        ok, msg = tools.install('rclone', run=lambda cmd, **k: subprocess.CompletedProcess(cmd, 1, '', 'erro'), which=which)
        self.assertFalse(ok)
        self.assertIn('código 1', msg)

    def test_remote_name_and_connect_creates_readonly_remote(self):
        from stories_app import tools
        self.assertEqual(tools.remote_name('gdrive,root_folder_id=abc:/'), 'gdrive')
        self.assertEqual(tools.remote_name('meudrive:Pasta/X'), 'meudrive')
        calls = []

        def run(cmd, **k):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, '' if cmd[1] == 'listremotes' else 'ok', '')

        ok, _ = tools.connect_drive('gdrive:Pasta', run=run)
        self.assertTrue(ok)
        self.assertEqual(calls[1], ['rclone', 'config', 'create', 'gdrive', 'drive', 'scope=drive.readonly'])

    def test_connect_reconnects_existing_remote(self):
        from stories_app import tools
        calls = []

        def run(cmd, **k):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, 'gdrive:\n' if cmd[1] == 'listremotes' else '', '')

        tools.connect_drive('gdrive:Pasta', run=run)
        self.assertEqual(calls[1][:4], ['rclone', 'config', 'reconnect', 'gdrive:'])

    def test_refresh_path_adds_existing_dirs_once(self):
        from stories_app import tools
        with tempfile.TemporaryDirectory() as d, unittest.mock.patch.dict(os.environ, {'PATH': ''}):
            (Path(d) / 'tools').mkdir()
            added = tools.refresh_path(Path(d))
            self.assertIn(str(Path(d) / 'tools'), added)
            self.assertNotIn(str(Path(d) / 'tools'), tools.refresh_path(Path(d)))


class ScheduledResultNotificationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)  # roda depois de fechar o banco (cleanups em ordem inversa)
        self.d = tmp.name

    def _tracker(self, d):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        import stories
        from stories_app.engine import Clock, IncidentTracker
        conn = stories.database(Path(d) / 'db.sqlite3')
        self.addCleanup(conn.close)
        clock = Clock(now_fn=lambda: datetime(2026, 12, 6, 10, 31, tzinfo=ZoneInfo('America/Sao_Paulo')))
        return IncidentTracker(conn, clock=clock)

    @staticmethod
    def _snap(status, origin='scheduled', day='2026-12-06', block=None):
        item = {'id': 7, 'status': status, 'origin': origin, 'effective_day': day, 'local_day': day,
                'observed_hhmm': '10:30', 'filename': 'segredo.mp4', 'error_code': None}
        return {'history': {'items': [item]}, 'blocking_reason': block, 'cycle': {'id': 1}}

    def test_scheduled_success_notifies_once_without_filename(self):
        d = self.d
        t = self._tracker(d)
        n = t.pending_notification(self._snap('posted'))
        self.assertEqual(n['kind'], 'scheduled_posted')
        self.assertIn('10:30', n['body'])
        self.assertNotIn('segredo', n['body'])
        self.assertIsNone(t.pending_notification(self._snap('posted')))

    def test_scheduled_failure_notifies(self):
        d = self.d
        self.assertEqual(self._tracker(d).pending_notification(self._snap('failed'))['kind'], 'scheduled_failed')

    def test_manual_or_old_posts_do_not_notify(self):
        d = self.d
        t = self._tracker(d)
        self.assertIsNone(t.pending_notification(self._snap('posted', origin='manual')))
        self.assertIsNone(t.pending_notification(self._snap('posted', day='2026-12-05')))

    def test_success_still_shown_after_empty_queue_notice(self):
        d = self.d
        t = self._tracker(d)
        snap = self._snap('posted', block={'code': 'empty_queue'})
        self.assertEqual(t.pending_notification(snap)['kind'], 'empty_queue')
        self.assertEqual(t.pending_notification(snap)['kind'], 'scheduled_posted')
        self.assertIsNone(t.pending_notification(snap))
