"""Release native Qt resources before Python tears down extension modules."""

import pytest
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication


@pytest.fixture(scope="session", autouse=True)
def qt_lifetime():
    existing = QApplication.instance()
    yield
    app = QApplication.instance()
    if existing is None and app is not None:
        # Some windows own Python slots that retain their controller. Let Qt
        # tear down those object trees with a live event dispatcher first.
        for window in app.topLevelWidgets():
            if window.parent() is None:
                window.deleteLater()
        app.sendPostedEvents(None, QEvent.DeferredDelete)
