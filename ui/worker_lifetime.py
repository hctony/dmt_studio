"""Retain Qt workers until their run() and connection cleanup really finish."""
from uuid import uuid4

from PySide6.QtCore import QThread, QTimer


def start_worker(owner, worker, *, stop_button=None, stop_task=None):
    if isinstance(worker, QThread):
        if stop_button is not None:
            worker._dmt_stop_button = stop_button
            stop_button._dmt_stop_task = worker._dmt_stop_task = stop_task or uuid4().hex
        live = getattr(owner, '_live_workers', None)
        if live is None:
            live = owner._live_workers = set()
        live.add(worker)
        timer = QTimer(owner)
        def release():
            if not worker.isRunning():
                live.discard(worker)
                timer.stop()
                timer.deleteLater()
        timer.timeout.connect(release)
        timer.start(100)
    worker.start()
