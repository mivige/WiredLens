import argparse
import logging
import sys

from PySide6.QtWidgets import QApplication

from .link import PhoneLink
from .ui import MainWindow


def main():
    parser = argparse.ArgumentParser(prog="opencamera")
    parser.add_argument("--connect", metavar="HOST:PORT", help="use a simulated iPhone instead of USB")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    direct = None
    if args.connect:
        host, port = args.connect.rsplit(":", 1)
        direct = (host, int(port))
    app = QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    window = MainWindow(PhoneLink(direct))
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
