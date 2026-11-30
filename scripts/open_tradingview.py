"""Open TradingView Desktop the way Jarvis needs it: with its debug port on 127.0.0.1:9222.

The "TradingView (Jarvis)" shortcuts on the desktop and in the Start menu run this (with pythonw,
no window). Opened from the Store tile instead, TradingView has no debug port and Jarvis can't
see your positions.

- Already open with the port: nothing to do.
- Open without the port: closed and reopened with it.
- Not open: started with it.
"""

import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import tradingview  # noqa: E402


def port_open(port: int = tradingview.CDP_PORT) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


if __name__ == "__main__":
    if not port_open():
        tradingview._launch()
