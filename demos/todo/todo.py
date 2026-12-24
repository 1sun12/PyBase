# /// script
# requires-python = ">=3.12"
# dependencies = ["PySide6-Essentials>=6.8"]
# ///
"""Fridge Door, a to-do list that everyone in the flat has on their own computer.

Start the server first (main.py), then this app as often as you like:

    uv run demos/todo/todo.py ann@demo
    uv run demos/todo/todo.py ben@demo
"""

import json
import sys
from pathlib import Path

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPainter, QPalette, QPen
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QPushButton,
    QStackedWidget, QStyle, QStyledItemDelegate, QVBoxLayout, QWidget,
)  # fmt: skip

SERVER = "http://127.0.0.1:8093"
INK, YELLOW, PALE, GREY = "#1c1b17", "#f5c12e", "#ececea", "#6d6b64"
STYLE = f"""
* {{ font-family: Archivo; font-size: 16px; color: {INK}; }}
QWidget#side, QWidget#login {{ background: {YELLOW}; }}
QWidget#main {{ background: #ffffff; }}
QLabel#title {{ font-size: 38px; font-weight: 700; }}
QLabel#status {{ color: {GREY}; }}
QLabel#me {{ font-weight: 700; }}
QListWidget {{ background: transparent; border: none; outline: none; }}
QLineEdit {{ background: #ffffff; border: 2px solid {INK}; padding: 10px 12px; selection-background-color: {INK}; selection-color: #ffffff; }}
QPushButton {{ background: {INK}; color: #ffffff; border: 2px solid {INK}; font-weight: 700; padding: 11px; }}
QPushButton:hover, QPushButton:focus {{ background: #ffffff; color: {INK}; }}
"""


class Server:
    """PyBase's API: requests, and the stream of changes."""

    def __init__(self, on_change, on_connected):
        self.net, self.token, self.user = QNetworkAccessManager(), "", {}
        self.on_change, self.on_connected = on_change, on_connected

    def request(self, path):
        request = QNetworkRequest(QUrl(f"{SERVER}/api/{path}"))
        request.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/json")
        request.setRawHeader(b"Authorization", self.token.encode())
        return request

    def send(self, method, path, body, done, failed):
        reply = self.net.sendCustomRequest(self.request(path), method.encode(), json.dumps(body or {}).encode())

        def finished():
            raw = bytes(reply.readAll().data())
            answer = json.loads(raw) if raw else {}
            if reply.error() == QNetworkReply.NetworkError.NoError:
                done(answer)
            else:
                fields = list(answer.get("data", {}).values())
                failed(fields[0]["message"] if fields else answer.get("message") or "The server can't be reached. Is main.py running?")
            reply.deleteLater()

        reply.finished.connect(finished)

    def listen(self):
        request = self.request("realtime")
        request.setAttribute(QNetworkRequest.Attribute.CacheLoadControlAttribute, QNetworkRequest.CacheLoadControl.AlwaysNetwork)
        stream, waiting = self.net.get(request), bytearray()

        def read():
            waiting.extend(stream.readAll().data())
            while (end := waiting.find(b"\n\n")) >= 0:
                event = dict(line.split(":", 1) for line in waiting[:end].decode().splitlines() if ":" in line)
                del waiting[: end + 2]
                data = json.loads(event["data"])
                if event["event"] == "PB_CONNECT":
                    topics = {"clientId": data["clientId"], "subscriptions": ["items/*", "lists/*"]}
                    self.send("POST", "realtime", topics, lambda _: self.on_connected(True), lambda _: stream.abort())
                else:
                    self.on_change(data["action"], data["record"])

        def ended():
            stream.deleteLater()
            self.on_connected(False)
            QTimer.singleShot(2000, self.listen)

        stream.readyRead.connect(read)
        stream.finished.connect(ended)


