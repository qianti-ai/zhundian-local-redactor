"""Choose a local project without reading any material or unlocking a vault."""
from __future__ import annotations

import html
from pathlib import Path
import re

from PySide6.QtCore import QDateTime, QEvent, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QFileDialog, QHeaderView, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from .platform_paths import app_home


def _matches(entry, query):
    if not query or query in entry['name'].casefold():
        return True
    # A restored backup has its own directory, but uses the original tokens.
    token = re.fullmatch(r'〔[^_〕]+_([a-f0-9]{12})_\d+〕', query)
    key = token[1] if token else query
    return key in entry['code'] or key in entry.get('project_id', '')


def project_title(entry):
    if not entry['name']:
        return '旧事项' if entry.get('remember', True) else '未记名事项'
    restored = entry.get('project_id') and entry['project_id'] != entry['code']
    return entry['name'] + ('（备份副本）' if restored else '')


class ProjectPicker(QDialog):
    def __init__(self, parent, history):
        super().__init__(parent)
        self.setWindowTitle('打开事项')
        self.resize(720, 464)
        self.items = history['items']
        self.selection = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        title = QLabel('本机事项')
        title.setObjectName('pageTitle')
        layout.addWidget(title)
        self.search = QLineEdit()
        self.search.setPlaceholderText('搜索名称、编号，或粘贴脱敏稿中的占位符')
        self.search.setClearButtonEnabled(True)
        layout.addWidget(self.search)

        self.table = QTableWidget(0, 4)
        self.table.setAccessibleName('本机事项')
        self.table.setHorizontalHeaderLabels(['事项名称', '材料数', '最近使用', '编号'])
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setAlternatingRowColors(True)
        self.table.setStyleSheet('QTableWidget {alternate-background-color: #f6f9fb;}')
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(36)
        head = self.table.horizontalHeader()
        head.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        head.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        for col, width in ((1, 84), (2, 154), (3, 122)):
            self.table.setColumnWidth(col, width)
        head.setSectionsClickable(True)
        head.setSortIndicatorShown(True)
        head.setSortIndicator(2, Qt.SortOrder.DescendingOrder)
        layout.addWidget(self.table, 1)
        self.empty = QLabel()
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setObjectName('subtle')
        layout.addWidget(self.empty, 1)
        self.note = QLabel()
        self.note.setWordWrap(True)
        if history.get('unavailable'):
            self.note.setObjectName('notice')
            self.note.setText('部分记录无法读取。可按编号和时间查找，也可浏览打开事项文件。')
        else:
            self.note.setObjectName('subtle')
            self.note.setText('未显示名称时，可按保存时间和编号查找。解锁后可在本机记住名称。')
        layout.addWidget(self.note)
        actions = QHBoxLayout()
        self.browse = QPushButton('浏览事项文件或备份…')
        self.browse.setAutoDefault(False)
        self.browse.clicked.connect(self.browse_file)
        actions.addWidget(self.browse)
        actions.addStretch()
        cancel = QPushButton('取消')
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        self.open_button = QPushButton('打开事项')
        self.open_button.setObjectName('primary')
        self.open_button.setDefault(True)
        self.open_button.clicked.connect(self.choose)
        actions.addWidget(self.open_button)
        layout.addLayout(actions)
        self.table.installEventFilter(self)
        self.table.cellDoubleClicked.connect(self.choose)
        head.sortIndicatorChanged.connect(self.refresh)
        self.search.textChanged.connect(self.refresh)
        self.refresh()
        self.search.setFocus()

    def refresh(self):
        header = self.table.horizontalHeader()
        query = self.search.text().strip().casefold()
        rows = [row for row in self.items if _matches(row, query)]
        keys = (lambda r: project_title(r).casefold(), lambda r: r['count'] if r['count'] is not None else -1,
                lambda r: r['last_used'], lambda r: r['code'])
        rows.sort(key=keys[header.sortIndicatorSection()],
                  reverse=header.sortIndicatorOrder() == Qt.SortOrder.DescendingOrder)
        self.rows = rows
        self.table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            when = QDateTime.fromSecsSinceEpoch(int(row['last_used'])).toString('yyyy-MM-dd HH:mm')
            count = '—' if row['count'] is None else str(row['count'])
            for col, text in enumerate((project_title(row), count, when, row['code'][:12])):
                cell = QTableWidgetItem(text)
                if col == 0:
                    cell.setToolTip('<qt>' + html.escape(text) + '</qt>')
                if col == 3 or not row['name']:
                    cell.setForeground(QColor('#516979'))
                self.table.setItem(i, col, cell)
        self.empty.setText('没有匹配的事项，请换个名称或编号。' if self.items else
                           '还没有本机事项。可浏览打开加密备份，或返回新建事项。')
        self.table.setVisible(bool(rows))
        self.empty.setVisible(not rows)
        self.open_button.setEnabled(bool(rows))
        if rows:
            self.table.setCurrentCell(0, 0)
            self.table.scrollToTop()

    def eventFilter(self, obj, event):
        if (obj is self.table and event.type() == QEvent.Type.KeyPress
                and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)):
            self.choose()
            return True
        return super().eventFilter(obj, event)

    def choose(self):
        index = self.table.currentRow()
        if 0 <= index < len(self.rows):
            self.selection = self.rows[index]
            self.accept()

    def browse_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, '选择本地事项或加密备份', str(app_home() / 'projects'),
            '事项文件 (*.zdv *.zdbackup *.zip);;所有文件 (*)')
        if path:
            self.selection = next((row for row in self.items if Path(row['path']) == Path(path)),
                                  {'path': path, 'name': '', 'code': '', 'remember': True})
            self.accept()
