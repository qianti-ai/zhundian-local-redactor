"""Offline native review desk; the GUI never imports cloud or processing services."""
from __future__ import annotations

import re
import html
import os
import sys
from bisect import bisect_left
from collections import deque
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QRectF, Signal, QAbstractTableModel, QModelIndex, QEvent
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap, QTextCharFormat, QTextCursor, QFont, QFontDatabase, QShortcut, QKeySequence, QTextDocument, QAction
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QSplitter, QListWidget, QListWidgetItem, QTableWidget,
    QTableWidgetItem, QHeaderView, QTabWidget, QTextEdit, QPlainTextEdit,
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLineEdit, QCheckBox,
    QFileDialog, QMessageBox, QInputDialog, QProgressBar, QGraphicsView,
    QGraphicsScene, QTableView, QFrame, QAbstractItemView, QStackedWidget, QMenu, QSizePolicy,
)

from .audit_panel import AuditPanel
from .project_picker import ProjectPicker, project_title
from .worker import ProcessBridge
from .branding import BLUE, GOLD, logo_pixmap, app_icon
from .review_widgets import PageCanvas, ReviewTextEdit
from .review_locations import LOCATION_VERSION, finding_rects, page_selections
from .review_risks import RiskPanel, counts as risk_counts
from .risks import visual_label

PROFILES = {
    'general': ('通用脱敏', '检查身份、机构、账号、详细地址及产品和药品名称。日期、金额和行政区划默认保留。'),
    'contract': ('合同审查', '重点核对签约主体、联系人、收付款信息和印章。'),
    'litigation': ('诉讼材料', '重点核对当事人、代理人、案号和证据编号。'),
    'finance': ('金融及银行材料', '重点核对银行账号、客户编号、交易流水号和借款主体。'),
    'labor': ('劳动人事', '重点核对员工姓名、工号、薪资和社保信息。'),
    'diligence': ('尽职调查', '重点核对股东、高管、关联公司和统一社会信用代码。'),
}


def profile_picker():
    combo = QComboBox()
    for key, (label, description) in PROFILES.items():
        combo.addItem(label, key)
        combo.setItemData(combo.count()-1, description, Qt.ItemDataRole.ToolTipRole)
    return combo

KINDS = {'person': '人物', 'organization': '机构', 'id_card': '证件',
         'phone': '电话', 'email': '邮箱', 'bank_account': '账户', 'credit_code': '信用代码',
         'address': '详细地址', 'date': '日期', 'amount': '金额', 'region': '行政区划',
         'product': '产品', 'drug': '药品', 'custom': '自定义'}
STATES = {'imported': '待识别', 'analyzed': '待识别', 'detected': '待复核', 'review': '待复核',
          'reviewed': '已复核', 'confirmed': '已复核', 'ready': '可导出', 'generated': '待导出',
          'exported': '已导出', 'error': '需处理', 'failed': '需处理', 'restored': '已还原'}
STYLE = """
QMainWindow, QDialog { background: #f4f3ef; color: #1d2b40; }
QWidget { font-family: 'Noto Sans SC', 'Microsoft YaHei UI', 'Microsoft YaHei', sans-serif; font-size: 12px; color: #1d2b40; }
QLabel#title { font-size: 23px; font-weight: 700; color: #172c48; }
QLabel#brand { background: #172c48; color: #f4e3ba; border-radius: 10px; font-size: 24px; font-weight: 700; padding: 10px; }
QLabel#subtle { color: #727d8c; }
QLabel#section { font-weight: 700; font-size: 14px; }
QLabel#badge { background: #e6eee8; color: #37644f; border-radius: 10px; padding: 5px 12px; }
QLabel#notice { background: #fff5df; color: #795b25; border-radius: 6px; padding: 8px; }
QFrame#panel { background: #fff; border: 1px solid #e1e4e8; border-radius: 8px; }
QPushButton { background: white; border: 1px solid #d7dde4; border-radius: 5px; padding: 7px 11px; }
QPushButton:hover { background: #eaf0f7; border-color: #8ea3bc; }
QPushButton:disabled { color: #a0a6ad; background: #f0f1f2; border-color: #e3e5e7; }
QPushButton#primary { background: #203c60; color: white; border-color: #203c60; font-weight: 600; }
QPushButton#primary:hover { background: #2f517b; }
QPushButton#primary:disabled { background: #a7b3c0; border-color: #a7b3c0; }
QPushButton#gold { background: #f5ead3; border-color: #d9c28d; color: #6b5121; }
QListWidget, QTableWidget, QTableView, QPlainTextEdit, QTextEdit, QLineEdit, QComboBox {
    background: white; border: 1px solid #dfe3e8; border-radius: 4px; selection-background-color: #dce8f5;
    selection-color: #172c48;
}
QLineEdit, QComboBox { padding: 6px; }
QListWidget::item { padding: 10px 7px; border-bottom: 1px solid #eef0f3; }
QListWidget::item:selected { background: #e7eef7; border-left: 3px solid #3a618b; }
QHeaderView::section { background: #f0f3f6; padding: 7px; border: 0; border-bottom: 1px solid #dfe3e8; font-weight: 600; }
QTabWidget::pane { border: 1px solid #dfe3e8; background: white; }
QTabBar::tab { padding: 9px 14px; background: #edf0f3; color: #647285; }
QTabBar::tab:selected { background: white; color: #1e3b5d; font-weight: 700; }
QSplitter::handle { background: #e6e8eb; width: 3px; }
QProgressBar { border: 0; border-radius: 3px; background: #e1e5ea; max-height: 5px; }
QProgressBar::chunk { background: #b79859; }
QCheckBox { spacing: 6px; }
QGraphicsView { border: 0; background: #e8ebef; }
"""
for _old in ('#172c48','#203c60','#1e3b5d','#1e3b5d'):
    STYLE=STYLE.replace(_old,BLUE)
STYLE=STYLE.replace('#b79859',GOLD).replace('#f4f3ef','#f2f5f7').replace('#f5ead3','#f5eee5')
STYLE+="""
QWidget#appHeader { background: white; border-bottom: 1px solid #dfe7ed; }
QLabel#productName { font-size: 17px; font-weight: 700; }
QLabel#pageTitle { font-size: 23px; font-weight: 700; }
QPushButton#navButton { border: 0; background: transparent; padding: 9px 16px; color: #627381; }
QPushButton#navButton:checked { background: #e7eff4; color: #193B52; font-weight: 700; }
QPushButton#navButton:hover { background: #eef3f6; }
QPushButton#navButton:disabled { color: #a0aab3; }
QPushButton#gold:disabled { color: #a0a6ad; background: #f0f1f2; border-color: #e3e5e7; }
QLabel#notice { border-radius: 4px; padding: 5px 8px; background: #f7f1e7; color: #87673f; }
QListWidget#materialFiles::item { padding: 17px 18px; }
QMenu { background: white; border: 1px solid #dfe7ed; padding: 5px; }
QMenu::item { padding: 8px 24px; }
QMenu::item:selected { background: #e7eff4; }
"""


def button(label, callback=None, primary=False, name=None):
    item = QPushButton(label)
    if callback:
        item.clicked.connect(callback)
    if primary or name:
        item.setObjectName(name or 'primary')
    return item


def issue_text(items):
    return '\n'.join(str(x.get('message', x.get('code', ''))) if isinstance(x, dict) else str(x) for x in (items or []))


def literal_tooltip(text):
    return '<qt>'+html.escape(str(text)).replace('\n','<br>')+'</qt>'


def display_mapping(text):
    """Qt normalizes line endings; retain offsets into the exact stored original."""
    result=[];offsets=[0];i=0
    while i<len(text):
        character=text[i]
        if character=='\r' and text[i:i+2]=='\r\n': i+=2
        else: i+=1
        result.append('\n' if character in '\r\u2028\u2029' else character);offsets.append(i)
    return ''.join(result),offsets


def resegment_parts(original,edited,kind):
    """Resolve literal, ordered parts only when their source positions are unique."""
    lines=[line.strip() for line in edited.splitlines() if line.strip()]
    if not lines:raise ValueError('请至少填写一项，每行填写一个要脱敏的原词。')
    if ''.join(lines)==original:
        result=[];offset=0
        for line in lines:
            result.append({'start':offset,'end':offset+len(line),'kind':kind});offset+=len(line)
        return result
    positions=[]
    for line in lines:
        found=[];position=original.find(line)
        while position>=0:
            found.append(position);position=original.find(line,position+1)
        if not found:raise ValueError('每行必须是原文字面内容，请勿改写、添加或调整顺序。')
        positions.append(found)
    counts=[[1]*len(positions[-1])]
    for index in range(len(lines)-2,-1,-1):
        following=counts[-1];suffix=[0]*(len(following)+1)
        for k in range(len(following)-1,-1,-1):suffix[k]=min(2,suffix[k+1]+following[k])
        counts.append([suffix[bisect_left(positions[index+1],p+len(lines[index]))] for p in positions[index]])
    counts.reverse()
    total=min(2,sum(counts[0]))
    if not total:raise ValueError('各项必须按原文先后顺序填写，不能重叠。')
    if total>1:raise ValueError('原文中存在重复位置，无法唯一定位。请补全相邻原文，或使用“重新选词”直接拖选。')
    result=[];end=0
    for index,line in enumerate(lines):
        start=next(p for p,count in zip(positions[index],counts[index]) if p>=end and count)
        end=start+len(line);result.append({'start':start,'end':end,'kind':kind})
    return result


class CredentialDialog(QDialog):
    def __init__(self, parent=None, creating=True, *, entry=None):
        super().__init__(parent)
        self.setWindowTitle('创建本地事项' if creating else '解锁事项')
        self.setMinimumWidth(430)
        form = QFormLayout(self)
        self.name = QLineEdit()
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.confirm = QLineEdit()
        self.confirm.setEchoMode(QLineEdit.EchoMode.Password)
        self.creating = creating
        if creating:
            form.addRow('事项名称', self.name)
            self.profile = profile_picker()
            self.profile_note = QLabel(PROFILES['general'][1])
            self.profile_note.setObjectName('subtle')
            self.profile_note.setWordWrap(True)
            self.profile.currentIndexChanged.connect(
                lambda: self.profile_note.setText(PROFILES[self.profile.currentData()][1]))
            form.addRow('脱敏模板', self.profile)
            form.addRow('', self.profile_note)
        elif entry and entry.get('code'):
            chosen = QLabel()
            chosen.setTextFormat(Qt.TextFormat.PlainText)
            chosen.setWordWrap(True)
            chosen.setText(project_title(entry) + '  ·  ' + entry['code'][:12])
            form.addRow('所选事项', chosen)
        form.addRow('事项密码', self.password)
        if creating:
            form.addRow('再次输入', self.confirm)
        self.remember = QCheckBox('在本机记住事项名称')
        self.remember.setChecked((entry or {}).get('remember', True))
        form.addRow('', self.remember)
        note = QLabel('同一系统账号可查看记住的名称。共用账号时建议取消勾选。\n打开事项仍需密码。密码无法找回，请妥善保管。')
        note.setWordWrap(True)
        note.setObjectName('subtle')
        form.addRow(note)
        self.error = QLabel()
        self.error.setStyleSheet('color:#a5433a;')
        form.addRow(self.error)
        controls = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        controls.button(QDialogButtonBox.StandardButton.Ok).setText('创建事项' if creating else '解锁')
        controls.button(QDialogButtonBox.StandardButton.Cancel).setText('取消')
        controls.accepted.connect(self.validate)
        controls.rejected.connect(self.reject)
        form.addRow(controls)

    def validate(self):
        if self.creating and not self.name.text().strip():
            self.error.setText('请填写事项名称。')
        elif not self.password.text():
            self.error.setText('请输入密码。')
        elif self.creating and self.password.text() != self.confirm.text():
            self.error.setText('两次输入的密码不一致。')
        else:
            self.accept()


class ReviewNotice(QLabel):
    """Keep the document strip to one line even for a long list of OCR warnings."""

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor('#f7f1e7'))
        painter.setPen(QColor('#795b25'))
        area = self.rect().adjusted(8, 0, -8, 0)
        value = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, max(0, area.width()))
        painter.drawText(area, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, value)
        painter.end()

    def mousePressEvent(self, event):
        message = QMessageBox(self)
        message.setWindowTitle('材料处理说明')
        message.setTextFormat(Qt.TextFormat.PlainText)
        message.setText(self.text().replace('  ·  ', '\n'))
        message.exec()


class ResegmentDialog(QDialog):
    def __init__(self,original,kind,parent=None):
        super().__init__(parent);self.original=original;self.parts=[]
        self.setWindowTitle('拆分 / 修正选区');self.resize(580,530)
        layout=QVBoxLayout(self)
        self.source_label=QLabel(original);self.source_label.setTextFormat(Qt.TextFormat.PlainText)
        self.source_label.setWordWrap(True);self.source_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(QLabel('当前原词'));layout.addWidget(self.source_label)
        note=QLabel('每行一项，在需要拆分的位置按 Enter。可以省略不需要隐藏的连接词；每项必须来自原文字面，且能按顺序唯一定位。')
        note.setWordWrap(True);note.setObjectName('subtle');layout.addWidget(note)
        self.editor=QPlainTextEdit();self.editor.setPlainText(original);self.editor.setMaximumHeight(160);layout.addWidget(self.editor)
        row=QHBoxLayout();row.addWidget(QLabel('统一类型'))
        self.kind_picker=QComboBox()
        for key,label in KINDS.items():self.kind_picker.addItem(label,key)
        self.kind_picker.setCurrentIndex(max(0,self.kind_picker.findData(kind)));row.addWidget(self.kind_picker,1);layout.addLayout(row)
        self.preview=QTableWidget(0,2);self.preview.setHorizontalHeaderLabels(['将生成的脱敏项','类型'])
        self.preview.horizontalHeader().setSectionResizeMode(0,QHeaderView.ResizeMode.Stretch)
        self.preview.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers);self.preview.verticalHeader().hide();layout.addWidget(self.preview,1)
        self.error=QLabel();self.error.setWordWrap(True);self.error.setStyleSheet('color:#a5433a');layout.addWidget(self.error)
        controls=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
        self.apply_btn=controls.button(QDialogButtonBox.StandardButton.Ok);self.apply_btn.setText('提交重标')
        controls.button(QDialogButtonBox.StandardButton.Cancel).setText('取消')
        controls.accepted.connect(self.validate);controls.rejected.connect(self.reject);layout.addWidget(controls)
        self.editor.textChanged.connect(self.refresh_preview);self.kind_picker.currentIndexChanged.connect(self.refresh_preview)
        self.refresh_preview()

    def refresh_preview(self):
        self.preview.setRowCount(0)
        try:
            self.parts=resegment_parts(self.original,self.editor.toPlainText(),self.kind_picker.currentData())
        except ValueError as exc:
            self.parts=[];self.error.setText(str(exc));self.apply_btn.setEnabled(False);return
        self.error.setText('');self.apply_btn.setEnabled(True)
        for row,part in enumerate(self.parts):
            self.preview.insertRow(row)
            self.preview.setItem(row,0,QTableWidgetItem(self.original[part['start']:part['end']]))
            self.preview.setItem(row,1,QTableWidgetItem(KINDS.get(part['kind'],part['kind'])))

    def validate(self):
        self.refresh_preview()
        if self.parts:self.accept()


