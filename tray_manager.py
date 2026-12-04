"""Optional system-tray integration for the Tkinter application."""
from __future__ import annotations

import threading
from typing import Callable


class TrayManager:
    """Manage an optional pystray icon without making it a startup requirement."""

    def __init__(self, title: str, on_show: Callable[[], None], on_quit: Callable[[], None]):
        self.title = str(title)
        self.on_show = on_show
        self.on_quit = on_quit
        self.available = False
        self._icon = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._stopped = False
        self._ready = threading.Event()

    def start(self) -> bool:
        """Start the tray icon in a daemon thread; return whether startup succeeded."""
        with self._lock:
            if self._stopped or self._thread is not None:
                return self.available
            try:
                from PIL import Image, ImageDraw
                import pystray

                image = Image.new("RGBA", (64, 64), (40, 96, 160, 255))
                draw = ImageDraw.Draw(image)
                draw.rounded_rectangle((10, 10, 54, 54), radius=10, fill=(245, 248, 252, 255))
                draw.rectangle((19, 20, 45, 25), fill=(40, 96, 160, 255))
                draw.rectangle((19, 30, 45, 35), fill=(40, 96, 160, 255))
                draw.rectangle((19, 40, 38, 45), fill=(40, 96, 160, 255))
                menu = pystray.Menu(
                    pystray.MenuItem("Mở giao diện", self._show),
                    pystray.MenuItem("Thoát hẳn", self._quit),
                )
                icon = pystray.Icon("tray_manager", image, self.title, menu)
                self._icon = icon

                def run():
                    try:
                        icon.run()
                    except Exception:
                        self.available = False
                    finally:
                        self.available = False
                        self._ready.set()

                thread = threading.Thread(target=run, name="tray-icon", daemon=True)
                self._thread = thread
                thread.start()
                # Startup is asynchronous; wait briefly for run() to enter before
                # exposing tray functionality to the close-to-tray callback.
                self.available = True
                self._ready.wait(timeout=1.0)
                if not thread.is_alive() or self._stopped:
                    self.available = False
                    return False
                return True
            except Exception:
                self._icon = None
                self._thread = None
                self.available = False
                return False

    def stop(self) -> None:
        """Stop the icon. Safe to call repeatedly and when unavailable."""
        with self._lock:
            self._stopped = True
            icon, self._icon = self._icon, None
            self.available = False
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        if thread is None or not thread.is_alive():
            self._thread = None

    def notify(self, message: str, title: str | None = None) -> None:
        """Show a best-effort notification, silently ignoring unsupported environments."""
        icon = self._icon
        if icon is None or not self.available:
            return
        try:
            icon.notify(str(message), str(title or self.title))
        except Exception:
            pass

    def _show(self, icon=None, item=None) -> None:
        try:
            self.on_show()
        except Exception:
            pass

    def _quit(self, icon=None, item=None) -> None:
        try:
            self.on_quit()
        except Exception:
            pass
