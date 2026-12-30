import argparse
import sys
from PySide6.QtWidgets import QApplication, QMessageBox

from .ui.theme import stylesheet
from .ui.window import Window


def main():
    parser = argparse.ArgumentParser(description="Grid Agent sandbox")
    parser.add_argument("--demo", action="store_true", help="Use simulated prices and money")
    args = parser.parse_args()
    app = QApplication([sys.argv[0]])
    app.setStyleSheet(stylesheet())
    try:
        window = Window(demo=args.demo)
    except (ValueError, OSError):
        QMessageBox.critical(
            None,
            "Grid Agent",
            "Cannot lock the grid database. Check for another open copy and folder access.",
        )
        return 1
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
