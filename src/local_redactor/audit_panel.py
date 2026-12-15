"""User-selected source repairs. The candidate never becomes an export permission."""
from html import escape

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMessageBox, QPushButton,
                               QVBoxLayout, QWidget)
from .mapping import LABELS


class AuditPanel(QWidget):
    locate = Signal(dict)
    submit = Signal(dict)

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 6, 4, 4)
        self.info = QLabel()
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText('筛选原词、页码或问题')
        layout.addWidget(self.search)
        self.list = QListWidget()
        self.list.setWordWrap(True)
        layout.addWidget(self.list, 1)
        self.explanation = QLabel()
        self.explanation.setTextFormat(Qt.TextFormat.PlainText)
        self.explanation.setMaximumHeight(116)
        self.explanation.setWordWrap(True)
        layout.addWidget(self.explanation)
        tools = QHBoxLayout()
        self.similar = QPushButton('勾选同词')
        self.all_long = QPushButton('勾选长词')
        self.all_long.setToolTip('只勾选当前列表中可补标的长词。人名、金额、日期和短词请逐项核对。')
        self.clear = QPushButton('清空勾选')
        for btn in (self.similar, self.all_long, self.clear):
            tools.addWidget(btn)
        layout.addLayout(tools)
        self.apply_btn = QPushButton('补标所选')
        self.apply_btn.setObjectName('primary')
        layout.addWidget(self.apply_btn)
        self.entries = {}
        self.revision = None
        self.list.currentItemChanged.connect(self.show_row)
        self.list.itemChanged.connect(self.refresh)
        self.search.textChanged.connect(self.filter_items)
        self.similar.clicked.connect(lambda: self.choose('same'))
        self.all_long.clicked.connect(lambda: self.choose('long'))
        self.clear.clicked.connect(lambda: self.choose('clear'))
        self.apply_btn.clicked.connect(self.apply_selection)

    def bind(self, doc):
        rows = doc.get('review_checks', [])
        self.entries = {r['id']:r for r in rows}
        self.revision = doc.get('revision')
        self.search.setVisible(len(rows)>6)
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self.list.blockSignals(True)
        self.list.clear()
        for row in rows:
            if row.get('media'):
                loc = '嵌入图'
            elif isinstance(row.get('page'), int):
                loc = f"第 {row['page']+1} 页"
            elif row.get('sheet'):
                loc = row['sheet']+' '+row.get('cell','')
            elif isinstance(row.get('paragraph'),int):
                loc = f"第 {row['paragraph']+1} 段"
            else:
                loc = '正文' if row.get('segment_id') else '导出检查'
            tag = LABELS.get(row.get('kind'), '图像' if row.get('bbox') else '待核')
            context = ' '.join((row.get('context') or row['reason']).split())
            entry = QListWidgetItem(f'{loc} · {tag}\n{context[:96]}')
            entry.setToolTip('<qt>'+escape(context)+'<br>'+escape(row['reason'])+'</qt>')
            entry.setData(Qt.ItemDataRole.UserRole, row['id'])
            if row.get('action'):
                entry.setCheckState(Qt.CheckState.Unchecked)
            self.list.addItem(entry)
        self.list.blockSignals(False)
        self.info.setText('点一项查看原文。也可以勾选多处一起处理。'
                          if rows else '暂无复查提示。仍需核对原文和图片。')
        self.refresh()

    def entry(self, item):
        return self.entries.get(item.data(Qt.ItemDataRole.UserRole), {}) if item else {}

    def show_row(self, item, previous=None):
        row = self.entry(item)
        if row:
            self.locate.emit(row)
        self.refresh()

    def filter_items(self, value):
        self.list.blockSignals(True)
        self.list.setCurrentRow(-1)
        for i in range(self.list.count()):
            item = self.list.item(i)
            row = self.entry(item)
            hidden = value.casefold() not in (item.text()+row['original']+row['reason']).casefold()
            item.setHidden(hidden)
            if hidden and row.get('action'):
                item.setCheckState(Qt.CheckState.Unchecked)
        self.list.blockSignals(False)
        self.refresh()

    def choose(self, mode):
        selected = self.entry(self.list.currentItem())
        self.list.blockSignals(True)
        for i in range(self.list.count()):
            item = self.list.item(i)
            r = self.entry(item)
            if not r.get('action'):
                continue
            use = r.get('bulk') and not item.isHidden() and (
                mode == 'long' or (mode == 'same' and r['original'] == selected.get('original')))
            item.setCheckState(Qt.CheckState.Checked if use else Qt.CheckState.Unchecked)
        self.list.blockSignals(False)
        self.refresh()

    def targets(self):
        rows = [self.entry(self.list.item(i)) for i in range(self.list.count())
                if self.list.item(i).checkState() == Qt.CheckState.Checked and not self.list.item(i).isHidden()]
        current = self.entry(self.list.currentItem())
        return rows or ([current] if current.get('action') else [])

    def refresh(self, *_):
        current = self.entry(self.list.currentItem())
        self.explanation.setText(current.get('reason','短词和人名请逐项核对。取消或拆分过的标记不会被批量改动。'))
        self.similar.setEnabled(bool(current.get('bulk')))
        self.all_long.setEnabled(any(r.get('bulk') for r in self.entries.values()))
        selected = self.targets()
        self.clear.setVisible(any(self.list.item(i).checkState()==Qt.CheckState.Checked for i in range(self.list.count())))
        self.all_long.setVisible(self.all_long.isEnabled() and len(self.entries)>1)
        self.similar.setVisible(bool(current.get('bulk')) and sum(
            r.get('original') == current['original'] and r.get('bulk',False) for r in self.entries.values())>1)
        action = '遮住选中区域' if selected and all(r['action']=='frame' for r in selected) else '补标'
        self.apply_btn.setText(f'{action} {len(selected)} 处' if selected else '请选择待处理的位置')
        self.apply_btn.setEnabled(bool(selected))

    def apply_selection(self):
        rows = self.targets()
        if not rows:
            return
        frames = sum(r['action']=='frame' for r in rows)
        msg = f'将补标 {len(rows)-frames} 处文字。' if len(rows)>frames else ''
        if frames:
            msg += f'将遮住 {frames} 个区域，框内的其他文字也会被遮住。'
        msg += '处理后需要重新生成预览。继续吗？'
        if QMessageBox.question(self, '核对复查选区', msg,
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            self.submit.emit({'repair':{'revision':self.revision,'ids':[r['id'] for r in rows]}})