class PagePane(QWidget):
    page_changed = Signal(int)
    zoom_requested = Signal(float)
    fit_requested = Signal(str)
    def __init__(self, title, parent=None):
        super().__init__(parent)
        self.pages = []
        self.index = 0
        self.current_path = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)
        bar = QHBoxLayout()
        self.title = QLabel(title)
        self.title.setObjectName('section')
        bar.addWidget(self.title)
        bar.addStretch()
        layout.addLayout(bar)
        self.zoom_tools = QWidget()
        bar.addWidget(self.zoom_tools)
        bar = QHBoxLayout(self.zoom_tools)
        bar.setContentsMargins(0,0,0,0)
        bar.addWidget(button('−', lambda: self.zoom_requested.emit(.8)))
        bar.addWidget(button('+', lambda: self.zoom_requested.emit(1.25)))
        bar.addWidget(button('宽度', lambda: self.fit_requested.emit('width')))
        bar.addWidget(button('整页', lambda: self.fit_requested.emit('page')))
        self.canvas = PageCanvas()
        layout.addWidget(self.canvas, 1)
        pager = QHBoxLayout()
        pager.addStretch()
        self.prev_page = button('上一页', lambda: self.go(self.index - 1))
        pager.addWidget(self.prev_page)
        self.counter = QLabel('0 / 0')
        pager.addWidget(self.counter)
        self.next_page = button('下一页', lambda: self.go(self.index + 1))
        pager.addWidget(self.next_page)
        pager.addStretch()
        layout.addLayout(pager)

    def set_pages(self, pages):
        self.pages = pages or []
        self.prev_page.setVisible(len(self.pages)>1)
        self.next_page.setVisible(len(self.pages)>1)
        self.go(min(self.index, max(0, len(self.pages) - 1)), emit=False)

    def go(self, index, emit=True):
        if self.pages and 0 <= index < len(self.pages):
            self.index = index
            path=self.pages[index]['path']
            if path!=self.current_path:
                self.canvas.show_image(path);self.current_path=path
            self.counter.setText(f'{index + 1} / {len(self.pages)}')
            if emit: self.page_changed.emit(index)
        elif not self.pages:
            self.index = 0
            self.current_path = None
            self.canvas.show_image(None)
            self.counter.setText('0 / 0')