class Rows(QStyledItemDelegate):
    """Draws the lists on the left and the items on the right."""

    def __init__(self, window):
        super().__init__(window)
        self.window = window

    def sizeHint(self, option, index):
        return QSize(100, 46 if index.data(Qt.ItemDataRole.UserRole)["collectionName"] == "lists" else 54)

    def paint(self, painter, option, index):
        record, box = index.data(Qt.ItemDataRole.UserRole), QRectF(option.rect)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        (self.paint_list if record["collectionName"] == "lists" else self.paint_item)(painter, option, box, record)
        painter.restore()

    def text(self, painter, box, text, color=INK, bold=False, struck=False, align=Qt.AlignmentFlag.AlignLeft, size=17):
        font = QFont("Archivo")
        font.setPixelSize(size)
        font.setBold(bold)
        font.setStrikeOut(struck)
        painter.setFont(font)
        painter.setPen(QColor(color))
        text = painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, int(box.width()))
        painter.drawText(box, align | Qt.AlignmentFlag.AlignVCenter, text)

    def paint_list(self, painter, option, box, record):
        chosen = record["id"] == self.window.list_id
        if chosen:
            painter.fillRect(box, QColor("#ffffff"))
        elif option.state & QStyle.StateFlag.State_MouseOver:
            painter.fillRect(box, QColor("#ffd968"))
        left = sum(i["list"] == record["id"] and not i["done"] for i in self.window.items.values())
        self.text(painter, box.adjusted(28, 0, -60, 0), record["name"], bold=chosen)
        self.text(painter, box.adjusted(0, 0, -22, 0), str(left or ""), bold=chosen, align=Qt.AlignmentFlag.AlignRight)

    def paint_item(self, painter, option, box, record):
        person = self.window.people.get(record["done_by"], {"name": "", "color": GREY})
        color = QColor(person["color"] or GREY)
        if record["id"] == self.window.changed:
            tint = QColor(color)
            tint.setAlpha(45)
            painter.fillRect(box, tint)
        elif option.state & (QStyle.StateFlag.State_MouseOver | QStyle.StateFlag.State_HasFocus):
            painter.fillRect(box, QColor("#f7f6f3"))
        painter.fillRect(QRectF(box.left(), box.bottom(), box.width(), 1), QColor(PALE))
        check = QRectF(box.left() + 10, box.center().y() - 11, 22, 22)
        painter.setPen(QPen(color if record["done"] else QColor(INK), 2))
        painter.drawRect(check)
        if record["done"]:
            painter.setPen(QPen(color, 4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawPolyline([check.topLeft() + QPointF(x, y) for x, y in ((5, 10), (10, 16), (24, -5))])
            self.text(painter, box.adjusted(0, 0, -12, 0), person["name"], person["color"], bold=True, align=Qt.AlignmentFlag.AlignRight, size=15)
        self.text(painter, box.adjusted(50, 0, -90, 0), record["text"], GREY if record["done"] else INK, struck=record["done"])


class Window(QMainWindow):
    def __init__(self, email):
        super().__init__()
        self.lists, self.items, self.people = {}, {}, {}
        self.list_id, self.changed = "", ""
        self.server = Server(self.change, self.connected)
        self.setWindowTitle("Fridge Door")
        self.resize(860, 620)
        self.pages = QStackedWidget()
        self.pages.addWidget(self.login_page(email))
        self.pages.addWidget(self.lists_page())
        self.setCentralWidget(self.pages)

    # ---- The two pages

    def login_page(self, email):
        page, box = QWidget(objectName="login"), QFrame()
        box.setFixedWidth(340)
        self.email, self.password = QLineEdit(email), QLineEdit("pybase123")  # the demo's password, see README.md
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.problem = QLabel(wordWrap=True)
        button = QPushButton("Log in")
        button.clicked.connect(self.log_in)
        column = QVBoxLayout(box)
        column.setSpacing(8)
        for widget in (QLabel("Fridge Door", objectName="title"), QLabel("Email"), self.email, QLabel("Password"), self.password, button, self.problem):
            column.addWidget(widget)
        for field in (self.email, self.password):
            field.returnPressed.connect(self.log_in)
        QVBoxLayout(page).addWidget(box, alignment=Qt.AlignmentFlag.AlignCenter)
        return page

    def lists_page(self):
        page, side, main = QWidget(), QWidget(objectName="side"), QWidget(objectName="main")
        self.side, self.rows = QListWidget(), QListWidget()
        for widget in (self.side, self.rows):
            widget.setItemDelegate(Rows(self))
            widget.setMouseTracking(True)
            widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.side.currentItemChanged.connect(self.choose)
        self.rows.itemClicked.connect(self.toggle)
        self.rows.installEventFilter(self)
        self.me, self.title, self.with_ = QLabel(objectName="me"), QLabel(objectName="title"), QLabel()
        self.entry = QLineEdit(placeholderText="Add something and press Enter", maxLength=200)
        self.entry.returnPressed.connect(self.add)
        self.status = QLabel(objectName="status")

        side.setFixedWidth(250)
        left = QVBoxLayout(side)
        left.setContentsMargins(0, 28, 0, 22)
        left.addWidget(self.side)
        self.me.setIndent(28)
        left.addWidget(self.me)
        right = QVBoxLayout(main)
        right.setContentsMargins(34, 26, 34, 18)
        for widget in (self.title, self.with_, self.entry, self.rows, self.status):
            right.addWidget(widget)
        right.insertSpacing(2, 12)
        both = QHBoxLayout(page)
        both.setContentsMargins(0, 0, 0, 0)
        both.setSpacing(0)
        both.addWidget(side)
        both.addWidget(main)
        return page

    # ---- What the server says

    def log_in(self):
        def done(answer):
            self.server.token, self.server.user = answer["token"], answer["record"]
            self.me.setText(answer["record"]["name"])
            self.setWindowTitle(f"Fridge Door ({answer['record']['name']})")
            self.pages.setCurrentIndex(1)
            self.entry.setFocus()
            self.server.listen()

        body = {"identity": self.email.text(), "password": self.password.text()}
        self.server.send("POST", "collections/users/auth-with-password", body, done, self.problem.setText)

    def connected(self, yes):
        self.status.setText("" if yes else "Not connected. Trying again…")
        if yes:  # also after a break, when changes may have been missed
            self.server.send("GET", "collections/lists/records?perPage=200&sort=created&expand=members", None, self.show_lists, self.status.setText)

    def show_lists(self, answer):
        self.lists = {r["id"]: r for r in answer["items"]}
        self.people = {p["id"]: p for r in answer["items"] for p in r.get("expand", {}).get("members", [])}
        # shortcut: at most 1000 items, load page by page when someone has more
        self.server.send("GET", "collections/items/records?perPage=1000&sort=created", None, self.show_items, self.status.setText)

    def show_items(self, answer):
        self.items = {r["id"]: r for r in answer["items"]}
        self.side.blockSignals(True)
        self.side.clear()
        for record in self.lists.values():
            self.row(self.side, record)
        self.side.blockSignals(False)
        ids = list(self.lists)
        if ids:
            self.side.setCurrentRow(ids.index(self.list_id) if self.list_id in ids else 0)
        self.draw()

    def change(self, action, record):
        """Someone changed something, on this computer or another one."""
        if record["collectionName"] == "lists":
            return self.connected(True)
        old = self.items.pop(record["id"], None)
        if action != "delete":
            self.items[record["id"]] = record
        if record["done"] and not (old and old["done"]) and record["done_by"] != self.server.user["id"]:
            self.status.setText(f"{self.people.get(record['done_by'], {}).get('name', 'Someone')} ticked off “{record['text']}”")
        self.changed = record["id"]
        QTimer.singleShot(1800, self.calm)
        self.draw()

    def calm(self):
        self.changed = ""
        self.rows.viewport().update()

    # ---- What the person does

    def choose(self, item):
        if item:
            self.list_id = item.data(Qt.ItemDataRole.UserRole)["id"]
            self.draw()

    def add(self):
        if self.entry.text().strip() and self.list_id:
            body = {"list": self.list_id, "text": self.entry.text().strip()}
            self.server.send("POST", "collections/items/records", body, lambda _: self.entry.clear(), self.status.setText)

    def toggle(self, item):
        record = item.data(Qt.ItemDataRole.UserRole)
        self.server.send("PATCH", f"collections/items/records/{record['id']}", {"done": not record["done"]}, lambda _: None, self.status.setText)

    def eventFilter(self, widget, event):
        if event.type() == QEvent.Type.KeyPress and (item := self.rows.currentItem()):
            if event.key() == Qt.Key.Key_Space:
                self.toggle(item)
                return True
            if event.key() == Qt.Key.Key_Delete:
                path = f"collections/items/records/{item.data(Qt.ItemDataRole.UserRole)['id']}"
                self.server.send("DELETE", path, None, lambda _: None, self.status.setText)
                return True
        return super().eventFilter(widget, event)

    # ---- Drawing

    def row(self, widget, record):
        item = QListWidgetItem(widget)
        item.setData(Qt.ItemDataRole.UserRole, record)
        item.setData(Qt.ItemDataRole.AccessibleTextRole, record.get("name") or f"{record['text']}, {'done' if record['done'] else 'to do'}")
        return item

    def draw(self):
        current = self.lists.get(self.list_id)
        if current is None:
            return
        self.title.setText(current["name"])
        names = [self.people[m]["name"] for m in current["members"] if m in self.people and m != self.server.user["id"]]
        self.with_.setText(f"Shared with {' and '.join(names)}" if names else "Only you")
        selected = self.rows.currentItem().data(Qt.ItemDataRole.UserRole)["id"] if self.rows.currentItem() else ""
        self.rows.clear()
        mine = [r for r in self.items.values() if r["list"] == self.list_id]
        for record in sorted(mine, key=lambda r: (r["done"], r["created"])):
            item = self.row(self.rows, record)
            if record["id"] == selected:
                self.rows.setCurrentItem(item)
        self.side.viewport().update()


def main():
    qt = QApplication(sys.argv)
    qt.setStyle("Fusion")  # the same look on every system
    for font in (Path(__file__).parent / "fonts").glob("*.ttf"):
        QFontDatabase.addApplicationFont(str(font))
    qt.setStyleSheet(STYLE)
    palette = qt.palette()
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(GREY))
    qt.setPalette(palette)
    window = Window(sys.argv[1] if len(sys.argv) > 1 else "ann@demo")
    window.show()
    sys.exit(qt.exec())


if __name__ == "__main__":
    main()
