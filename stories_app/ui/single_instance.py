"""Garante instância única por perfil usando QLocalServer / QLocalSocket."""

from __future__ import annotations

import hashlib

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket


def server_name_for_profile(profile: str) -> str:
    digest = hashlib.sha256(profile.encode("utf-8")).hexdigest()[:16]
    return f"InstagramStoriesPessoal_{digest}"


class SingleInstanceGuard(QObject):
    """Ativa a janela existente se outra instância for aberta para o mesmo perfil."""

    activate_requested = Signal()

    def __init__(self, profile: str, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.name = server_name_for_profile(profile)
        self._server: QLocalServer | None = None

    def try_acquire(self) -> bool:
        probe = QLocalSocket()
        probe.connectToServer(self.name)
        if probe.waitForConnected(250):
            probe.write(b"ACTIVATE\n")
            probe.waitForBytesWritten(250)
            probe.disconnectFromServer()
            return False
        QLocalServer.removeServer(self.name)
        srv = QLocalServer(self)
        if not srv.listen(self.name):
            return False
        srv.newConnection.connect(self._on_connection)
        self._server = srv
        return True

    def _on_connection(self) -> None:
        if not self._server:
            return
        while self._server.hasPendingConnections():
            sock = self._server.nextPendingConnection()
            if sock:
                sock.waitForReadyRead(200)
                sock.close()
                sock.deleteLater()
        self.activate_requested.emit()

    def close(self) -> None:
        if self._server:
            self._server.close()
            self._server = None