class SheetModel(QAbstractTableModel):
    """Sparse model: preview stays responsive without dropping hidden/far-away cells."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.cells = {}
        self.review_cells = {}
        self.rows = self.cols = 0

    def load(self, segments):
        self.beginResetModel()
        self.cells, self.rows, self.cols = {}, 0, 0
        for seg in segments:
            loc = seg.get('location', {})
            if loc.get('comment'):
                continue
            match = re.fullmatch(r'\$?([A-Za-z]+)\$?(\d+)', str(loc.get('cell', '')))
            if not match:
                continue
            col = 0
            for c in match.group(1).upper():
                col = col * 26 + ord(c) - 64
            row = int(match.group(2))
            self.cells[row - 1, col - 1] = str(seg.get('text', ''))
            self.rows, self.cols = max(self.rows, row), max(self.cols, col)
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else self.rows

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else self.cols

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        items=[f for f in self.review_cells.get((index.row(),index.column()),[]) if f.get('enabled',True) and not f.get('superseded')]
        if role==Qt.ItemDataRole.BackgroundRole and items:
            return QColor('#e8d4ac')
        if role==Qt.ItemDataRole.ToolTipRole and items:
            return literal_tooltip('\n'.join(f.get('tooltip',f.get('original','')) for f in items))
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return self.cells.get((index.row(), index.column()), '')

    def set_review_cells(self,cells):
        self.review_cells=cells
        if self.rows and self.cols:self.dataChanged.emit(self.index(0,0),self.index(self.rows-1,self.cols-1),[Qt.ItemDataRole.BackgroundRole,Qt.ItemDataRole.ToolTipRole])

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Vertical:
            return str(section + 1)
        value, name = section + 1, ''
        while value:
            value, digit = divmod(value - 1, 26)
            name = chr(65 + digit) + name
        return name


class MainWindow(QMainWindow):
    def __init__(self, bridge=None):
        super().__init__()
        self.setWindowTitle('准典 · 本地脱敏 · 开源版（试用）')
        self.setWindowIcon(app_icon())
        self.resize(1520, 950)
        self.setMinimumSize(960, 600)
        self.bridge = bridge if bridge is not None else ProcessBridge()
        self.state = {'documents': [], 'entities': []}
        self.current_id = None
        self.pending = deque()
        self.active = None
        self.last_failed = None
        self.credentials = None
        self.reopen = None
        self.auto_preview_ids = set()
        self.restored = None
        self.rendering = False
        self.worker_ready = False
        self.checking_resources = False
        self.text_spans = []
        self.text_span_by_id = {}
        self.focus_mode = False
        self.auto_focused = False
        self.last_text_document = None
        self.selected_finding_id = None
        self.selected_entity_id = None
        self.hovered_finding_id = None
        self.prepared_review_ids = set()
        self.location_cache = {}
        self.entity_index = {}
        self.current_page = 'materials'
        self._build()
        QShortcut(QKeySequence('F11'), self, activated=self.toggle_fullscreen)
        QShortcut(QKeySequence('Escape'), self, activated=self.leave_focus)
        QShortcut(QKeySequence('F8'), self, activated=lambda: self.step_risk(1))
        QShortcut(QKeySequence('Shift+F8'), self, activated=lambda: self.step_risk(-1))
        QShortcut(QKeySequence(QKeySequence.StandardKey.Find), self, activated=self.focus_search)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(100)
        self.sync_enabled()

    def _build(self):
        root = QWidget()
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        self.outer_layout=outer
        outer.setContentsMargins(10, 0, 10, 6)
        outer.setSpacing(6)
        self.header_host = QWidget()
        self.header_host.setObjectName('appHeader')
        self.header_host.setFixedHeight(58)
        header = QHBoxLayout(self.header_host)
        header.setContentsMargins(8,4,8,4)
        header.setSpacing(12)
        self.logo_label = QLabel()
        self.logo_label.setPixmap(logo_pixmap(40,44))
        self.logo_label.setFixedSize(42,46)
        self.logo_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header.addWidget(self.logo_label)
        title = QLabel('准典本地脱敏 · 开源版')
        title.setObjectName('productName')
        header.addWidget(title)
        header.addSpacing(12)
        for key,label in [('materials','事项与材料'),('review','脱敏复核'),('restore','返回稿还原')]:
            nav=button(label,lambda checked=False,p=key:self.navigate(p))
            nav.setCheckable(True);nav.setObjectName('navButton');nav.setMinimumWidth(112)
            setattr(self,'nav_'+key,nav);header.addWidget(nav)
        header.addStretch()
        self.project_label = QLabel('尚未打开事项')
        self.project_label.setTextFormat(Qt.TextFormat.PlainText)
        self.project_label.setObjectName('subtle')
        self.project_label.setFixedWidth(180)
        self.project_label.setSizePolicy(QSizePolicy.Policy.Fixed,QSizePolicy.Policy.Preferred)
        header.addWidget(self.project_label)
        self.more_btn=button('更多')
        menu=QMenu(self.more_btn)
        self.backup_btn=QAction('加密备份事项',self);self.backup_btn.triggered.connect(self.backup)
        self.lock_btn=QAction('锁定事项',self);self.lock_btn.triggered.connect(self.lock)
        self.resource_btn=QAction('检查离线资源',self);self.resource_btn.triggered.connect(self.show_resources)
        menu.addAction(self.backup_btn);menu.addAction(self.lock_btn);menu.addSeparator();menu.addAction(self.resource_btn)
        self.more_btn.setMenu(menu);header.addWidget(self.more_btn)
        outer.addWidget(self.header_host)
        self.page_stack=QStackedWidget()
        outer.addWidget(self.page_stack,1)
        self._build_left()
        self.review_page=QWidget()
        review_layout=QVBoxLayout(self.review_page);review_layout.setContentsMargins(0,0,0,0)
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        review_layout.addWidget(self.splitter)
        self._build_center()
        self._build_right()
        self.splitter.setSizes([1100,310]);self.splitter.setStretchFactor(0,1)
        self.right_panel.hide()
        self.page_stack.addWidget(self.review_page)
        self._build_restore()
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.hide()
        outer.addWidget(self.progress)
        bottom = QHBoxLayout()
        self.status_label = QLabel('正在启动本地处理进程…')
        self.status_label.setObjectName('subtle')
        self.status_label.setMinimumWidth(0)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        bottom.addWidget(self.status_label, 1)
        self.retry_btn = button('重试', self.retry)
        self.retry_btn.hide()
        self.cancel_btn = button('取消当前任务', self.cancel_work)
        self.cancel_btn.hide()
        bottom.addWidget(self.retry_btn)
        bottom.addWidget(self.cancel_btn)
        outer.addLayout(bottom)
        self.navigate('materials')

    def _panel(self):
        panel = QFrame()
        panel.setObjectName('panel')
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(4)
        self.splitter.addWidget(panel)
        return panel, layout

    def _build_left(self):
        self.materials_page=QWidget()
        layout=QVBoxLayout(self.materials_page);layout.setContentsMargins(20,14,20,14);layout.setSpacing(14)
        self.left_panel=self.materials_page
        heading=QHBoxLayout()
        title=QLabel('事项与材料');title.setObjectName('pageTitle');heading.addWidget(title)
        heading.addStretch()
        self.new_btn=button('新建事项',self.new_project,primary=True)
        self.open_btn=button('打开事项',self.open_project)
        heading.addWidget(self.new_btn);heading.addWidget(self.open_btn);layout.addLayout(heading)
        self.count_label = QLabel('新建或打开一个本地加密事项')
        self.count_label.setObjectName('subtle')
        self.count_label.setWordWrap(True)
        layout.addWidget(self.count_label)
        actions=QHBoxLayout()
        self.import_btn = button('＋ 导入文件', self.import_files, primary=True)
        self.paste_btn = button('粘贴提问 / 文本', self.paste_text)
        self.detect_all_btn = button('批量识别', self.detect_all)
        actions.addWidget(self.import_btn);actions.addWidget(self.paste_btn);actions.addWidget(self.detect_all_btn)
        actions.addStretch()
        self.review_enter_btn=button('开始复核',self.begin_review,primary=True)
        actions.addWidget(self.review_enter_btn);layout.addLayout(actions)
        self.files = QListWidget()
        self.files.setObjectName('materialFiles')
        self.files.currentItemChanged.connect(self.select_document)
        self.files.itemDoubleClicked.connect(lambda item:self.navigate('review'))
        layout.addWidget(self.files, 1)
        self.materials_empty=QWidget(self.files.viewport())
        self.materials_empty.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        empty_layout=QVBoxLayout(self.materials_empty);empty_layout.addStretch()
        self.empty_logo=QLabel();self.empty_logo.setPixmap(logo_pixmap(90,114))
        self.empty_logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(self.empty_logo)
        self.empty_note=QLabel('创建或打开事项后，导入需要脱敏的材料')
        self.empty_note.setObjectName('subtle');self.empty_note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addSpacing(14);empty_layout.addWidget(self.empty_note);empty_layout.addStretch()
        self.files.viewport().installEventFilter(self)
        note = QLabel('原件和还原字典保存在本机。对外只发送核对过的脱敏稿。')
        note.setObjectName('subtle')
        note.setWordWrap(True)
        layout.addWidget(note)
        self.page_stack.addWidget(self.materials_page)

    def _build_center(self):
        self.center_panel, layout = self._panel()
        viewbar = QHBoxLayout()
        self.document_picker=QComboBox()
        self.document_picker.setMinimumWidth(180);self.document_picker.setMaximumWidth(340)
        self.document_picker.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)
        self.document_picker.currentIndexChanged.connect(self.pick_document)
        viewbar.addWidget(self.document_picker,2)
        self.files_toggle = button('材料列表', self.toggle_files)
        self.files_toggle.hide()
        self.findings_toggle = button('敏感项 / 图像', self.toggle_findings)
        self.risk_toggle = button('风险复核', self.open_risks, name='gold')
        self.focus_btn = button('专注对照', self.toggle_focus)
        self.focus_btn.hide()
        self.fullscreen_btn = button('全屏 F11', self.toggle_fullscreen)
        self.doc_label = QLabel('选择材料，开始本地处理')
        self.doc_label.hide()
        self.issue_label = ReviewNotice('导入材料后，先识别敏感项，再逐项复核。')
        self.issue_label.setTextFormat(Qt.TextFormat.PlainText)
        self.issue_label.setMinimumWidth(40)
        self.issue_label.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        self.issue_label.setObjectName('notice')
        self.issue_label.setMaximumHeight(34)
        self.issue_label.setCursor(Qt.CursorShape.PointingHandCursor)
        viewbar.addWidget(self.issue_label,3)
        self.audit_toggle = button('复查', self.open_audit, name='gold')
        self.audit_toggle.setToolTip('定位同词漏选、图片残留及导出问题')
        viewbar.addWidget(self.audit_toggle)
        viewbar.addWidget(self.risk_toggle)
        viewbar.addWidget(self.findings_toggle)
        self.sync_pages = QCheckBox('同步');self.sync_pages.setChecked(True)
        self.sync_pages.setToolTip('左右同步翻页、滚动和缩放。排版不同时可取消勾选，单独对照。')
        viewbar.addWidget(self.sync_pages);viewbar.addWidget(self.fullscreen_btn)
        layout.addLayout(viewbar)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        page_tab = QWidget()
        pages_layout = QHBoxLayout(page_tab)
        pages_layout.setContentsMargins(0, 0, 0, 0)
        self.original_page, self.result_page = PagePane('原件页面'), PagePane('实际脱敏成果')
        self.original_page.canvas.region_selected.connect(self.page_dragged)
        self.original_page.page_changed.connect(lambda index:self.page_changed(self.original_page,self.result_page,index))
        self.result_page.page_changed.connect(lambda index:self.page_changed(self.result_page,self.original_page,index))
        for pane, other in ((self.original_page,self.result_page),(self.result_page,self.original_page)):
            pane.canvas.verticalScrollBar().valueChanged.connect(
                lambda value,p=pane,o=other:self.scroll_pages(p,o,value))
            pane.zoom_requested.connect(lambda factor,p=pane,o=other:self.zoom_pages(p,o,factor))
            pane.fit_requested.connect(lambda mode,p=pane,o=other:self.fit_pages(p,o,mode))
        pages_layout.addWidget(self.original_page)
        pages_layout.addWidget(self.result_page)
        self.tabs.addTab(page_tab, '原文档复核')
        text_tab = QWidget()
        text_layout = QVBoxLayout(text_tab)
        self.segments = QComboBox()
        self.segments.currentIndexChanged.connect(self.select_segment)
        self.segments.hide()  # Retained as a navigation index, never a sentence-at-a-time editor.
        searchbar = QHBoxLayout()
        find_key = QKeySequence(QKeySequence.StandardKey.Find).toString(QKeySequence.SequenceFormat.NativeText)
        self.search_input = QLineEdit();self.search_input.setPlaceholderText(f'搜索全文，Enter 查找下一处（{find_key}）')
        self.search_input.returnPressed.connect(self.find_text)
        searchbar.addWidget(self.search_input,1)
        for name,callback in [('上一处',lambda:self.find_text(backward=True)), ('下一处',self.find_text)]:
            jump=button(name,callback)
            jump.hide()
            self.search_input.textChanged.connect(lambda text,b=jump:b.setVisible(bool(text)))
            searchbar.addWidget(jump)
        self.search_count = QLabel();searchbar.addWidget(self.search_count)
        text_layout.addLayout(searchbar)
        markbar = QHBoxLayout()
        self.manual_kind = QComboBox()
        for key,label in KINDS.items(): self.manual_kind.addItem(label,key)
        markbar.addWidget(self.manual_kind)
        self.mark_selection_btn=button('标记选中文字',self.add_finding,primary=True)
        self.mark_all_btn=button('标记全文相同原词',self.mark_all_occurrences)
        markbar.addWidget(self.mark_selection_btn);markbar.addWidget(self.mark_all_btn)
        self.text_location=QLabel('可连续阅读、跨段拖选，不必逐句切换。');self.text_location.setObjectName('subtle')
        markbar.addWidget(self.text_location,1);text_layout.addLayout(markbar)
        self.original_text = ReviewTextEdit()
        self.original_text.setReadOnly(True)
        self.original_text.setPlaceholderText('全文连续显示；选中需要隐藏的文字后直接标记。')
        self.original_text.setStyleSheet('QTextEdit {font-size:16px; padding:14px;}')
        for control in (self.manual_kind,self.mark_selection_btn,self.mark_all_btn):
            control.hide()
            self.original_text.copyAvailable.connect(control.setVisible)
        self.original_text.cursorPositionChanged.connect(self.text_cursor_changed)
        for source in (self.original_text,self.original_page.canvas):
            source.finding_hovered.connect(self.hover_review_finding)
            source.finding_clicked.connect(self.select_review_finding)
            source.finding_action.connect(self.review_finding_action)
        self.result_text = QPlainTextEdit()
        self.result_text.setReadOnly(True)
        self.result_text.setStyleSheet('QPlainTextEdit {font-size:16px; padding:14px;}')
        self.result_text.setPlaceholderText('生成候选成果后，显示实际脱敏文本。')
        text_split = QSplitter(Qt.Orientation.Horizontal)
        text_split.addWidget(self.original_text)
        text_split.addWidget(self.result_text)
        text_layout.addWidget(text_split, 1)
        self.tabs.addTab(text_tab, '纯文字复核')
        sheet_tab = QWidget()
        sheet_layout = QVBoxLayout(sheet_tab)
        self.sheet_picker = QComboBox()
        self.sheet_picker.currentTextChanged.connect(self.select_sheet)
        sheet_bar = QHBoxLayout()
        sheet_bar.addWidget(self.sheet_picker, 1)
        self.column_hint = QLabel('请选择原表中的一列')
        self.column_hint.setObjectName('subtle')
        sheet_bar.addWidget(self.column_hint)
        self.mark_accounts = button('整列标记账号', lambda: self.review_account_column(True))
        self.keep_accounts = button('整列取消账号标记', lambda: self.review_account_column(False))
        for control in (self.mark_accounts, self.keep_accounts):
            control.setToolTip('仅操作当前工作表选中列的账号，含隐藏行。')
            sheet_bar.addWidget(control)
        sheet_layout.addLayout(sheet_bar)
        sheet_pair = QSplitter(Qt.Orientation.Horizontal)
        self.source_sheet_model, self.target_sheet_model = SheetModel(), SheetModel()
        for title, model in [('原工作表（含隐藏单元格）', self.source_sheet_model), ('脱敏静态副本', self.target_sheet_model)]:
            host, box = QWidget(), QVBoxLayout()
            host.setLayout(box)
            box.addWidget(QLabel(title))
            table = QTableView()
            table.setModel(model)
            table.setAlternatingRowColors(True)
            table.horizontalHeader().setDefaultSectionSize(140)
            table.setWordWrap(False)
            table.clicked.connect(lambda idx, m=model: self.sheet_clicked(idx, m))
            if model is self.source_sheet_model:
                self.source_sheet_table=table
                table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
                table.selectionModel().currentChanged.connect(self.sync_column_tools)
                table.horizontalHeader().sectionClicked.connect(self.select_source_column)
                table.setMouseTracking(True)
                table.entered.connect(self.sheet_hovered)
                table.viewport().installEventFilter(self)
            box.addWidget(table, 1)
            sheet_pair.addWidget(host)
        sheet_layout.addWidget(sheet_pair)
        self.tabs.addTab(sheet_tab, '表格对照')
        self.review_toolbar=QWidget()
        toolbar = QHBoxLayout(self.review_toolbar);toolbar.setContentsMargins(0,0,0,0)
        self.detect_btn = button('开始识别', self.detect_current,primary=True)
        self.enhance_btn = button('增强识别', self.enhance_current)
        self.word_select_btn = button('拖选文字')
        self.word_select_btn.setCheckable(True)
        self.word_select_btn.toggled.connect(self.toggle_word_selection)
        self.word_select_btn.setToolTip('在原件拖选文字并检查选区，适合有准确文字位置的页面。')
        self.frame_btn = button('框选遮蔽')
        self.frame_btn.setCheckable(True)
        self.frame_btn.toggled.connect(self.toggle_frame)
        self.frame_btn.setToolTip('直接遮蔽图像区域。要保留文字的还原能力，请使用“拖选文字”。')
        tools_btn=button('工具');tools_menu=QMenu(tools_btn)
        self.tools_btn = tools_btn
        self.redetect = tools_menu.addAction('重新识别本文件', self.detect_current)
        for attr,label,callback in [('selection_help_btn','选词说明',self.selection_help),('undo_frame_btn','撤销上次框选',self.undo_region),('edit_text_btn','纠正 OCR 文字',self.correct_text),('recalculate_btn','本地重算表格',self.recalculate),('copy_btn','复制脱敏文本',self.copy_candidate),('discard_enhancement','放弃未完成的增强识别',self.return_to_standard)]:
            action=QAction(label,self);action.triggered.connect(callback);setattr(self,attr,action);tools_menu.addAction(action)
        tools_btn.setMenu(tools_menu)
        for b in (self.word_select_btn,self.frame_btn,self.enhance_btn,tools_btn):toolbar.addWidget(b)
        toolbar.addStretch()
        self.resolve_btn = button('查看待处理项', self.resolve_next, primary=True)
        self.confirm_btn = button('确认复核并生成预览', self.confirm_preview,primary=True)
        self.generate_btn = button('生成并检查成果', self.generate, primary=True)
        self.export_btn = button('导出脱敏成果', self.export_candidate, primary=True)
        for b in (self.detect_btn,self.resolve_btn,self.confirm_btn,self.generate_btn,self.export_btn):
            toolbar.addWidget(b)
        self.tabs.currentChanged.connect(self.sync_view_controls)
        self.sync_pages.toggled.connect(self.sync_view_controls)
        self.sync_pages.toggled.connect(self.align_pages)
        self.tabs.tabBar().setAutoHide(True)
        layout.addWidget(self.review_toolbar)

    def _build_restore(self):
        self.restore_page=QWidget()
        layout=QVBoxLayout(self.restore_page);layout.setContentsMargins(8,8,8,8);layout.setSpacing(8)
        self.restore_toolbar=QWidget();bar=QHBoxLayout(self.restore_toolbar);bar.setContentsMargins(0,0,0,0)
        title=QLabel('返回稿还原');title.setObjectName('section');bar.addWidget(title)
        note=QLabel('导入准典返回稿，检查匹配结果后保存到本机。');note.setObjectName('subtle');bar.addWidget(note,1)
        self.restore_btn=button('导入 AI 返回稿',self.restore_file,primary=True)
        self.save_restore_btn=button('保存还原稿',self.save_restored,name='gold')
        bar.addWidget(self.restore_btn);bar.addWidget(self.save_restore_btn);layout.addWidget(self.restore_toolbar)
        self.restored_text = QPlainTextEdit()
        self.restored_text.setReadOnly(True)
        self.restored_text.setStyleSheet('QPlainTextEdit {font-size:16px; padding:14px;}')
        self.restored_text.setPlaceholderText('使用右上方“导入 AI 返回稿”，查看恢复后的内容与占位符异常。\n\n还原使用当前事项的字典，请先确认顶部事项名称。')
        self.restore_views = QTabWidget()
        self.restore_views.addTab(self.restored_text, '文字与异常')
        self.restored_page = PagePane('实际还原文件')
        self.restored_page.canvas.fit_mode='page'
        self.restored_page.zoom_requested.connect(self.restored_page.canvas.zoom)
        self.restored_page.fit_requested.connect(lambda mode:self.restored_page.canvas.fit_width() if mode=='width' else self.restored_page.canvas.fit())
        self.restore_views.addTab(self.restored_page, '页面预览')
        restore_sheet_host = QWidget();restore_sheet_layout = QVBoxLayout(restore_sheet_host)
        self.restore_sheet_picker = QComboBox();self.restore_sheet_picker.currentTextChanged.connect(self.select_restored_sheet)
        restore_sheet_layout.addWidget(self.restore_sheet_picker)
        self.restore_sheet_model = SheetModel();restore_sheet_table = QTableView()
        restore_sheet_table.setModel(self.restore_sheet_model);restore_sheet_table.horizontalHeader().setDefaultSectionSize(150)
        restore_sheet_layout.addWidget(restore_sheet_table)
        self.restore_views.addTab(restore_sheet_host, '表格预览')
        layout.addWidget(self.restore_views,1);self.page_stack.addWidget(self.restore_page)

    def _build_right(self):
        panel, layout = self._panel()
        self.right_panel = panel
        panel.setMinimumWidth(310)
        self.inspector_title = QLabel('敏感项与替换字典')
        self.inspector_title.setObjectName('section')
        layout.addWidget(self.inspector_title)
        self.entity_detail=QLabel('点击原文标记，查看同项信息与全部出现位置。')
        self.entity_detail.setTextFormat(Qt.TextFormat.PlainText)
        self.entity_detail.setWordWrap(True);self.entity_detail.setMaximumHeight(78)
        self.entity_detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.entity_detail)
        actionbar=QHBoxLayout()
        self.toggle_here_btn=button('取消此处',lambda:self.toggle_finding_scope('here'))
        self.scope_btn=button('同项批量处理');scope_menu=QMenu(self.scope_btn)
        self.scope_actions=[]
        for scope,label in [('document','本文件'),('project','本事项')]:
            for enabled,verb in [(False,'取消'),(True,'恢复')]:
                action=QAction(verb+label+'同项',self)
                action.triggered.connect(lambda checked=False,s=scope,e=enabled:self.toggle_finding_scope(s,e))
                scope_menu.addAction(action);self.scope_actions.append(action)
        self.scope_btn.setMenu(scope_menu);actionbar.addWidget(self.toggle_here_btn);actionbar.addWidget(self.scope_btn)
        layout.addLayout(actionbar)
        editbar=QHBoxLayout()
        self.resegment_btn=button('拆分 / 修正选区',self.resegment_finding)
        self.reselect_btn=button('重新选词',self.reselect_finding)
        editbar.addWidget(self.resegment_btn);editbar.addWidget(self.reselect_btn);layout.addLayout(editbar)
        self.inspector_tabs=QTabWidget();layout.addWidget(self.inspector_tabs,1)
        self.inspector_tabs.setStyleSheet('QTabBar::tab { padding: 8px 9px; }')
        findings_host=QWidget();finding_layout=QVBoxLayout(findings_host);finding_layout.setContentsMargins(4,6,4,4)
        self.profile = profile_picker()
        self.profile.activated.connect(self.change_profile)
        row = QHBoxLayout()
        row.addWidget(QLabel('脱敏模板'))
        row.addWidget(self.profile, 1)
        finding_layout.addLayout(row)
        self.policy_date = QCheckBox('同时隐藏日期')
        self.policy_amount = QCheckBox('同时隐藏金额')
        self.policy_region = QCheckBox('同时隐藏行政区划')
        flags = QHBoxLayout()
        flags.addWidget(QLabel('另隐藏'))
        for box, title in zip((self.policy_date,self.policy_amount,self.policy_region),('日期','金额','行政区划')):
            box.setText(title)
            flags.addWidget(box)
            box.toggled.connect(self.change_policy)
        finding_layout.addLayout(flags)
        self.finding_count=QLabel('识别后显示待复核内容');self.finding_count.setObjectName('subtle')
        finding_layout.addWidget(self.finding_count)
        self.findings=QTableWidget(0,3);self.findings.setHorizontalHeaderLabels(['替换','原词','类型'])
        # ResizeToContents scans thousands of account rows on each update of a visible table.
        self.findings.horizontalHeader().setSectionResizeMode(0,QHeaderView.ResizeMode.Fixed)
        self.findings.setColumnWidth(0, 46)
        self.findings.horizontalHeader().setSectionResizeMode(1,QHeaderView.ResizeMode.Stretch)
        self.findings.horizontalHeader().setSectionResizeMode(2,QHeaderView.ResizeMode.Fixed)
        self.findings.setColumnWidth(2, 72)
        self.findings.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.findings.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.findings.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers);self.findings.verticalHeader().hide()
        self.findings.itemChanged.connect(self.finding_changed);self.findings.itemSelectionChanged.connect(self.locate_finding)
        finding_layout.addWidget(self.findings,1);self.inspector_tabs.addTab(findings_host,'识别清单')
        positions_host=QWidget();positions=QVBoxLayout(positions_host);positions.setContentsMargins(4,6,4,4)
        self.occurrence_count=QLabel('按实体关联，不合并同名对象');self.occurrence_count.setWordWrap(True);positions.addWidget(self.occurrence_count)
        self.occurrences=QListWidget();self.occurrences.itemClicked.connect(self.locate_occurrence);positions.addWidget(self.occurrences,1)
        pager=QHBoxLayout();self.previous_occurrence_btn=button('上一处',lambda:self.move_occurrence(-1));self.next_occurrence_btn=button('下一处',lambda:self.move_occurrence(1))
        pager.addWidget(self.previous_occurrence_btn);pager.addWidget(self.next_occurrence_btn);positions.addLayout(pager)
        self.inspector_tabs.addTab(positions_host,'同项位置')
        seals_host=QWidget();seals=QVBoxLayout(seals_host);seals.setContentsMargins(4,6,4,4)
        seal_label=QLabel('点击定位印章、条码或未读文字。请在“风险”中确认遮蔽或保留。取消勾选会保留该区域。');seal_label.setWordWrap(True);seals.addWidget(seal_label)
        self.visual_regions=QListWidget();self.visual_regions.itemChanged.connect(self.visual_region_changed)
        self.visual_regions.currentItemChanged.connect(self.locate_visual_region);seals.addWidget(self.visual_regions,1)
        self.visual_detect_btn=button('重新检查印章、条码和文字',self.detect_visuals);seals.addWidget(self.visual_detect_btn)
        self.inspector_tabs.addTab(seals_host,'图像')
        self.risks = RiskPanel()
        self.inspector_tabs.addTab(self.risks, '风险')
        self.risks.locate.connect(self.locate_risk)
        self.risks.decide.connect(self.review)
        self.audit = AuditPanel()
        self.inspector_tabs.addTab(self.audit, '复查')
        self.audit.locate.connect(self.locate_check)
        self.audit.submit.connect(self.review)
        self.token_label=QLabel('选中条目可查看唯一占位符和原文位置。');self.token_label.setWordWrap(True)
        self.token_label.setTextFormat(Qt.TextFormat.PlainText)
        self.token_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse);self.token_label.setObjectName('subtle')
        self.token_label.setMaximumHeight(55);layout.addWidget(self.token_label)
        self.manual_btn=button('＋ 添加脱敏项',self.add_finding)
        self.split_btn=button('同名分开处理',self.split_finding)
        self.link_btn=button('关联全称 / 简称',self.link_entity)
        layout.addWidget(self.manual_btn)
        names = QHBoxLayout()
        names.addWidget(self.split_btn)
        names.addWidget(self.link_btn)
        layout.addLayout(names)
        self.inspector_tabs.currentChanged.connect(self.inspector_changed)

    def eventFilter(self,watched,event):
        if hasattr(self,'files') and watched is self.files.viewport() and event.type()==QEvent.Type.Resize:
            self.materials_empty.setGeometry(self.files.viewport().rect())
        if hasattr(self,'source_sheet_table') and watched is self.source_sheet_table.viewport() and event.type()==QEvent.Type.Leave:
            self.hover_review_finding('')
        return super().eventFilter(watched,event)

    def selected_doc(self):
        return next((d for d in self.state.get('documents', []) if d.get('id') == self.current_id), None)

    def navigate(self,page):
        if page not in ('materials','review','restore'): return False
        if page!='materials' and not self.state.get('project'): return False
        if page=='review' and not self.selected_doc(): return False
        self.current_page=page
        self.page_stack.setCurrentWidget(getattr(self,page+'_page'))
        for key in ('materials','review','restore'):
            getattr(self,'nav_'+key).setChecked(key==page)
        if page=='review':self.ensure_review_locations()
        return True

    def ensure_review_locations(self):
        doc=self.selected_doc() or {}
        metadata = doc.get('metadata',{})
        if (doc.get('kind')=='docx' and (metadata.get('preview_location_version') != LOCATION_VERSION
                or metadata.get('preview_location_status')=='unavailable')
                and doc['id'] not in self.prepared_review_ids):
            self.prepared_review_ids.add(doc['id'])
            self.submit('prepare_review',[doc['id']],label='正在准备原文档复核位置…')
        if (self.credentials and doc.get('confirmed') and not doc.get('needs_detection')
                and not doc.get('candidate') and doc['id'] not in self.auto_preview_ids):
            self.auto_preview_ids.add(doc['id'])
            self.submit('generate',[doc['id']],label='复核已保存，正在重新生成并检查预览…',
                        context={'resume_preview':True})

    def pick_document(self,index):
        if self.rendering: return
        ident=self.document_picker.itemData(index)
        if ident:
            self.current_id=ident
            self.files.blockSignals(True)
            for row in range(self.files.count()):
                if self.files.item(row).data(Qt.ItemDataRole.UserRole)==ident:self.files.setCurrentRow(row);break
            self.files.blockSignals(False)
            self.render_document()
            if self.current_page=='review':self.ensure_review_locations()

    def toggle_files(self):
        self.navigate('materials')

    def toggle_findings(self):
        if self.inspector_tabs.currentWidget() in (self.risks,self.audit):
            self.inspector_tabs.setCurrentIndex(0)
            self.right_panel.show()
        else:
            self.right_panel.setVisible(self.right_panel.isHidden())
        self.focus_mode=self.right_panel.isHidden()

    def inspector_changed(self, *_):
        risk_view = self.inspector_tabs.currentWidget() in (self.risks, self.audit)
        self.inspector_title.setText('同词与导出复查' if self.inspector_tabs.currentWidget() == self.audit
                                     else '风险复核' if risk_view else '敏感项与替换字典')
        self.sync_entity_controls()
        if not risk_view:
            self.highlight_regions()

    def sync_entity_controls(self):
        index = self.inspector_tabs.currentIndex()
        selected = self.finding_by_id(self.selected_finding_id) or {}
        active = index in (0,1) and bool(selected)
        editable = active and not selected.get('superseded')
        self.entity_detail.setVisible(index in (0,1))
        self.toggle_here_btn.setVisible(editable)
        self.scope_btn.setVisible(editable)
        self.resegment_btn.setVisible(editable and selected.get('enabled',True))
        self.reselect_btn.setVisible(active and (not editable or not selected.get('enabled',True)))
        self.token_label.setVisible(active)
        self.manual_btn.setVisible(index == 0 and not active and self.tabs.currentIndex() != 1)
        self.split_btn.setVisible(editable and index == 1)
        self.link_btn.setVisible(editable and index == 1)

    def sync_view_controls(self, *_):
        if not hasattr(self, 'inspector_tabs'):
            return
        showing_page = self.tabs.currentIndex() == 0 and bool(self.original_page.pages)
        self.result_page.setVisible(bool(self.result_page.pages))
        self.sync_pages.setVisible(showing_page and bool(self.result_page.pages))
        shared = self.sync_pages.isChecked()
        self.result_page.zoom_tools.setVisible(not shared)
        separate = len(self.result_page.pages)>1 and (not shared or len(self.result_page.pages)!=len(self.original_page.pages))
        for btn in (self.result_page.prev_page,self.result_page.next_page):
            btn.setVisible(separate)
        self.word_select_btn.setVisible(showing_page)
        page = self.original_page.pages[self.original_page.index] if showing_page else {}
        self.frame_btn.setVisible(showing_page and
            (bool(page.get('media')) or (self.selected_doc() or {}).get('kind') in ('pdf','image')))
        if not showing_page:
            self.word_select_btn.setChecked(False)
            self.frame_btn.setChecked(False)
        self.sync_entity_controls()

    def begin_review(self):
        if self.navigate('review') and (self.selected_doc() or {}).get('needs_detection') and self.detect_btn.isEnabled():
            self.detect_current()

    def confirm_preview(self):
        if self.current_id and self.confirm_btn.isEnabled():
            self.submit('update_review', [self.current_id, {'confirm':True}],
                        label='正在保存复核结果…', context={'preview':True})

    def resolve_next(self):
        doc = self.selected_doc() or {}
        if risk_counts(doc)[2]:
            self.risks.only_open.setChecked(True)
            if self.risks.items.count():
                self.locate_risk(*self.risks.items.item(0).data(Qt.ItemDataRole.UserRole))
        elif any(not r.get('reviewed') for r in doc.get('visual_regions', [])):
            self.right_panel.show()
            self.focus_mode = False
            self.inspector_tabs.setCurrentIndex(2)
        else:
            self.open_audit()

    def open_audit(self):
        self.right_panel.show()
        self.focus_mode = False
        self.inspector_tabs.setCurrentWidget(self.audit)
        if self.audit.list.count():
            self.audit.search.clear()
            self.audit.list.setCurrentRow(0)

    def locate_check(self, row):
        if self.rendering:
            return
        doc = self.selected_doc() or {}
        idx = row.get('page')
        if row.get('media'):
            idx = next((i for i,p in enumerate(doc.get('pages', []))
                        if p.get('media') == row['media']), None)
        if isinstance(idx,int) and 0 <= idx < len(self.original_page.pages) and row.get('bbox'):
            self.original_page.go(idx)
            self.tabs.setCurrentIndex(0)
            self.original_page.canvas.highlight([row['bbox']], reveal=True)
            self.result_page.canvas.highlight([row['bbox']] if self.sync_pages.isChecked()
                                              and not row.get('media') else [])
        elif row.get('segment_id'):
            self.locate_selected_finding(row)
            if self.tabs.currentIndex() == 0:
                boxes = self.finding_locations(doc,row)
                self.original_page.canvas.highlight([v['bbox'] for v in boxes
                    if v['page'] == self.original_page.index], reveal=True)
        elif row.get('cell'):
            self.tabs.setCurrentIndex(2)
            self.sheet_picker.setCurrentText(row.get('sheet',''))
        else:
            self.status_label.setText(row['reason'])

    def open_risks(self):
        if self.inspector_tabs.currentWidget() == self.risks and not self.right_panel.isHidden():
            self.right_panel.hide()
            self.focus_mode = True
            return
        self.right_panel.show()
        self.focus_mode = False
        self.inspector_tabs.setCurrentWidget(self.risks)
        if self.risks.items.count():
            self.locate_risk(*self.risks.items.item(0).data(Qt.ItemDataRole.UserRole))

    def step_risk(self, step):
        if self.current_page == 'review' and self.risks.isEnabled():
            self.risks.move(step)

    def locate_risk(self, doc_id, risk_id):
        if doc_id != self.current_id:
            index = self.document_picker.findData(doc_id)
            if index < 0:
                return
            self.document_picker.setCurrentIndex(index)
        self.right_panel.show()
        self.focus_mode = False
        self.inspector_tabs.setCurrentWidget(self.risks)
        self.risks.focus_record(doc_id, risk_id)
        doc = self.selected_doc() or {}
        risk = self.risks.records.get((doc_id, risk_id))
        if not risk:
            return
        finding = self.finding_by_id(risk.get('finding_id'))
        if finding:
            self.select_review_finding(finding['id'], locate=True)
            return
        region = next((r for r in doc.get('visual_regions', [])
                       if r['id'] == risk.get('region_id')), risk)
        page = region.get('page')
        if region.get('media'):
            page = next((i for i, p in enumerate(doc.get('pages', []))
                         if p.get('media') == region['media']), None)
        if isinstance(page, int) and 0 <= page < len(self.original_page.pages) and region.get('bbox'):
            self.original_page.go(page)
            self.original_page.canvas.highlight([region['bbox']], reveal=True)
            self.tabs.setCurrentIndex(0)
        elif risk.get('segment_id'):
            # A new suggestion is not a dictionary entry. Use its source span only for navigation.
            anchor = {**risk, 'id': 'risk:' + risk_id}
            self.locate_selected_finding(anchor)
            if self.tabs.currentIndex() == 0:
                rects = self.finding_locations(doc, anchor)
                self.original_page.canvas.highlight(
                    [r['bbox'] for r in rects if r['page'] == self.original_page.index], reveal=True)
        elif isinstance(page, int):
            self.original_page.go(page)
            self.tabs.setCurrentIndex(0)

    def set_focus(self, enabled):
        self.focus_mode=enabled
        self.right_panel.setVisible(not enabled)
        self.focus_btn.setText('退出专注 Esc' if enabled else '专注对照')
        QTimer.singleShot(0,lambda:self.fit_pages(self.original_page,self.result_page,'width'))

    def toggle_focus(self): self.set_focus(not self.focus_mode)

    def toggle_fullscreen(self):
        if self.isFullScreen(): self.showMaximized()
        else: self.set_focus(True);self.showFullScreen()

    def leave_focus(self):
        if self.word_select_btn.isChecked() or self.frame_btn.isChecked():
            self.word_select_btn.setChecked(False)
            self.frame_btn.setChecked(False)
            return
        if self.isFullScreen(): self.showMaximized()
        self.set_focus(False)

    def page_changed(self, pane, other, index):
        synced = self.sync_pages.isChecked() and 0 <= index < len(other.pages)
        if synced:
            other.go(index, emit=False)
        # Loading a new image clears its overlays, even when the other pane
        # initiated the page change and no second page_changed signal fires.
        if pane is self.original_page or (synced and other is self.original_page):
            self.highlight_regions()
            self.render_review_marks()
        self.sync_enabled()

    def scroll_pages(self, pane, other, value):
        if (self.rendering or getattr(self,'_scrolling',False) or not self.sync_pages.isChecked()
                or not pane.pages or not other.pages or pane.index!=other.index):
            return
        # Scanned pages can grow a legend at the bottom. Match the same source
        # height, not a fraction of both scroll ranges (which would drift).
        scale = pane.canvas.transform().m22()
        if not scale:
            return
        self._scrolling = True
        try:
            target = round(value * other.canvas.transform().m22() / scale)
            other.canvas.verticalScrollBar().setValue(target)
        finally:
            self._scrolling = False

    def align_pages(self, enabled=True):
        if enabled and self.sync_pages.isChecked() and self.result_page.pages:
            left, right = self.original_page,self.result_page
            right.go(left.index,emit=False)
            self.scroll_pages(left,right,left.canvas.verticalScrollBar().value())

    def zoom_pages(self,pane,other,factor):
        pane.canvas.zoom(factor)
        if self.sync_pages.isChecked(): other.canvas.zoom(factor)

    def fit_pages(self,pane,other,mode):
        for item in (pane,other) if self.sync_pages.isChecked() else (pane,):
            item.canvas.fit_width() if mode=='width' else item.canvas.fit()

    def focus_search(self):
        if not self.navigate('review'):return
        self.tabs.setCurrentIndex(1);self.search_input.setFocus();self.search_input.selectAll()

    def find_text(self, backward=False):
        needle=self.search_input.text()
        if not needle: return
        flags=QTextDocument.FindFlag.FindCaseSensitively
        if backward: flags|=QTextDocument.FindFlag.FindBackward
        found=self.original_text.find(needle,flags)
        if not found:
            cursor=self.original_text.textCursor();cursor.movePosition(QTextCursor.MoveOperation.End if backward else QTextCursor.MoveOperation.Start)
            self.original_text.setTextCursor(cursor);found=self.original_text.find(needle,flags)
        self.search_count.setText(f'{self.original_text.toPlainText().count(needle)} 处' if found else '未找到')
        self.tabs.setCurrentIndex(1)

    def render_full_text(self):
        doc=self.selected_doc() or {};parts=[];self.text_spans=[];self.text_span_by_id={}
        start=qtstart=0
        for seg in doc.get('segments',[]):
            text,offsets=display_mapping(str(seg.get('text','')))
            if parts: start+=2;qtstart+=2
            span={'id':seg['id'],'start':start,'end':start+len(text),'qtstart':qtstart,'text':text,'segment':seg,'source_offsets':offsets}
            self.text_spans.append(span);self.text_span_by_id[seg['id']]=span
            parts.append(text);start+=len(text);qtstart+=len(text.encode('utf-16-le'))//2
        content='\n\n'.join(parts)
        if content!=self.original_text.toPlainText(): self.original_text.setPlainText(content)
        self.original_text.setExtraSelections([])

    def text_cursor_changed(self):
        if self.rendering: return
        pos=self.original_text.textCursor().position()
        span=next((s for s in reversed(self.text_spans) if s['qtstart']<=pos),None)
        if span:
            self.segments.blockSignals(True);self.segments.setCurrentIndex(self.segments.findData(span['id']));self.segments.blockSignals(False)
            loc=span['segment'].get('location',{})
            label=f'第 {loc["page"]+1} 页' if 'page' in loc else str(loc.get('cell') or loc.get('part') or '全文')
            self.text_location.setText(label+' · 可跨段选中后标记')

    def selection_marks(self,kind):
        cursor=self.original_text.textCursor();text=self.original_text.toPlainText()
        a=len(text.encode('utf-16-le')[:cursor.selectionStart()*2].decode('utf-16-le',errors='ignore'))
        b=len(text.encode('utf-16-le')[:cursor.selectionEnd()*2].decode('utf-16-le',errors='ignore'))
        marks=[]
        for span in self.text_spans:
            start=max(a,span['start'])-span['start'];end=min(b,span['end'])-span['start']
            if start<end and span['text'][start:end].strip():
                marks.append({'segment_id':span['id'],'start':span['source_offsets'][start],'end':span['source_offsets'][end],'kind':kind})
        return marks

    def mark_all_occurrences(self):
        needle=self.original_text.textCursor().selectedText().replace('\u2029','\n') or self.search_input.text()
        if not needle or '\n' in needle:
            QMessageBox.information(self,'批量标记','请选中一个原词，或在搜索框填写要标记的原词。');return
        doc=self.selected_doc() or {};marks=[];kind=self.manual_kind.currentData()
        for span in self.text_spans:
            for match in re.finditer(re.escape(needle),span['text']):
                start=span['source_offsets'][match.start()];end=span['source_offsets'][match.end()]
                if any(f.get('enabled',True) and f['segment_id']==span['id'] and start<f['end'] and end>f['start'] for f in doc.get('findings',[])): continue
                marks.append({'segment_id':span['id'],'start':start,'end':end,'kind':kind})
        if marks: self.review({'add_many':marks})
        else: self.status_label.setText('未找到尚未标记的相同原词。')

    def detect_visuals(self):
        if self.current_id: self.submit('detect_visuals',[self.current_id],label='检查红章、黑白章和条码，复查图片文字…')

    def visual_region_changed(self,item):
        if not self.rendering: self.review({'visual_region':{'id':item.data(Qt.ItemDataRole.UserRole),'enabled':item.checkState()==Qt.CheckState.Checked,'reviewed':True}})

    def locate_visual_region(self,item,previous=None):
        if self.rendering or item is None: return
        doc=self.selected_doc() or {};region=next((r for r in doc.get('visual_regions',[]) if r['id']==item.data(Qt.ItemDataRole.UserRole)),None)
        if not region: return
        page_index=next((i for i,p in enumerate(doc.get('pages',[])) if region.get('media') and p.get('media')==region['media']),region.get('page',0))
        if 0<=page_index<len(self.original_page.pages):
            self.original_page.go(page_index);self.original_page.canvas.highlight([region['bbox']],reveal=True);self.tabs.setCurrentIndex(0)

    def highlight_regions(self):
        doc=self.selected_doc() or {};page=self.original_page.pages[self.original_page.index] if self.original_page.pages else {}
        boxes=[]
        for region in doc.get('regions',[])+doc.get('visual_regions',[]):
            if not region.get('enabled',True): continue
            matches=region.get('media')==page.get('media') if region.get('media') else not page.get('media') and region.get('page')==self.original_page.index
            if matches: boxes.append(region.get('bbox'))
        self.original_page.canvas.highlight(boxes)

    def finding_by_id(self,ident):
        return next((f for f in (self.selected_doc() or {}).get('findings',[]) if f['id']==ident),None)

    def finding_tooltip(self,finding):
        entity=self.entity_index.get(finding.get('entity_id'), {})
        return f'{finding.get("original","")} · {KINDS.get(finding.get("kind"),"敏感项")}\n{entity.get("token","")}\n'+('已取消，可恢复此处' if not finding.get('enabled',True) else '将替换 · 右键可取消此处')

    def finding_locations(self,doc,finding):
        key=(doc.get('revision'),doc.get('metadata',{}).get('preview_location_version'),id(doc.get('segments')))
        entry=self.location_cache.get(doc.get('id'))
        if not entry or entry['key']!=key:
            entry={'key':key,'segments':{s['id']:s for s in doc.get('segments',[])},'rects':{}}
            self.location_cache[doc.get('id')]=entry
        fid=finding['id']
        if fid not in entry['rects']:
            segment=entry['segments'].get(finding.get('segment_id'))
            entry['rects'][fid]=finding_rects({**doc,'segments':[segment] if segment else []},finding)
        return entry['rects'][fid]

    def rebuild_review_marks(self):
        doc=self.selected_doc() or {};self.page_review_items=[];self.text_review_items=[]
        for finding in doc.get('findings',[]):
            item={**finding,'tooltip':self.finding_tooltip(finding)}
            for rect in self.finding_locations(doc,finding):
                tooltip=item['tooltip']+ ('\n扫描位置为估计范围，请对照原图复核。' if rect.get('precision')!='exact' else '')
                self.page_review_items.append({**item,**rect,'tooltip':tooltip})
            span=self.text_span_by_id.get(finding.get('segment_id'))
            if span:
                a=span['qtstart']+len(span['text'][:bisect_left(span['source_offsets'],finding['start'])].encode('utf-16-le'))//2
                b=span['qtstart']+len(span['text'][:bisect_left(span['source_offsets'],finding['end'])].encode('utf-16-le'))//2
                self.text_review_items.append({**item,'start':a,'end':b})
        self.render_review_marks()

    def render_review_marks(self):
        hovered=self.finding_by_id(self.hovered_finding_id)
        entity=hovered.get('entity_id') if hovered else self.selected_entity_id
        selected_id=self.hovered_finding_id or self.selected_finding_id
        self.original_page.canvas.set_findings([{**i,'selected':i['id']==selected_id} for i in getattr(self,'page_review_items',[]) if i.get('page')==self.original_page.index],selected_entity_id=entity)
        self.original_text.set_findings([{**i,'selected':i['id']==selected_id} for i in getattr(self,'text_review_items',[])],selected_entity_id=entity)

    @staticmethod
    def occurrence_context(segment,finding):
        text=str(segment.get('text',''));start=finding.get('start',0);end=finding.get('end',0)
        if not isinstance(start,int) or not isinstance(end,int) or not 0<=start<end<=len(text):
            return re.sub(r'\s+',' ',finding.get('original','')).strip()
        left=max(0,start-14);right=min(len(text),end+14)
        hit=text[start:end];hit=hit if len(hit)<=28 else hit[:28]+'…'
        context=text[left:start]+hit+text[end:right]
        return ('…' if left else '')+re.sub(r'\s+',' ',context).strip()+('…' if right<len(text) else '')

    def highlight_finding_row(self,ident):
        self.findings.blockSignals(True)
        row=next((i for i,f in enumerate((self.selected_doc() or {}).get('findings',[])) if f['id']==ident),-1)
        if row>=0:self.findings.selectRow(row)
        else:self.findings.clearSelection();self.findings.setCurrentCell(-1,-1)
        self.findings.blockSignals(False)

    def hover_review_finding(self,ident):
        if self.rendering or ident==self.hovered_finding_id:return
        self.hovered_finding_id=ident or None
        finding=self.finding_by_id(ident or self.selected_finding_id)
        self.highlight_finding_row(finding['id'] if finding else None)
        self.show_entity_details(finding)
        self.render_review_marks()

    def select_review_finding(self,ident,locate=False):
        finding=self.finding_by_id(ident)
        if not finding:return
        self.selected_finding_id=ident;self.selected_entity_id=finding.get('entity_id');self.hovered_finding_id=None
        self.segments.blockSignals(True);self.segments.setCurrentIndex(self.segments.findData(finding.get('segment_id')));self.segments.blockSignals(False)
        self.highlight_finding_row(ident);self.show_entity_details(finding);self.render_review_marks()
        self.right_panel.show();self.focus_mode=False
        if not locate:self.inspector_tabs.setCurrentIndex(1)
        elif self.inspector_tabs.currentIndex()==2:self.inspector_tabs.setCurrentIndex(0)
        if locate:self.locate_selected_finding(finding)
        self.sync_enabled()

    def show_entity_details(self,finding):
        self.occurrences.clear()
        if not finding:
            self.entity_detail.setText('点击原文标记，查看同项信息与全部出现位置。')
            self.token_label.setText('悬浮查看，点击选中；右键可取消或恢复标记。')
            self.occurrence_count.setText('按实体关联，不合并同名对象');return
        eid=finding.get('entity_id');entity=next((e for e in self.state.get('entities',[]) if e['id']==eid),{})
        aliases=[e.get('original','') for e in self.state.get('entities',[]) if entity.get('group_id') and e.get('group_id')==entity['group_id'] and e['id']!=eid]
        state_label='已重标，旧项不能恢复；请复核新选区' if finding.get('superseded') else '已取消此处，可重新选词或恢复' if not finding.get('enabled',True) else '此处将替换'
        self.entity_detail.setText(f'{finding.get("original","")} · {KINDS.get(finding.get("kind"),"敏感项")}\n'+state_label+ ('\n关联写法：'+'、'.join(aliases) if aliases else ''))
        self.entity_detail.setToolTip(literal_tooltip(self.entity_detail.text()))
        self.token_label.setText('占位符：'+entity.get('token','尚未分配'))
        self.toggle_here_btn.setText('旧项已重标' if finding.get('superseded') else '取消此处' if finding.get('enabled',True) else '恢复此处')
        for doc in self.state.get('documents',[]):
            segments={s['id']:s for s in doc.get('segments',[])}
            for other in doc.get('findings',[]):
                if other.get('entity_id')!=eid:continue
                loc=segments.get(other.get('segment_id'),{}).get('location',{})
                rects=self.finding_locations(doc,other)
                where=(str(loc.get('sheet',''))+' '+str(loc.get('cell',''))).strip() if loc.get('sheet') else f'第 {rects[0]["page"]+1} 页' if rects else '纯文字位置'
                context=self.occurrence_context(segments.get(other.get('segment_id'),{}),other)
                item=QListWidgetItem(f'{doc.get("name","材料")} · {where}\n{context}'+(' · 已重标' if other.get('superseded') else ' · 已取消' if not other.get('enabled',True) else ''))
                item.setData(Qt.ItemDataRole.UserRole,(doc['id'],other['id']));self.occurrences.addItem(item)
                if doc['id']==self.current_id and other['id']==finding['id']:self.occurrences.setCurrentItem(item)
        self.occurrence_count.setText(f'当前事项共 {self.occurrences.count()} 处 · 仅关联同一实体编号')

    def locate_occurrence(self,item):
        if item is None:return
        docid,fid=item.data(Qt.ItemDataRole.UserRole)
        if docid!=self.current_id:
            self.current_id=docid;self.render_snapshot()
        self.navigate('review');self.select_review_finding(fid,locate=True)

    def move_occurrence(self,direction):
        count=self.occurrences.count()
        if count:self.locate_occurrence(self.occurrences.item((self.occurrences.currentRow()+direction)%count))

    def toggle_finding_scope(self,scope,enabled=None):
        finding=self.finding_by_id(self.selected_finding_id)
        if not finding or self.active or self.pending or not self.worker_ready:return
        if finding.get('superseded'):return
        if enabled is None:enabled=not finding.get('enabled',True)
        if scope=='here':self.review({'finding_id':finding['id'],'enabled':enabled})
        elif scope in ('document','project'):
            self.review({'entity_toggle':{'entity_id':finding['entity_id'],'scope':scope,'enabled':enabled}})

    def review_finding_action(self,ident,action):
        self.select_review_finding(ident)
        actions={'exclude_here':('here',False),'include_here':('here',True),
                 'exclude_document_entity':('document',False),'include_document_entity':('document',True),
                 'exclude_project_entity':('project',False),'include_project_entity':('project',True)}
        if action=='locate':
            self.inspector_tabs.setCurrentIndex(1)
            self.locate_selected_finding(self.finding_by_id(ident))
        elif action=='resegment':self.resegment_finding()
        elif action=='reselect':self.reselect_finding()
        elif action in actions:self.toggle_finding_scope(*actions[action])

    def sheet_findings(self,index):
        cell=str(self.source_sheet_model.headerData(index.column(),Qt.Orientation.Horizontal))+str(index.row()+1)
        doc=self.selected_doc() or {}
        ids={s['id'] for s in doc.get('segments',[]) if str(s.get('location',{}).get('sheet'))==self.sheet_picker.currentText() and str(s.get('location',{}).get('cell','')).replace('$','').upper()==cell}
        return [f for f in doc.get('findings',[]) if f.get('segment_id') in ids and f.get('enabled',True) and not f.get('superseded')]

    def resegment_finding(self):
        finding=self.finding_by_id(self.selected_finding_id)
        if not finding or finding.get('superseded') or self.active or self.pending:return
        dialog=ResegmentDialog(finding.get('original',''),finding.get('kind','custom'),self)
        if dialog.exec()==QDialog.DialogCode.Accepted:
            self.submit('update_review',[self.current_id,{'replace_finding':{'finding_id':finding['id'],'parts':dialog.parts}}],label='保存拆分后的选区…',context={'review_view':self.tabs.currentIndex(),'replace_finding_id':finding['id']})

    def reselect_finding(self):
        finding=self.finding_by_id(self.selected_finding_id)
        if not finding:return
        span=self.text_span_by_id.get(finding.get('segment_id'))
        if not span:
            self.status_label.setText('此项没有可选择的正文位置，请在右侧修改或排除。');return
        self.tabs.setCurrentIndex(1)
        cursor=self.original_text.textCursor()
        a=span['qtstart']+len(span['text'][:bisect_left(span['source_offsets'],finding['start'])].encode('utf-16-le'))//2
        b=span['qtstart']+len(span['text'][:bisect_left(span['source_offsets'],finding['end'])].encode('utf-16-le'))//2
        cursor.setPosition(a);cursor.setPosition(b,QTextCursor.MoveMode.KeepAnchor)
        self.original_text.setTextCursor(cursor);self.original_text.ensureCursorVisible();self.original_text.setFocus()
        self.status_label.setText('已定位原文字范围。请重新拖选所需文字并标记；若旧项仍启用，请先取消此处。')

    def sheet_hovered(self,index):
        found=self.sheet_findings(index)
        self.hover_review_finding(found[0]['id'] if found else '')

    def submit(self, method, args=None, kwargs=None, label=None, context=None):
        self.pending.append({'method': method, 'args': args or [], 'kwargs': kwargs or {},
                             'label': label or method, 'context': context or {}})
        self.dispatch()

    def dispatch(self):
        if self.worker_ready and not self.active and self.pending:
            self.active = self.pending.popleft()
            self.progress.setRange(0, 0)
            self.active['id'] = self.bridge.send(self.active['method'], self.active['args'], self.active['kwargs'])
            self.status_label.setText(self.active['label'])
        self.sync_enabled()

    def poll(self):
        for event in self.bridge.receive():
            if event.get('event') == 'ready':
                self.worker_ready = True
                self.state['resources'] = event.get('resources') or {}
                self.checking_resources = bool(self.state['resources'].get('pending'))
                self.render_resource_status()
                self.status_label.setText('可新建或打开事项 · 离线资源正在后台检查'
                                          if self.state['resources'].get('pending') else '本地处理进程就绪')
                if self.reopen:
                    path, password = self.reopen
                    self.reopen = None
                    self.submit('open_project', [path, password], kwargs={'remember': None},
                                label='重新解锁事项…', context={'password': password})
            elif event.get('event') == 'resources':
                self.state['resources'] = event['resources']
                self.checking_resources = event.get('checking', False)
                self.render_resource_status()
                if not self.checking_resources and not self.active and not self.pending and not self.state.get('project'):
                    self.status_label.setText('离线资源已就绪 · 所有文件处理均在本机'
                                              if event['resources'].get('ready') else '部分资源未就绪，请在“更多”中查看详情')
            elif event.get('event') == 'fatal':
                self._abort_review_close()
                self.worker_ready = False
                self.active = None
                self.pending.clear()
                self.status_label.setText(event.get('message', '本地进程未启动'))
            elif event.get('event') == 'progress':
                if self.active and event.get('id') == self.active.get('id'):
                    done, total = event.get('done', 0), event.get('total', 0)
                    self.progress.setRange(0, total)
                    self.progress.setValue(done)
                    label = event.get('message') or self.active['label']
                    suffix = f'  ·  {done}/{total}' if total and f'{done}/{total}' not in label else ''
                    self.status_label.setText(label + suffix)
            elif event.get('event') == 'result':
                command = self.active
                if command is None or command.get('id') != event.get('id'):
                    continue
                self.active = None
                if event.get('ok'):
                    self.handle_success(command, event)
                    if self._review_close and command['method'] == 'generate':
                        doc = next((d for d in self.state['documents'] if d['id'] == command['args'][0]), {})
                        if not (doc.get('candidate') or {}).get('valid'):
                            self._abort_review_close()
                else:
                    self._abort_review_close()
                    self.handle_failure(command, event)
        if self.worker_ready and not self.bridge.alive():
            self._abort_review_close()
            self.worker_ready = False
            self.last_failed = self.active
            self.active = None
            self.pending.clear()
            self.status_label.setText('处理进程意外退出，已保存的事项可重新打开。')
            self.retry_btn.show()
        self.dispatch()
        if self._review_close and not self.active and not self.pending:
            # Confirming a review can dispatch a preview. Wait for its result
            # before saving the position, and only enqueue that save once.
            if self._review_close == 'review' and self.save_position():
                self._review_close = 'position'
            else:
                self.close()

    def handle_success(self, command, event):
        method = command['method']
        if method == 'list_projects':
            self.pick_project(event['value'])
            return
        if event.get('snapshot'):
            self.state = event['snapshot']
        value = event.get('value')
        if method == 'status' and isinstance(value, dict):
            self.state['resources'] = value
        resume = None
        if method in ('open_project', 'create_project'):
            self.auto_preview_ids.clear()
            self.last_failed = None
            self.retry_btn.hide()
            password = command.get('context', {}).get('password')
            path = self.state.get('project', {}).get('path')
            if path and password:
                self.credentials = (path, password)
            self.current_id = None
            self.restored = None
            self.last_text_document = None
            if method == 'open_project' and command.get('kwargs',{}).get('remember', True) is not None:
                position = (self.state.get('project') or {}).get('review_position')
                if isinstance(position,dict) and any(d['id']==position.get('document_id') for d in self.state.get('documents',[])):
                    self.current_id = position['document_id']
                    resume = position
            self.selected_finding_id=self.selected_entity_id=self.hovered_finding_id=None
            self.prepared_review_ids.clear();self.location_cache.clear()
        if method in ('import_file', 'import_text'):
            ident = value.get('id') if isinstance(value, dict) else None
            docs = self.state.get('documents', [])
            self.current_id = ident or (docs[-1].get('id') if docs else self.current_id)
        if method == 'restore':
            self.restored = value.get('restored', value) if isinstance(value, dict) else self.state.get('restored', {})
        if method == 'close':
            self.last_failed = None
            self.retry_btn.hide()
            self.state = {'documents': [], 'entities': []}
            self.credentials = self.current_id = self.restored = None
            self.worker_ready = False
            self.pending.clear()
            self.bridge.restart()
            self.selected_finding_id=self.selected_entity_id=self.hovered_finding_id=None
            self.prepared_review_ids.clear();self.location_cache.clear()
        self.render_snapshot()
        if resume:
            tab, page = resume.get('tab'), resume.get('page')
            if type(tab) is int and 0 <= tab < self.tabs.count() and self.tabs.isTabVisible(tab):
                self.tabs.setCurrentIndex(tab)
            if type(page) is int and self.original_page.pages:
                self.original_page.go(min(max(page,0),len(self.original_page.pages)-1))
            self.navigate('review')
        elif method in ('open_project','create_project','import_file','import_text','close'):
            self.navigate('materials')
        warning = (self.state.get('project') or {}).get('history_warning')
        if warning or not self.active:
            self.status_label.setText(warning or ('已回到上次复核位置' if resume else '已完成 · 所有文件处理均在本机'))
        if method=='save_position' and command.get('context',{}).get('lock_after'):
            self.submit('close', label='锁定事项并清理临时文件…')
            return
        if method == 'detect' and self.current_page == 'review' and command.get('args',[None])[0] == self.current_id:
            if risk_counts(self.selected_doc() or {})[2]:
                self.resolve_next()
        if method == 'generate' and command.get('args', [None])[0] == self.current_id:
            candidate = (self.selected_doc() or {}).get('candidate') or {}
            if not candidate.get('valid') and candidate.get('issues'):
                self.open_audit()
                self.status_label.setText('暂时不能导出。请先核对右侧列出的位置，补标后再生成预览。')
            elif candidate.get('valid'):
                restoring = command.get('context',{}).get('resume_preview')
                if not restoring:
                    self.set_focus(True)
                if self.sync_pages.isChecked():
                    if not restoring:
                        self.original_page.canvas.verticalScrollBar().setValue(0)
                    QTimer.singleShot(0,self.align_pages)
                self.status_label.setText('请对照原件查看预览，确认无遗漏后点击“导出脱敏成果”。')
        if method == 'enhance':
            target = next((d for d in self.state['documents'] if d['id'] == command['args'][0]), {})
            status = target.get('enhancement') or {}
            if status.get('status') == 'complete':
                self.status_label.setText('增强识别已完成。新增建议需在风险复核中确认。')
                if status.get('boundaries'):
                    self.status_label.setText(f"增强识别发现 {status['boundaries']} 处机构边界建议，请在风险清单对照当前范围和建议范围。")
                if target.get('id') == self.current_id and target.get('risks'):
                    self.inspector_tabs.setCurrentWidget(self.risks)
                    self.right_panel.show()
                    self.focus_mode = False
            else:
                self.status_label.setText('增强识别未完成。请重试，或在“工具”中放弃本次增强识别。')
        if method == 'update_review' and any(isinstance(arg, dict) and 'link' in arg for arg in command.get('args', [])):
            self.status_label.setText('别名关系会写入配套 AI 文本，请与文件一并提供给准典。')
        if method=='update_review':
            args=command.get('args',[]);updates=args[1] if len(args)>1 and isinstance(args[1],dict) else {}
            if command.get('context',{}).get('preview') and updates.get('confirm') and args[0] == self.current_id:
                if (self.selected_doc() or {}).get('confirmed'):
                    self.generate()
            if 'repair' in updates and args[0] == self.current_id:
                if self.audit.list.count():
                    self.open_audit()
                elif risk_counts(self.selected_doc() or {})[2]:
                    self.resolve_next()
                else:
                    self.set_focus(True)
                self.status_label.setText('已补标。核对原文后，请点击“确认复核并生成预览”。')
            if updates.get('risk_decision'):
                self.status_label.setText('决定已保存。继续复核，或取消“仅看未处理项”查看和撤销决定。')
            if updates.get('replace_finding'):
                oldid=updates['replace_finding']['finding_id']
                if args[0]==self.current_id:
                    first=next((f for f in (self.selected_doc() or {}).get('findings',[]) if f.get('replaces_finding_id')==oldid),None)
                    if first:self.select_review_finding(first['id'])
                    if 'review_view' in command.get('context',{}):self.tabs.setCurrentIndex(command['context']['review_view'])
                self.status_label.setText('拆分 / 修正已保存，旧框已移除。请检查新选区，再确认复核并重新生成成果。')
            elif updates.get('enabled') is False or updates.get('entity_toggle',{}).get('enabled') is False or updates.get('visual_region',{}).get('enabled') is False:
                self.status_label.setText('取消已保存，原框已移除；如需重新标记文字，请点“重新选词”后拖选。')
            elif updates.get('enabled') is True or updates.get('entity_toggle',{}).get('enabled') is True:
                self.status_label.setText('恢复已保存。请复核恢复的标记，再重新生成脱敏成果。')
        if method == 'restore':
            self.navigate('restore')
            restored = self.restored or {}
            self.restore_views.setCurrentIndex(1 if restored.get('pages') else 2 if restored.get('kind') == 'xlsx' else 0)
        if method in ('export', 'save_restored', 'backup'):
            QMessageBox.information(self, '已保存', '文件已保存到你选择的本机位置。\n请勿将加密字典或还原稿混入脱敏材料上传。')

    def handle_failure(self, command, event):
        if command['method'] == 'list_projects':
            self.pick_project({'items': [], 'unavailable': True})
            return
        if event.get('snapshot'):
            self.state = event['snapshot']
            if not self.state.get('project'):
                self.credentials = self.current_id = self.restored = None
            self.render_snapshot()
        # An incorrect password must never be retained for one-click retry.
        self.last_failed = None if command['method'] in ('open_project', 'create_project') else command
        self.retry_btn.setVisible(self.last_failed is not None)
        message = event.get('message', '处理未完成')
        self.status_label.setText(message)
        code = str(event.get('code', '')).lower()
        if command['method'] in ('import_file', 'restore') and any(k in code for k in ('password', 'encrypted', 'decrypt')):
            password, ok = QInputDialog.getText(self, '文件已加密', message + '\n请输入文件密码：', QLineEdit.EchoMode.Password)
            if ok and password:
                command['kwargs']['password'] = password
                self.pending.appendleft(command)
                return
        QMessageBox.warning(self, '未完成处理', message)

    def render_resource_status(self):
        resources = self.state.get('resources') or {}
        self.resource_btn.setText('资源已就绪' if resources.get('ready') else
                                  '离线资源校验中' if self.checking_resources else '检查离线资源')
        missing = [v.get('message', k) for k, v in resources.get('components', {}).items() if not v.get('ready')]
        self.resource_btn.setToolTip('\n'.join(missing) or '模型、字体和转换组件均保存在本机。')

    def render_snapshot(self):
        self.rendering = True
        self.render_resource_status()
        project = self.state.get('project') or {}
        self.project_label.setText(project.get('name', '尚未打开事项'))
        self.project_label.setToolTip(literal_tooltip(project.get('name','尚未打开事项')))
        docs = self.state.get('documents', [])
        profile = self.state.get('policy', {}).get('profile', 'general')
        profile_title = PROFILES.get(profile, PROFILES['general'])[0]
        self.empty_note.setText('还没有材料，请导入文件或粘贴文字' if project else '创建或打开事项后，导入需要脱敏的材料')
        self.materials_empty.setVisible(not docs)
        self.materials_empty.setGeometry(self.files.viewport().rect())
        self.count_label.setText(f'{profile_title}  ·  {len(docs)} 份材料  ·  字典版本 {project.get("revision", 0)}' if project else '新建或打开一个本地加密事项')
        self.files.clear()
        self.document_picker.clear()
        for doc in docs:
            status = STATES.get(doc.get('status'), doc.get('status', '待处理'))
            if doc.get('confirmed') and not doc.get('candidate') and not doc.get('needs_detection'):
                status = '已复核 · 打开后重建预览'
            total, left, high = risk_counts(doc)
            if total:
                status += f'  ·  风险已处理 {total-left}/{total}  ·  高风险待处理 {high}'
            item = QListWidgetItem(f'{doc.get("name", "未命名材料")}\n{str(doc.get("kind", "")).upper()}  ·  {status}')
            item.setData(Qt.ItemDataRole.UserRole, doc['id'])
            self.files.addItem(item)
            self.document_picker.addItem(doc.get('name','未命名材料'),doc['id'])
            if doc['id'] == self.current_id:
                self.files.setCurrentItem(item)
        if docs and self.current_id not in {d['id'] for d in docs}:
            self.current_id = docs[0]['id']
            self.files.setCurrentRow(0)
        self.document_picker.setCurrentIndex(self.document_picker.findData(self.current_id))
        self.rendering = False
        self.render_document()

    def select_document(self, item, previous=None):
        if not self.rendering:
            self.current_id = item.data(Qt.ItemDataRole.UserRole) if item else None
            self.render_document()

    def render_document(self):
        selected_segment = self.segments.currentData()
        selected_finding = self.current_finding()
        selected_finding_id = selected_finding.get('id') if selected_finding else None
        self.rendering = True
        doc = self.selected_doc() or {}
        self.entity_index = {entity['id']: entity for entity in self.state.get('entities', [])}
        self.risks.bind(self.state.get('documents', []), self.current_id)
        self.audit.bind(doc)
        n_checks = len(doc.get('review_checks', []))
        self.inspector_tabs.setTabVisible(2,bool(doc.get('pages') or doc.get('visual_regions')))
        self.inspector_tabs.setTabVisible(self.inspector_tabs.indexOf(self.audit),bool(n_checks))
        self.inspector_tabs.setTabVisible(self.inspector_tabs.indexOf(self.risks),bool(self.risks.records))
        self.tabs.setTabVisible(0, bool(doc.get('pages')))
        self.tabs.setTabVisible(2, doc.get('kind')=='xlsx')
        self.tabs.tabBar().setVisible(bool(doc.get('pages')) or doc.get('kind')=='xlsx')
        if not self.inspector_tabs.isTabVisible(self.inspector_tabs.currentIndex()):
            self.inspector_tabs.setCurrentIndex(0)
        self.audit_toggle.setText(f'复查 {n_checks}')
        total, left, high = risk_counts(doc)
        self.risk_toggle.setText(f'高风险 {high}' if high else f'待复核 {left}' if left else '风险复核')
        self.risk_toggle.setToolTip(f'风险复核 · 本文件已处理 {total-left}/{total} 项\nF8 下一处风险，Shift+F8 上一处风险')
        candidate = doc.get('candidate') or {}
        self.document_picker.blockSignals(True)
        self.document_picker.setCurrentIndex(self.document_picker.findData(self.current_id))
        self.document_picker.blockSignals(False)
        if doc.get('id')!=self.last_text_document:
            self.word_select_btn.setChecked(False)
            self.frame_btn.setChecked(False)
            self.last_text_document=doc.get('id')
            self.selected_finding_id=self.selected_entity_id=self.hovered_finding_id=None
            selected_finding_id=None
            for pane in (self.original_page,self.result_page):
                pane.index=0;pane.canvas.fit_mode='width'
            self.tabs.setCurrentIndex(2 if doc.get('kind') == 'xlsx' else 0 if doc.get('pages') else 1)
        self.doc_label.setText(doc.get('name', '选择材料，开始本地处理'))
        codes = [r for r in doc.get('visual_regions', []) if r.get('kind') in ('qr', 'barcode')]
        codes_resolved = codes and all(r.get('reviewed') for r in codes)
        warnings = issue_text([item for item in doc.get('issues', []) if not (
            codes_resolved and isinstance(item, dict) and not item.get('blocking')
            and item.get('code') == 'code_review')])
        enhancement = doc.get('enhancement') or {}
        if enhancement:
            complete = enhancement.get('status') == 'complete'
            note = '增强识别完成' if complete else '增强识别未完成，请重试或使用“工具”放弃增强识别'
            note += f"（{enhancement.get('processed', 0)}/{enhancement.get('total', 0)}）"
            warnings = '\n'.join(filter(None, [note, enhancement.get('message'), warnings]))
        if high:
            warnings = f'请先处理 {high} 处高风险。\n' + warnings
        warnings += ('\n' + issue_text(candidate.get('issues', []))) if candidate.get('issues') else ''
        warnings += ('\n' + issue_text(candidate.get('warnings', []))) if candidate.get('warnings') else ''
        if n_checks and not high:
            next_step = '点击“查看导出问题”' if candidate.get('issues') else '点击“复查”'
            warnings = f'有 {n_checks} 处需要核对，{next_step}查看原文。\n' + warnings
        if candidate.get('valid') and doc.get('confirmed') and not high:
            warnings = '成果已通过残留检查，请在导出前核对。\n' + warnings
        default_note = ('请先识别并复核文件。' if doc.get('needs_detection') else
                        '请核对敏感项、图像和签名区域。' if doc.get('pages') else
                        '请核对敏感项和待处理建议，再生成脱敏成果。')
        single_line = '  ·  '.join(line.strip() for line in warnings.splitlines() if line.strip())
        self.issue_label.setText(single_line or (default_note if doc else '导入材料后，先识别敏感项，再逐项复核。'))
        self.issue_label.setToolTip(self.issue_label.text())
        self.original_page.set_pages(doc.get('pages', []))
        self.result_page.set_pages(candidate.get('pages', []))
        self.segments.clear()
        for i, seg in enumerate(doc.get('segments', [])):
            loc = seg.get('location', {})
            label = f'{loc.get("sheet", "")} {loc.get("cell", "")}'.strip()
            if 'page' in loc:
                label = f'第 {loc["page"] + 1} 页'
            preview = str(seg.get('text', '')).replace('\n', ' ')[:54]
            self.segments.addItem(f'{i + 1}. {label}  {preview}', seg['id'])
        previous_segment_index = self.segments.findData(selected_segment)
        if previous_segment_index >= 0:
            self.segments.setCurrentIndex(previous_segment_index)
        self.result_text.setPlainText(str(candidate.get('text', '')))
        self.result_text.setVisible(bool(candidate))
        self.render_full_text()
        source_segments = doc.get('segments', [])
        source_indices = {s['location']['sheet_index'] for s in source_segments if 'sheet_index' in s.get('location', {})}
        # A renamed sheet still pairs by index. Include extra exported sheets with image notes.
        sheet_segments = source_segments + [s for s in candidate.get('segments', [])
                                            if s.get('location', {}).get('sheet_index') not in source_indices]
        names = list(dict.fromkeys(str(s.get('location', {}).get('sheet', '')) for s in sheet_segments if s.get('location', {}).get('sheet')))
        current_sheet = self.sheet_picker.currentText()
        self.sheet_picker.clear()
        self.sheet_picker.addItems(names)
        if current_sheet in names:
            self.sheet_picker.setCurrentText(current_sheet)
        self.findings.clearContents()
        self.findings.setRowCount(len(doc.get('findings', [])))
        for row, finding in enumerate(doc.get('findings', [])):
            enabled = QTableWidgetItem()
            flags=Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
            if not finding.get('superseded'):flags|=Qt.ItemFlag.ItemIsUserCheckable
            enabled.setFlags(flags)
            enabled.setCheckState(Qt.CheckState.Checked if finding.get('enabled', True) else Qt.CheckState.Unchecked)
            enabled.setData(Qt.ItemDataRole.UserRole, finding['id'])
            self.findings.setItem(row, 0, enabled)
            self.findings.setItem(row, 1, QTableWidgetItem(finding.get('original', '')+(' · 已重标' if finding.get('superseded') else '')))
            self.findings.setItem(row, 2, QTableWidgetItem(KINDS.get(finding.get('kind'), finding.get('kind', ''))))
        n = len(doc.get('findings', []))
        self.finding_count.setText(f'{n} 处识别结果 · 可取消误报或补充遗漏')
        self.visual_regions.clear()
        for region in doc.get('visual_regions',[]):
            label=visual_label(region)
            location=f'第 {region["page"]+1} 页' if 'page' in region and not region.get('media') else '内嵌图片'
            status='待复核' if not region.get('reviewed') else ('将遮蔽' if region.get('enabled',True) else '已保留')
            item=QListWidgetItem(f'{location} · {label} · {status}')
            if region.get('kind')=='ocr_gap':
                item.setToolTip('此处可能有 OCR 未读出的内容。请对照原图核对，保留后原图中的文字仍然可见。')
            elif region.get('kind') in ('seal','edge_seal'):
                item.setToolTip('请核对印章范围。遮蔽时框内重叠的正文也会被盖住。')
            item.setFlags(Qt.ItemFlag.ItemIsEnabled|Qt.ItemFlag.ItemIsSelectable|Qt.ItemFlag.ItemIsUserCheckable)
            item.setData(Qt.ItemDataRole.UserRole,region['id'])
            item.setCheckState(Qt.CheckState.Checked if region.get('enabled',True) else Qt.CheckState.Unchecked)
            self.visual_regions.addItem(item)
        self.findings_toggle.setText(f'敏感项 {n}' + (f" / 图像 {len(doc['visual_regions'])}" if doc.get('visual_regions') else ''))
        policy = doc.get('policy', self.state.get('policy', {}))
        self.profile.setCurrentIndex(max(0, self.profile.findData(policy.get('profile', 'general'))))
        self.profile.setToolTip('切换整个事项的脱敏模板。' + PROFILES[self.profile.currentData()][1])
        for box, key in ((self.policy_date, 'dates'), (self.policy_amount, 'amounts'), (self.policy_region, 'regions')):
            box.setChecked(bool(policy.get(key, False)))
        restored = self.restored or self.state.get('restored') or {}
        restore_message = issue_text(restored.get('issues', restored.get('warnings', [])))
        self.restored_text.setPlainText((restore_message + '\n\n' if restore_message else '') + str(restored.get('text', '')))
        self.restored_page.set_pages(restored.get('pages', []))
        restore_names = list(dict.fromkeys(str(s.get('location', {}).get('sheet', '')) for s in restored.get('segments', []) if s.get('location', {}).get('sheet')))
        self.restore_sheet_picker.clear()
        self.restore_sheet_picker.addItems(restore_names)
        self.rendering = False
        if not self.finding_by_id(self.selected_finding_id):self.selected_finding_id=self.selected_entity_id=None
        self.rebuild_review_marks()
        self.show_entity_details(self.finding_by_id(self.selected_finding_id))
        self.highlight_regions()
        self.select_sheet()
        self.select_restored_sheet()
        if selected_finding_id:
            self.findings.blockSignals(True)
            for row, finding in enumerate(doc.get('findings', [])):
                if finding['id'] == selected_finding_id:
                    self.findings.selectRow(row)
                    break
            self.findings.blockSignals(False)
        if doc.get('kind') == 'xlsx' and self.tabs.currentIndex() == 0 and not doc.get('pages'):
            self.tabs.setCurrentIndex(2)
        elif doc and doc.get('kind') != 'xlsx' and not doc.get('pages'):
            self.tabs.setCurrentIndex(1)
        if doc.get('pages') and not self.auto_focused:
            self.auto_focused=True;self.set_focus(True)
        self.sync_enabled()

    def sync_enabled(self):
        busy = bool(self.active or self.pending)
        ready = self.worker_ready and not busy
        project = bool(self.state.get('project'))
        doc = self.selected_doc()
        self.nav_review.setEnabled(project and bool(doc))
        self.nav_restore.setEnabled(project)
        self.review_enter_btn.setEnabled(project and bool(doc) and ready)
        self.detect_all_btn.setVisible(project and len(self.state.get('documents',[]))>1)
        self.review_enter_btn.setVisible(bool(doc))
        self.review_enter_btn.setText('识别并复核' if (doc or {}).get('needs_detection') else '继续复核')
        self.import_btn.setVisible(project)
        for control,active in ((self.new_btn,not project),(self.import_btn,not doc)):
            name='primary' if active else ''
            if control.objectName()!=name:
                control.setObjectName(name)
                control.style().unpolish(control)
                control.style().polish(control)
        self.paste_btn.setVisible(project)
        self.nav_restore.setVisible(project)
        self.nav_review.setVisible(bool(doc))
        if not project and self.current_page!='materials':self.navigate('materials')
        for b in (self.new_btn, self.open_btn, self.resource_btn):
            b.setEnabled(ready)
        self.detect_all_btn.setEnabled(ready and project and any(
            d.get('needs_detection') for d in self.state.get('documents', [])))
        self.detect_all_btn.setToolTip('只识别待识别的材料，保留其他材料的复核结果。')
        for b in (self.import_btn, self.paste_btn, self.backup_btn, self.lock_btn, self.restore_btn):
            b.setEnabled(ready and project)
        for b in (self.detect_btn, self.confirm_btn, self.generate_btn, self.manual_btn, self.mark_selection_btn, self.mark_all_btn, self.split_btn, self.link_btn, self.edit_text_btn):
            b.setEnabled(ready and bool(doc))
        for b in (self.profile, self.policy_date, self.policy_amount, self.policy_region):
            b.setEnabled(ready and bool(doc))
        self.risk_toggle.setEnabled(ready and bool(doc))
        self.risks.setEnabled(ready and bool(doc))
        self.audit.setEnabled(ready and bool(doc))
        self.audit_toggle.setEnabled(ready and bool(doc))
        self.findings.setEnabled(ready)
        self.visual_regions.setEnabled(ready)
        self.visual_detect_btn.setEnabled(ready and bool(doc) and bool(doc.get('pages')))
        selected=self.finding_by_id(self.selected_finding_id)
        editable_selected=ready and bool(selected) and not selected.get('superseded')
        self.toggle_here_btn.setEnabled(editable_selected)
        self.scope_btn.setEnabled(editable_selected)
        self.resegment_btn.setEnabled(editable_selected)
        self.reselect_btn.setEnabled(ready and bool(selected))
        self.previous_occurrence_btn.setEnabled(self.occurrences.count()>1)
        self.next_occurrence_btn.setEnabled(self.occurrences.count()>1)
        candidate = (doc or {}).get('candidate') or {}
        scanned = ready and bool(doc) and not doc.get('needs_detection') and not any(
            isinstance(item,dict) and item.get('blocking') for item in doc.get('issues',[]))
        has = (self.state.get('resources') or {}).get('has') or {}
        incomplete = ((doc or {}).get('enhancement') or {}).get('status') in ('incomplete', 'running')
        self.enhance_btn.setVisible(bool(has.get('ready')) or incomplete)
        self.enhance_btn.setText('重试增强' if incomplete else '增强识别')
        self.enhance_btn.setEnabled(scanned and bool(has.get('ready')))
        self.enhance_btn.setToolTip('使用本机 HaS Q4 复查整份文件，新增项待人工采纳。' if has.get('ready')
                                    else has.get('message', '当前运行包未提供增强模型'))
        self.discard_enhancement.setVisible(incomplete)
        self.discard_enhancement.setEnabled(incomplete and ready)
        high = risk_counts(doc or {})[2]
        visual_pending = any(not r.get('reviewed') for r in (doc or {}).get('visual_regions', []))
        review_possible = scanned and not high and not incomplete and not visual_pending
        self.confirm_btn.setToolTip('请先处理高风险项' if high or visual_pending else '请先重试或放弃增强识别' if incomplete else '')
        self.confirm_btn.setEnabled(review_possible)
        export_ready=review_possible and bool(doc.get('confirmed')) and bool(candidate.get('valid'))
        self.export_btn.setEnabled(export_ready)
        self.copy_btn.setVisible(bool(candidate.get('text')))
        self.copy_btn.setEnabled(export_ready and bool(candidate.get('text')))
        current_page = self.original_page.pages[self.original_page.index] if self.original_page.pages else {}
        self.word_select_btn.setVisible(bool(current_page))
        self.word_select_btn.setEnabled(ready and bool(current_page))
        if not self.word_select_btn.isEnabled():
            self.word_select_btn.setChecked(False)
        self.frame_btn.setEnabled(ready and bool(doc) and bool(doc.get('pages')) and (doc.get('kind') in ('pdf', 'image') or bool(current_page.get('media'))))
        self.generate_btn.setEnabled(review_possible and bool(doc.get('confirmed')))
        self.recalculate_btn.setEnabled(ready and bool(doc) and doc.get('kind') == 'xlsx')
        self.recalculate_btn.setVisible(bool(doc) and doc.get('kind') == 'xlsx')
        self.sync_column_tools()
        self.undo_frame_btn.setEnabled(ready and bool(doc) and bool(doc.get('regions')))
        if not self.frame_btn.isEnabled():
            self.frame_btn.setChecked(False)
        restored = self.restored or self.state.get('restored') or {}
        self.save_restore_btn.setEnabled(ready and bool(restored) and restored.get('valid', not restored.get('issues')))
        self.sync_steps(doc or {}, ready, high, visual_pending, incomplete)
        self.progress.setVisible(busy)
        self.cancel_btn.setVisible(busy)

    def sync_steps(self, doc, ready, high, visual_pending, incomplete):
        # The visible action follows the current document. Only the worker can authorize export.
        raw = doc.get('needs_detection',False)
        candidate = doc.get('candidate') or {}
        blocked = bool(candidate.get('issues')) and not candidate.get('valid')
        waiting = bool(high or visual_pending)
        self.redetect.setVisible(not raw)
        self.redetect.setEnabled(ready and bool(doc))

        self.undo_frame_btn.setVisible(bool(doc.get('regions')))
        self.edit_text_btn.setVisible(bool(doc.get('pages')))
        self.tools_btn.setVisible(bool(doc) and (not raw or doc['kind']=='xlsx' or bool(doc.get('pages'))))
        self.risk_toggle.setVisible(bool(doc.get('risks')) and not waiting and not raw)
        self.audit_toggle.setVisible(bool(doc.get('review_checks')) and not blocked and not waiting)
        self.enhance_btn.setVisible(not raw and (incomplete or
            bool(((self.state.get('resources') or {}).get('has') or {}).get('ready')) and not doc.get('enhancement')))
        self.resolve_btn.setText(f'处理高风险 {high} 处' if high else '检查图片' if visual_pending else '查看导出问题')
        self.resolve_btn.setEnabled(ready)
        step = (self.detect_btn if raw else None if incomplete else
                self.resolve_btn if waiting or blocked else self.confirm_btn if not doc.get('confirmed')
                else self.export_btn if candidate.get('valid') else self.generate_btn)
        for control in (self.detect_btn,self.resolve_btn,self.confirm_btn,self.generate_btn,self.export_btn):
            control.setVisible(bool(doc) and step is control)
        self.sync_view_controls()

    def new_project(self):
        dialog = CredentialDialog(self)
        try:
            if dialog.exec() == QDialog.DialogCode.Accepted:
                password = dialog.password.text()
                self.submit('create_project', [dialog.name.text().strip(), password],
                            kwargs={'profile': dialog.profile.currentData(), 'remember': dialog.remember.isChecked()},
                            label='创建加密事项…', context={'password': password})
        finally:
            dialog.deleteLater()

    def open_project(self):
        if self.worker_ready and not self.active and not self.pending:
            self.submit('list_projects', label='正在查找本机事项…')

    def pick_project(self, history):
        self.sync_enabled()
        self.status_label.setText('所有文件处理均在本机')
        picker = ProjectPicker(self, history)
        try:
            if picker.exec() != QDialog.DialogCode.Accepted or not picker.selection:
                return
            entry = picker.selection
        finally:
            picker.deleteLater()
        dialog = CredentialDialog(self, creating=False, entry=entry)
        try:
            if dialog.exec() == QDialog.DialogCode.Accepted:
                password = dialog.password.text()
                self.submit('open_project', [entry['path'], password], kwargs={'remember': dialog.remember.isChecked()},
                            label='解锁本地事项…', context={'password': password})
        finally:
            dialog.deleteLater()

    def import_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, '导入待脱敏材料', '', '支持的材料 (*.docx *.doc *.wps *.xlsx *.xls *.pdf *.png *.jpg *.jpeg *.tif *.tiff *.txt *.md);;所有文件 (*)')
        for i, path in enumerate(paths):
            self.submit('import_file', [path], label=f'正在导入 {i + 1}/{len(paths)}：{Path(path).name}')

    def paste_text(self):
        # Only the worker creates the temporary text file, inside its restricted workspace.
        dialog = QDialog(self)
        dialog.setWindowTitle('粘贴提问或补充材料')
        dialog.resize(620, 430)
        layout = QVBoxLayout(dialog)
        text = QPlainTextEdit()
        text.setPlaceholderText('在这里粘贴准备交给准典的问题或补充文字，处理后再复制脱敏结果。')
        layout.addWidget(text)
        controls = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        controls.accepted.connect(dialog.accept)
        controls.rejected.connect(dialog.reject)
        layout.addWidget(controls)
        if dialog.exec() == QDialog.DialogCode.Accepted and text.toPlainText().strip():
            self.submit('import_text', [text.toPlainText()], label='导入提问文本…')

    def detect_current(self):
        if self.current_id:
            self.submit('detect', [self.current_id], label='正在本地识别敏感信息…')

    def enhance_current(self):
        if self.current_id and self.enhance_btn.isEnabled():
            self.submit('enhance', [self.current_id], label='正在本机加载 HaS 模型，逐段复查本文件…')

    def return_to_standard(self):
        if QMessageBox.question(self, '放弃增强识别',
                                '本次增强识别尚未完成。确定放弃本次补查并按标准模式复核吗？',
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            self.review({'discard_enhancement': True})

    def change_profile(self):
        if self.rendering:
            return
        previous = self.state.get('policy', {}).get('profile', 'general')
        target = self.profile.currentData()
        self.profile.setCurrentIndex(max(0, self.profile.findData(previous)))
        if previous == target:
            return
        title, description = PROFILES[target]
        if QMessageBox.question(self, '切换整个事项的脱敏模板',
                                f'{title}\n{description}\n\n此变更适用于事项内所有文件，需要重新识别和复核。继续吗？',
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            self.review({'policy': {'profile': target}})

    def detect_all(self):
        docs = [d for d in self.state.get('documents', []) if d.get('needs_detection')]
        for i, doc in enumerate(docs):
            self.submit('detect', [doc['id']], label=f'批量识别 {i + 1}/{len(docs)}')

    def review(self, updates):
        if self.current_id:
            self.submit('update_review', [self.current_id, updates], label='保存复核并更新字典…')

    def change_policy(self):
        if not self.rendering:
            self.review({'policy': {'dates': self.policy_date.isChecked(), 'amounts': self.policy_amount.isChecked(), 'regions': self.policy_region.isChecked()}})

    def finding_changed(self, item):
        if not self.rendering and item.column() == 0:
            finding=self.finding_by_id(item.data(Qt.ItemDataRole.UserRole))
            if finding and finding.get('superseded'):
                self.findings.blockSignals(True);item.setCheckState(Qt.CheckState.Unchecked);self.findings.blockSignals(False);return
            self.review({'finding_id': item.data(Qt.ItemDataRole.UserRole), 'enabled': item.checkState() == Qt.CheckState.Checked})

    def current_finding(self):
        fixed=self.finding_by_id(self.selected_finding_id)
        if fixed:return fixed
        row = self.findings.currentRow()
        doc = self.selected_doc() or {}
        findings = doc.get('findings', [])
        return findings[row] if 0 <= row < len(findings) else None

    def select_segment(self, *_):
        if self.rendering:
            return
        span=self.text_span_by_id.get(self.segments.currentData())
        if span:
            cursor=self.original_text.textCursor();cursor.setPosition(span['qtstart'])
            self.original_text.setTextCursor(cursor);self.original_text.ensureCursorVisible()

    def locate_finding(self):
        if self.rendering:return
        row=self.findings.currentRow();items=(self.selected_doc() or {}).get('findings',[])
        if 0<=row<len(items):self.select_review_finding(items[row]['id'],locate=True)

    def locate_selected_finding(self,finding):
        if not finding:return
        doc=self.selected_doc() or {}
        seg=next((s for s in doc.get('segments',[]) if s['id']==finding.get('segment_id')),{})
        loc=seg.get('location',{});rects=self.finding_locations(doc,finding)
        if loc.get('sheet'):
            self.sheet_picker.setCurrentText(str(loc['sheet']));self.tabs.setCurrentIndex(2)
            match=re.fullmatch(r'\$?([A-Za-z]+)\$?(\d+)',str(loc.get('cell','')))
            if match:
                col=0
                for char in match[1].upper():col=col*26+ord(char)-64
                index=self.source_sheet_model.index(int(match[2])-1,col-1)
                self.source_sheet_table.setCurrentIndex(index);self.source_sheet_table.scrollTo(index)
        elif rects:
            page=rects[0]['page'];self.original_page.go(page)
            self.render_review_marks();box=rects[0]['bbox']
            self.tabs.setCurrentIndex(0)
            self.original_page.canvas.ensureVisible(QRectF(box[0],box[1],box[2]-box[0],box[3]-box[1]),30,45)
        else:
            span=self.text_span_by_id.get(finding.get('segment_id'))
            self.tabs.setCurrentIndex(1)
            if span:
                cursor=self.original_text.textCursor()
                a=span['qtstart']+len(span['text'][:bisect_left(span['source_offsets'],finding['start'])].encode('utf-16-le'))//2
                b=span['qtstart']+len(span['text'][:bisect_left(span['source_offsets'],finding['end'])].encode('utf-16-le'))//2
                cursor.setPosition(a);cursor.setPosition(b,QTextCursor.MoveMode.KeepAnchor)
                self.original_text.setTextCursor(cursor);self.original_text.ensureCursorVisible()
            self.status_label.setText('此处暂不能可靠定位到原页面，已切换纯文字复核。' if doc.get('pages')
                                      else '已定位到原文中的对应文字。')

    def select_source_column(self, column):
        index = self.source_sheet_model.index(0, column)
        if index.isValid():
            self.source_sheet_table.setCurrentIndex(index)
            self.source_sheet_table.selectColumn(column)

    def sync_column_tools(self, *_):
        column = self.source_sheet_table.currentIndex().column()
        letter = self.source_sheet_model.headerData(column, Qt.Orientation.Horizontal)
        active = (self.worker_ready and not self.active and not self.pending and
                  (self.selected_doc() or {}).get('kind') == 'xlsx' and column >= 0 and
                  getattr(self, 'source_sheet_index', None) is not None)
        self.column_hint.setText(f'原表第 {letter} 列' if letter else '请选择原表中的一列')
        self.mark_accounts.setEnabled(bool(active))
        self.keep_accounts.setEnabled(bool(active))

    def review_account_column(self, enabled):
        index = self.source_sheet_table.currentIndex()
        if not index.isValid() or not self.mark_accounts.isEnabled():
            return
        column = index.column()
        letter = self.source_sheet_model.headerData(column, Qt.Orientation.Horizontal)
        action = ('标记该列中符合账号格式的数字，含隐藏行。请核对是否包含其他编号。'
                  if enabled else '取消该列中的账号标记，含隐藏行。保留的原号可能出现在外发文件中。')
        if QMessageBox.question(self, '整列操作', f'当前工作表第 {letter} 列\n{action}\n是否继续？',
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self.review({'account_column': {'sheet_index': self.source_sheet_index,
                                        'column': column + 1, 'enabled': enabled}})

    def select_sheet(self, *_):
        if self.rendering:
            return
        doc = self.selected_doc() or {}
        name = self.sheet_picker.currentText()
        source = [s for s in doc.get('segments', []) if s.get('location', {}).get('sheet') == name]
        self.source_sheet_index = next((s['location']['sheet_index'] for s in source
                                        if 'sheet_index' in s['location']), None)
        self.source_sheet_model.load(source)
        self.sync_column_tools()
        cells={}
        segments={s['id']:s for s in doc.get('segments',[])}
        for finding in doc.get('findings',[]):
            loc=segments.get(finding.get('segment_id'),{}).get('location',{})
            if str(loc.get('sheet',''))!=name:continue
            match=re.fullmatch(r'\$?([A-Za-z]+)\$?(\d+)',str(loc.get('cell','')))
            if not match:continue
            col=0
            for char in match[1].upper():col=col*26+ord(char)-64
            cells.setdefault((int(match[2])-1,col-1),[]).append({**finding,'tooltip':self.finding_tooltip(finding)})
        self.source_sheet_model.set_review_cells(cells)
        candidate = doc.get('candidate') or {}
        self.target_sheet_model.load([s for s in candidate.get('segments', [])
                                     if (s.get('location', {}).get('sheet_index') == self.source_sheet_index
                                         if self.source_sheet_index is not None
                                         else s.get('location', {}).get('sheet') == name)])

    def sheet_clicked(self,index,model):
        if model is not self.source_sheet_model:return
        findings=self.sheet_findings(index)
        if findings:self.select_review_finding(findings[0]['id'])
        else:
            cell=str(model.headerData(index.column(),Qt.Orientation.Horizontal))+str(index.row()+1)
            segment=next((s for s in (self.selected_doc() or {}).get('segments',[]) if str(s.get('location',{}).get('sheet'))==self.sheet_picker.currentText() and str(s.get('location',{}).get('cell','')).replace('$','').upper()==cell),None)
            if segment:self.segments.setCurrentIndex(self.segments.findData(segment['id']))

    def select_restored_sheet(self, *_):
        if not self.rendering:
            restored = self.restored or self.state.get('restored') or {}
            name = self.restore_sheet_picker.currentText()
            self.restore_sheet_model.load([s for s in restored.get('segments', []) if str(s.get('location', {}).get('sheet', '')) == name])

    def add_finding(self):
        if not self.selected_doc(): return
        self.tabs.setCurrentIndex(1)
        marks=self.selection_marks(self.manual_kind.currentData())
        if not marks:
            QMessageBox.information(self,'添加脱敏项','请在连续全文中选中文字；也可搜索原词后标记全文相同内容。')
            return
        self.add_marks(marks)

    def add_marks(self, marks):
        doc=self.selected_doc();kept=[]
        for mark in marks:
            overlaps=[f for f in doc.get('findings',[]) if f.get('enabled',True) and f['segment_id']==mark['segment_id'] and mark['start']<f['end'] and mark['end']>f['start']]
            if overlaps:
                if len(overlaps)==1 and overlaps[0]['start']==mark['start'] and overlaps[0]['end']==mark['end']: continue
                QMessageBox.information(self,'选区与已有标记重叠','请取消重叠的旧标记后重新选择，或仅选中尚未标记的文字。')
                return
            kept.append(mark)
        if kept: self.review({'add_many':kept})
        else: self.status_label.setText('选区已经标记，无需重复添加。')

    def split_finding(self):
        finding = self.current_finding()
        if finding:
            self.review({'split': finding['id']})

    def link_entity(self):
        finding = self.current_finding()
        if not finding:
            return
        targets = [e for e in self.state.get('entities', []) if e['id'] != finding.get('entity_id')]
        labels = [f'{e.get("original", "")}  →  {e.get("token", "")}' for e in targets]
        if not labels:
            QMessageBox.information(self, '关联主体', '至少需要两个已识别的实体，才能关联全称与简称。')
            return
        label, ok = QInputDialog.getItem(self, '关联全称 / 简称', '选择同一主体的另一种写法；还原时仍保留各自原词：', labels, 0, False)
        if ok:
            self.review({'link': {'entity_id': finding['entity_id'], 'target_id': targets[labels.index(label)]['id']}})

    def toggle_frame(self, active):
        if active:
            self.word_select_btn.setChecked(False)
        self.original_page.canvas.set_draw_mode(active or self.word_select_btn.isChecked(),
                                                text=self.word_select_btn.isChecked())
        if active:
            self.tabs.setCurrentIndex(0)
            self.status_label.setText('在原件页面拖动框选；区域将永久遮蔽，原件仍保留在本机。')

    def selection_help(self):
        QMessageBox.information(self, '选词和遮蔽',
            '选择“拖选文字”后，在原件拖出一个框，核对选中文字并指定类型。'
            '按 Enter 可把相邻的两个名称分开。无法定位时可在纯文字复核中选词。\n\n'
            '右键点击原有标记可以取消或修正。图章、签名等图像内容请用“框选遮蔽”。'
            'Esc 退出拖选或框选。')

    def toggle_word_selection(self, active):
        if active:
            self.frame_btn.setChecked(False)
            self.tabs.setCurrentIndex(0)
            self.status_label.setText('请在原件拖选文字。松开鼠标后可核对、拆分和标记。')
        self.original_page.canvas.set_draw_mode(active or self.frame_btn.isChecked(), text=active)

    def page_dragged(self, bbox):
        if self.frame_btn.isChecked():
            self.add_region(bbox)
            return
        if not self.word_select_btn.isChecked() or not self.current_id:
            return
        self.word_select_btn.setChecked(False)
        selections = page_selections(self.selected_doc(), self.original_page.index, bbox)
        if not selections:
            self.status_label.setText('未定位到可靠文字。请切换到纯文字复核，或使用“框选遮蔽”处理图片区域。')
            return
        pieces = []
        for part in selections:
            text = self.text_span_by_id[part['segment_id']]['segment']['text']
            pieces.append(text[part['start']:part['end']])
        dialog = ResegmentDialog('\n'.join(pieces), self.manual_kind.currentData(), self)
        dialog.setWindowTitle('核对原件选区')
        dialog.apply_btn.setText('标记选中文字')
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        marks = []
        offset = 0
        for part, text in zip(selections, pieces):
            for item in dialog.parts:
                if offset <= item['start'] < item['end'] <= offset + len(text):
                    marks.append({'segment_id': part['segment_id'], 'kind': item['kind'],
                                  'start': part['start'] + item['start'] - offset,
                                  'end': part['start'] + item['end'] - offset})
            offset += len(text) + 1
        if len(marks) != len(dialog.parts):
            self.status_label.setText('选区无法可靠定位，请在纯文字复核中重新选词。')
            return
        self.manual_kind.setCurrentIndex(dialog.kind_picker.currentIndex())
        self.add_marks(marks)

    def add_region(self, bbox):
        if self.current_id:
            self.frame_btn.setChecked(False)
            page = self.original_page.pages[self.original_page.index] if self.original_page.pages else {}
            region = {'page': self.original_page.index, 'bbox': bbox}
            if page.get('media'):
                region['media'] = page['media']
            self.review({'region': region})

    def undo_region(self):
        regions = (self.selected_doc() or {}).get('regions', [])
        if regions:
            self.review({'remove_region': len(regions) - 1})

    def correct_text(self):
        doc = self.selected_doc() or {}
        seg = next((s for s in doc.get('segments', []) if s['id'] == self.segments.currentData()), None)
        if not seg:
            return
        text, ok = QInputDialog.getMultiLineText(self, '纠正识别文字', '仅用于 OCR 文字；修改后需重新识别和复核：', seg.get('text', ''))
        if ok and text != seg.get('text'):
            self.review({'edit_text': {'segment_id': seg['id'], 'text': text}})

    def generate(self):
        if self.current_id:
            self.submit('generate', [self.current_id], label='生成实际成果并检查残留…')

    def recalculate(self):
        if not self.current_id:
            return
        answer = QMessageBox.question(self, '本地重新计算', '工具将使用离线表格引擎重新计算公式。日期、随机数及部分兼容公式的结果可能改变；宏和外部连接不会运行。\n\n重算后需要重新识别并复核，原始文件仍保留。', QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if answer == QMessageBox.StandardButton.Yes:
            self.submit('recalculate', [self.current_id], label='正在本地重新计算表格…')

    def export_candidate(self):
        destination = QFileDialog.getExistingDirectory(self, '选择脱敏成果保存目录')
        if destination and self.current_id:
            self.submit('export', [self.current_id, destination], label='保存脱敏成果…')

    def copy_candidate(self):
        candidate = (self.selected_doc() or {}).get('candidate') or {}
        if candidate.get('valid'):
            QApplication.clipboard().setText(candidate.get('text', ''))
            self.status_label.setText('已复制脱敏文本。请在准典中粘贴，并避免追加真实姓名等信息。')

    def restore_file(self):
        path, _ = QFileDialog.getOpenFileName(self, '选择准典返回稿', '', '返回稿 (*.docx *.xlsx *.pdf *.txt *.md);;所有文件 (*)')
        if path:
            self.submit('restore', [path], label='检查占位符并生成本地还原稿…')

    def save_restored(self):
        from .storage import app_home
        local_folder=app_home()/'restored';local_folder.mkdir(parents=True,exist_ok=True)
        destination = QFileDialog.getExistingDirectory(self, '选择还原稿本地非同步目录',str(local_folder))
        if destination:
            self.submit('save_restored', [destination], label='保存本地还原稿…')

    def backup(self):
        path, _ = QFileDialog.getSaveFileName(self, '单独保存加密事项备份', '事项备份.zdbackup', '加密事项 (*.zdbackup);;所有文件 (*)')
        if path:
            self.submit('backup', [path], label='生成加密事项备份…')

    def save_position(self, *, lock_after=False):
        if not (self.credentials and self.worker_ready and self.current_page=='review' and self.selected_doc()):
            return False
        position = dict(document_id=self.current_id, page=self.original_page.index, tab=self.tabs.currentIndex())
        if (self.state.get('project') or {}).get('review_position') == position:
            return False
        self.submit('save_position', [self.current_id,position['page'],position['tab']],
                    label='正在保存复核位置…', context={'lock_after':lock_after})
        return True

    def lock(self):
        if not self.save_position(lock_after=True):
            self.submit('close', label='锁定事项并清理临时文件…')

    def show_resources(self):
        status = self.state.get('resources') or {}
        rows = []
        names = {'fonts': '中文字体', 'libreoffice': '文档转换', 'ocr': '扫描识别模型', 'ner': '中文识别模型', 'pdfium': 'PDF 页面处理', 'ocr_runtime': '扫描识别引擎'}
        for key, value in status.get('components', status).items():
            if key == 'ready': continue
            if isinstance(value, dict):
                rows.append(f'{names.get(key, key)}：' + str(value.get('message', value.get('status', '可用' if value.get('ready', value.get('available')) else '需检查'))))
            else:
                rows.append(f'{key}：{value}')
        has = status.get('has') or {}
        rows.append('HaS Q4 增强识别（可选）  ' + (has.get('message') or ('就绪' if has.get('ready') else '本运行包未提供')))
        summary = ('标准资源完整，可进行本地处理。' if status.get('ready') else
                   '可先创建或打开事项。首次使用时会等待相应组件校验完成。' if self.checking_resources else
                   '部分资源未就绪，请检查离线包是否完整。不会自动联网下载。')
        QMessageBox.information(self, '离线资源状态', summary + '\n\n' + '\n'.join(rows))

    def cancel_work(self):
        self.reopen = self.credentials
        self.pending.clear()
        self.active = None
        self.worker_ready = False
        self.bridge.restart()
        self.status_label.setText('已停止任务，正在恢复已保存的事项…')
        self.sync_enabled()

    def retry(self):
        if not self.bridge.alive():
            self.cancel_work()
            return
        if self.last_failed:
            cmd = self.last_failed
            self.retry_btn.hide()
            self.submit(cmd['method'], cmd['args'], cmd['kwargs'], cmd['label'], cmd['context'])

    _review_close = None

    def _abort_review_close(self):
        if self._review_close:
            self._review_close = None
            self.centralWidget().setEnabled(True)

    def closeEvent(self, event):
        methods = {c['method'] for c in (self.active, *self.pending) if c}
        if methods and (self._review_close or methods & {'update_review', 'generate', 'save_position'}):
            self._review_close = 'position' if 'save_position' in methods else 'review'
        elif methods:
            answer = QMessageBox.question(self, '退出工作台', '当前仍有任务。退出将停止任务，已保存的事项可下次继续。', QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        elif not self._review_close and self.save_position():
            self._review_close = 'position'
        if self._review_close and (self.active or self.pending):
            event.ignore()
            self.centralWidget().setEnabled(False)
            self.status_label.setText('正在保存复核进度，完成后自动退出…')
            return
        self.timer.stop()
        self.bridge.stop(graceful=not bool(self.active))
        self.credentials = None
        event.accept()


def run(bridge=None):
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName('准典本地脱敏 · 开源版')
    app.setOrganizationName('Zhundian')
    app.setStyle('Fusion')
    prepare_fonts(app)
    app.setStyleSheet(STYLE)
    window = MainWindow(bridge)
    window.showMaximized()
    return app.exec()


def main():
    return run()


def prepare_fonts(app):
    """Ship the same Chinese typeface used in generated documents, including on clean PCs."""
    from .platform_paths import bundled_resources
    resources = Path(os.environ.get('ZD_REDACTOR_RESOURCES') or bundled_resources())
    font = resources / 'fonts' / 'NotoSansSC-Regular.ttf'
    if font.is_file():
        ident = QFontDatabase.addApplicationFont(str(font))
        families = QFontDatabase.applicationFontFamilies(ident)
        if families:
            app.setFont(QFont(families[0], 10))
