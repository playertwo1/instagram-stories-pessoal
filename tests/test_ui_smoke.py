import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QSystemTrayIcon

import stories
from stories_app.engine import Clock, set_pause_until
from stories_app.ui.app import AppBackend, MainWindow
from stories_app.ui.single_instance import SingleInstanceGuard
from stories_app.ui.theme import APP_QSS
from stories_app.ui.widgets import (
    ConfirmPublishDialog,
    FramingDialog,
    PauseDialog,
    ResolveAttemptDialog,
)

TZ = ZoneInfo('America/Sao_Paulo')


def _gen_mp4(dest: Path, w: int = 1080, h: int = 1920, color: str = '#3a2d4c') -> None:
    cmd = [
        'ffmpeg', '-hide_banner', '-loglevel', 'error', '-y',
        '-f', 'lavfi', '-i', f'color=c={color}:s={w}x{h}:d=2:r=30',
        '-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=stereo',
        '-t', '2', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac',
        str(dest),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if res.returncode != 0:
        dest.write_bytes(b'fake-mp4')


class UiSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyleSheet(APP_QSS)

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.vdir = self.base / 'cache'
        self.wdir = self.base / 'work'
        self.tdir = self.base / 'thumbs'
        self.vdir.mkdir()
        self.db_path = self.base / 'stories.sqlite3'
        self.session_path = self.base / 'session.json'
        self.session_path.write_text('{"ok": true}', encoding='utf-8')
        _gen_mp4(self.vdir / 'fim_de_tarde.mp4', 1080, 1920, '#3a2d4c')
        _gen_mp4(self.vdir / 'praia_horiz.mp4', 640, 360, '#26354a')

        conn = stories.database(self.db_path)
        stories.sync_files(conn, self.vdir)
        with conn:
            cid = stories.ensure_cycle(conn)
            vid = conn.execute('SELECT id FROM videos ORDER BY id LIMIT 1').fetchone()['id']
            for i in range(6):
                conn.execute(
                    '''INSERT INTO attempts(local_day, cycle_id, video_id, status, started_at, story_pk, origin)
                       VALUES(?,?,?,?,?,?,?)''',
                    (f'2026-11-0{i+1}', cid, vid, 'posted', '2026-11-01T12:00:00+00:00', f'pk-{i}', 'scheduled'),
                )
        conn.close()

        self.fixed_now = datetime(2026, 12, 2, 10, 0, tzinfo=TZ)
        self.backend = AppBackend(
            db_path=self.db_path,
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            lock_path=self.base / 'process.lock',
            session_path=self.session_path,
            clock=Clock(lambda: self.fixed_now),
            drive_sync_fn=lambda: None,
            uploader=lambda s, t, m: type('S', (), {'pk': 'smoke-pk-1'})(),
            schedule_inspector=lambda: {
                'supported': True,
                'task_name': 'InstagramStoriesPessoal',
                'exists': True,
                'enabled': True,
                'state': 'Ready',
                'last_run_at': None,
                'next_run_at': '2026-12-03T09:00:00-03:00',
                'last_result': 0,
                'timezone_mismatch': False,
                'stale': False,
                'error': None,
            },
            startup_toggle_fn=lambda enabled: enabled,
            is_demo=True,
        )

    def _pump_until(self, cond, timeout_ms: int = 5000) -> None:
        elapsed = 0
        while elapsed < timeout_ms:
            self.app.processEvents()
            if cond():
                return
            QTest.qWait(25)
            elapsed += 25
        self.fail('Timeout aguardando atualização assíncrona da UI')

    def test_mainwindow_tabs_pagination_and_no_tray_fallback(self) -> None:
        win = MainWindow(self.backend, tray_available=False)
        self.addCleanup(win.shutdown_workers)
        win.show()
        self._pump_until(lambda: bool(win.snapshot))

        self.assertEqual([win.tabs.tabText(i).split(' ')[0] for i in range(win.tabs.count())],
                         ['Próximo', 'Fila', 'Histórico', 'Configuração', 'Diagnóstico'])
        self.assertEqual(win.tabs.tabText(0), 'Próximo')
        self.assertEqual(win.tabs.tabText(1), 'Fila')
        self.assertEqual(win.tabs.tabText(2), 'Histórico')

        # Histórico com mais de 5 itens
        self.assertEqual(win.snapshot['history']['total'], 6)
        self.assertTrue(win.banner.isVisible())  # alerta de bandeja indisponível

        # Testa dois tamanhos de janela (responsividade/DPI)
        win.resize(760, 560)
        self.app.processEvents()
        self.assertGreaterEqual(win.width(), 760)
        win.resize(1120, 800)
        self.app.processEvents()
        self.assertGreaterEqual(win.width(), 1120)
        win.close()

    def test_dialogs_and_single_instance_guard(self) -> None:
        # SingleInstanceGuard evita duplicar instância para o mesmo perfil
        g1 = SingleInstanceGuard('smoke-profile-unique-test')
        self.addCleanup(g1.close)
        self.assertTrue(g1.try_acquire())
        g2 = SingleInstanceGuard('smoke-profile-unique-test')
        self.assertFalse(g2.try_acquire())

        # PauseDialog calcula próxima data corretamente
        pdlg = PauseDialog(self.fixed_now, '09:00')
        self.assertIn('09:00', pdlg.preview_lbl.text())

        # ConfirmPublishDialog exige checkbox durante pausa
        conn = stories.database(self.db_path)
        pstate = set_pause_until(conn, '2026-12-05', clock=Clock(lambda: self.fixed_now))
        conn.close()
        cand = {
            'filename': 'fim_de_tarde.mp4',
            'account': 'demo_user',
            'position': 1,
            'total_in_cycle': 2,
            'cycle_id': 1,
            'sha256': 'a' * 64,
        }
        cdlg = ConfirmPublishDialog(cand, QPixmap(90, 160), pause_state=pstate)
        self.assertIsNotNone(cdlg.pause_checkbox)
        self.assertFalse(cdlg.btn_confirm.isEnabled())
        cdlg.pause_checkbox.setChecked(True)
        self.assertTrue(cdlg.btn_confirm.isEnabled())

        # ResolveAttemptDialog fechar sem resolver mantém chosen_resolution=None
        rdlg = ResolveAttemptDialog({'id': 9, 'filename': 'x.mp4', 'local_day': '2026-12-01', 'origin_label': 'Agendada'})
        rdlg.reject()
        self.assertIsNone(rdlg.chosen_resolution)

        # FramingDialog alterna Encaixar / Preencher e slider
        fdlg = FramingDialog(
            self.vdir / 'praia_horiz.mp4',
            'praia_horiz.mp4',
            stories.sha256_file(self.vdir / 'praia_horiz.mp4'),
            {'width': 640, 'height': 360, 'orientation': 'horizontal'},
            QPixmap(160, 90),
            out_dir=self.wdir / 'framed',
        )
        self.assertFalse(fdlg.offset_slider.isEnabled())
        fdlg.rb_fill.setChecked(True)
        self.assertTrue(fdlg.offset_slider.isEnabled())

    def test_v2_ui_framing_confirmation_reconfirmation_and_tray_menu(self) -> None:
        # Banco isolado com apenas um vídeo horizontal
        vdir = self.base / 'horiz_only'
        vdir.mkdir()
        horiz_path = vdir / 'praia_horiz.mp4'
        _gen_mp4(horiz_path, 640, 360, '#26354a')
        orig_sha = stories.sha256_file(horiz_path)
        orig_mtime = horiz_path.stat().st_mtime_ns
        db_path = self.base / 'ui_v2.sqlite3'
        conn = stories.database(db_path)
        stories.sync_files(conn, vdir)
        with conn:
            stories.ensure_cycle(conn)
        conn.close()

        uploads: list[str] = []
        backend = AppBackend(
            db_path=db_path,
            video_dir=vdir,
            work_dir=self.base / 'work_v2',
            thumb_dir=self.base / 'thumbs_v2',
            lock_path=self.base / 'v2.lock',
            session_path=self.session_path,
            clock=Clock(lambda: self.fixed_now),
            drive_sync_fn=lambda: None,
            uploader=lambda s, t, m: uploads.append(str(s)) or type('S', (), {'pk': 'v2-ui-pk'})(),
            schedule_inspector=lambda: {'supported': True, 'exists': False, 'enabled': False, 'task_name': 'T'},
            startup_toggle_fn=lambda enabled: enabled,
            is_demo=True,
        )

        win = MainWindow(backend, tray_available=False)
        self.addCleanup(win.shutdown_workers)
        act_status = QAction('Pausado até …', win)
        act_status.setVisible(False)
        act_pause = QAction('Pausar até…', win)
        tray = QSystemTrayIcon(win)
        win.attach_tray(tray, pause_status_action=act_status, pause_action=act_pause)

        win.show()
        self._pump_until(lambda: bool(win.snapshot))

        # Menu da bandeja e botão refletem estado não pausado e depois pausado
        self.assertFalse(act_status.isVisible())
        self.assertEqual(act_pause.text(), 'Pausar até…')
        backend.pause_until('2026-12-06')
        win.refresh_snapshot()
        self._pump_until(lambda: bool((win.snapshot.get('pause') or {}).get('active')))
        self.assertTrue(act_status.isVisible())
        self.assertEqual(act_status.text(), 'Pausado até 06/12')
        self.assertEqual(act_pause.text(), 'Retomar agendamento')
        backend.resume()
        win.refresh_snapshot()
        self._pump_until(lambda: not bool((win.snapshot.get('pause') or {}).get('active')))
        self.assertEqual(act_pause.text(), 'Pausar até…')

        # Vídeo horizontal exige enquadramento antes de liberar publicação
        self.assertFalse(win.btn_publish.isEnabled())

        # Renderiza Encaixar no FramingDialog -> mudar para Preencher invalida cópia anterior -> mudar offset invalida de novo
        cand = win.snapshot['next_candidate']
        fdlg = FramingDialog(
            Path(cand['path']),
            cand['filename'],
            cand['sha256'],
            cand['media_check'],
            win.current_thumb,
            out_dir=backend.work_dir / 'framed',
        )
        self.addCleanup(fdlg._stop_worker)
        fdlg.preview.resize(260, 384)
        fdlg.preview.repaint()
        fdlg._start_render()
        self._pump_until(lambda: fdlg.result_copy is not None, timeout_ms=15000)
        self.assertTrue(fdlg.btn_apply.isEnabled())
        self.assertEqual(uploads, [])

        # Mudar enquadramento depois de renderizar invalida a prévia e exige novo render
        fdlg.rb_fill.setChecked(True)
        self.assertIsNone(fdlg.result_copy)
        self.assertFalse(fdlg.btn_apply.isEnabled())
        fdlg.preview.repaint()
        fdlg._start_render()
        self._pump_until(lambda: fdlg.result_copy is not None, timeout_ms=15000)
        fdlg.offset_slider.setValue(30)
        self.assertIsNone(fdlg.result_copy)
        self.assertFalse(fdlg.btn_apply.isEnabled())
        fdlg._start_render()
        self._pump_until(lambda: fdlg.result_copy is not None, timeout_ms=15000)

        with patch.object(FramingDialog, 'exec', return_value=int(QDialog.DialogCode.Accepted)):
            with patch('stories_app.ui.app.FramingDialog', return_value=fdlg) as mock_fdlg_cls:
                mock_fdlg_cls.DialogCode = QDialog.DialogCode
                win._open_framing_dialog()

        self.assertIsNotNone(win.active_framed_copy)
        self._pump_until(lambda: not win._framing_busy and win.framed_thumb is not None, timeout_ms=10000)
        self.assertFalse(win.framed_thumb.isNull())
        self.assertTrue(win.btn_publish.isEnabled())
        self.assertEqual(uploads, [])  # Aplicar prévia nunca publica

        # Cancelar confirmação não envia nada
        with patch.object(ConfirmPublishDialog, 'exec', return_value=int(QDialog.DialogCode.Rejected)):
            win._open_publish_confirmation()
        self.assertEqual(uploads, [])

        # Diálogo de confirmação exibe modo, hash da cópia e conta de destino
        cdlg = ConfirmPublishDialog(
            cand,
            win.framed_thumb,
            framed_copy=win.active_framed_copy,
            pause_state=win.snapshot['pause'],
        )
        texts = ' '.join(lbl.text() for lbl in cdlg.findChildren(QLabel))
        self.assertIn('Preencher', texts)
        self.assertIn(win.active_framed_copy.copy_sha256[:12], texts)
        self.assertIn(f'@{cand["account"]}', texts)

        # Se o enquadramento mudar enquanto a confirmação estava aberta, bloqueia e exige nova confirmação
        def mutate_framing_on_confirm(self_dlg):
            win.active_framed_copy = None
            return int(QDialog.DialogCode.Accepted)

        with (
            patch.object(ConfirmPublishDialog, 'exec', mutate_framing_on_confirm),
            patch('stories_app.ui.app.QMessageBox.warning') as warn_mock,
        ):
            win._open_publish_confirmation()
        self.assertEqual(uploads, [])
        self.assertTrue(warn_mock.called)

        # Reaplica cópia e confirma de fato -> publica 1 vez e original continua intacto
        win.active_framed_copy = fdlg.result_copy
        win.framed_thumb = QPixmap(backend.load_framed_thumb(fdlg.result_copy) or '')
        with (
            patch.object(ConfirmPublishDialog, 'exec', return_value=int(QDialog.DialogCode.Accepted)),
            patch('stories_app.ui.app.QMessageBox.information'),
            patch('stories_app.ui.app.QMessageBox.warning'),
        ):
            win._open_publish_confirmation()
            self._pump_until(lambda: len(uploads) == 1, timeout_ms=10000)
            self._pump_until(lambda: not win._busy, timeout_ms=5000)

        self.assertEqual(stories.sha256_file(horiz_path), orig_sha)
        self.assertEqual(horiz_path.stat().st_mtime_ns, orig_mtime)

        # Nova instância (reinício) não reutiliza cópia enquadrada automaticamente
        win2 = MainWindow(backend, tray_available=False)
        self.addCleanup(win2.shutdown_workers)
        self.assertIsNone(win2.active_framed_copy)
        win.close()


if __name__ == '__main__':
    unittest.main()
