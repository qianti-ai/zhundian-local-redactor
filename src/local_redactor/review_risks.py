"""Risk inspector. A decision always applies to explicit occurrences in one file."""
from __future__ import annotations

from html import escape

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMessageBox,
    QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)


SOURCES = {
    'has': 'HaS 增强识别', 'ocr': '扫描识别', 'dual_ocr': '双路 OCR', 'visual': '图像检查',
    'alias': '简称关联', 'boundary': '机构边界', 'excel': '表格检查', 'rule': '本地规则',
    'barcode': '条形码', 'qr': '二维码', 'seal': '印章', 'edge_seal': '骑缝章', 'ocr_gap': '未读文字',
    'migration': '旧版复核记录', 'ner': '实体识别',
}


def pending(risk):
    return risk.get('decision', 'pending') == 'pending'


def _boundary_preview(change):
    return f"当前　{change['before']}\n建议　{change['after']}"


def counts(doc):
    risks = doc.get('risks', [])
    left = sum(pending(r) for r in risks)
    high = sum(pending(r) and r['level'] == 'high' for r in risks)
    return len(risks), left, high


def _plain_label():
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return label


class RiskPanel(QWidget):
    """The queue crosses files. Pending checkboxes never cross a file boundary."""

    locate = Signal(str, str)
    decide = Signal(dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.records = {}
        self.visible_ids = []
        self.checked = set()
        self.document_id = None
        self.summary = _plain_label()
        self.summary.setObjectName('section')
        self.summary.setMinimumHeight(42)
        box = QVBoxLayout(self)
        box.setContentsMargins(4, 6, 4, 4)
        box.addWidget(self.summary)
        bar = QHBoxLayout()
        self.previous = QPushButton('上一处风险')
        self.next = QPushButton('下一处风险')
        for control, step in ((self.previous, -1), (self.next, 1)):
            control.clicked.connect(lambda _checked=False, step=step: self.move(step))
            control.setToolTip('按风险等级在整个事项内逐处定位')
            bar.addWidget(control)
        box.addLayout(bar)
        self.only_open = QCheckBox('仅看未处理项')
        self.only_open.setChecked(True)
        self.only_open.toggled.connect(self.fill)
        filters = QHBoxLayout()
        filters.addWidget(self.only_open)
        filters.addStretch()
        self.select_similar = QPushButton('勾选同类')
        self.select_similar.setToolTip('勾选当前文件中同类且操作相同的未处理项。黑白章、方章和骑缝章分开勾选。')
        self.select_similar.clicked.connect(self.toggle_similar)
        filters.addWidget(self.select_similar)
        box.addLayout(filters)
        self.items = QListWidget()
        self.items.setUniformItemSizes(True)
        self.items.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.items.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.items.currentItemChanged.connect(self._select)
        self.items.itemChanged.connect(self._toggle)
        box.addWidget(self.items, 1)
        self.details = _plain_label()
        self.details.setMaximumHeight(98)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        box.addWidget(self.details)
        decisions = QHBoxLayout()
        self.mask, self.keep = QPushButton('遮蔽'), QPushButton('保留')
        self.mask.setObjectName('primary')
        self.reset = QPushButton('撤销决定')
        for control, value in ((self.mask, 'mask'), (self.keep, 'keep'), (self.reset, 'pending')):
            control.clicked.connect(lambda _checked=False, value=value: self.apply(value))
            decisions.addWidget(control)
        box.addLayout(decisions)
        self.hint = _plain_label()
        self.hint.setObjectName('subtle')
        box.addWidget(self.hint)
        self.bind([], None)

    def bind(self, documents, document_id):
        self.document_id = document_id
        self.records = {(doc['id'], risk['id']): risk
                        for doc in documents for risk in doc.get('risks', [])}
        doc = next((d for d in documents if d['id'] == document_id), {})
        self.locations = {s['id']: s.get('location', {}) for s in doc.get('segments', [])}
        total, left, high = counts(doc)
        unresolved = sum(pending(r) for r in self.records.values())
        self.summary.setText(f'本文件已处理 {total-left}/{total}  ·  高风险待处理 {high}\n'
                             f'本事项已处理 {len(self.records)-unresolved}/{len(self.records)}')
        self.fill()

    def fill(self):
        self.visible_ids = sorted(
            [key for key, risk in self.records.items() if pending(risk) or not self.only_open.isChecked()],
            key=lambda key: (not pending(self.records[key]), self.records[key]['level'] != 'high',
                             'boundary_change' not in self.records[key]))
        self.items.blockSignals(True)
        self.items.clear()
        self.checked.clear()
        self.rows = {}
        for key in self.visible_ids:
            if key[0] != self.document_id:
                continue
            risk = self.records[key]
            high = risk['level'] == 'high'
            label = {'mask': '将遮蔽' if risk.get('region_id') else '已采纳', 'keep': '已保留'}.get(
                risk.get('decision'), '高风险' if high else '建议复核')
            loc = self.locations.get(risk.get('segment_id'), {})
            page = risk.get('page') if risk.get('page') is not None else loc.get('page')
            place = (f"{loc['sheet']} {loc.get('cell', '')}" if loc.get('sheet') else
                     '嵌入图片' if risk.get('media') or loc.get('media') else
                     f'第 {page+1} 页' if isinstance(page, int) else '正文')
            short = ' '.join((risk.get('original') or risk.get('reason', '')).split())
            if change := risk.get('boundary_change'):
                label = 'HaS 机构边界' if pending(risk) else label
                short = change['before'] + ' → ' + change['after']
            item = QListWidgetItem(f'{label}  ·  {place}\n{short[:100]}')
            item.setToolTip('<qt>' + escape(short) + '</qt>')
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setCheckState(Qt.CheckState.Unchecked)
            if high and pending(risk):
                item.setForeground(QColor('#963b1f'))
            self.rows[key] = self.items.count()
            self.items.addItem(item)
        self.items.blockSignals(False)
        for control in (self.previous, self.next):
            control.setEnabled(bool(self.visible_ids))
        self.refresh()

    def _current(self):
        item = self.items.currentItem()
        return tuple(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def move(self, step):
        if not self.visible_ids:
            return
        key = self._current()
        if key not in self.visible_ids:
            index = 0 if step > 0 else -1
        else:
            index = (self.visible_ids.index(key) + step) % len(self.visible_ids)
        target = self.visible_ids[index]
        if target[0] != self.document_id and self.checked:
            if QMessageBox.question(self, '切换材料', '尚有勾选项未处理，切换文件会清空勾选。继续吗？',
                                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
        self.locate.emit(*target)

    def focus_record(self, doc_id, risk_id):
        key = (doc_id, risk_id)
        if key in self.rows:
            self.items.blockSignals(True)
            self.items.setCurrentRow(self.rows[key])
            self.items.scrollToItem(self.items.currentItem())
            self.items.blockSignals(False)
            self.refresh()

    def _select(self, item):
        if item:
            self.locate.emit(*self._current())

    def _toggle(self, item):
        key = tuple(item.data(Qt.ItemDataRole.UserRole))
        if item.checkState() == Qt.CheckState.Checked:
            self.checked.add(key)
        else:
            self.checked.discard(key)
        self.refresh()

    def _target_keys(self):
        key = self._current()
        if self.checked:
            return sorted(self.checked, key=self.rows.get)
        return [key] if key in self.rows else []

    def toggle_similar(self):
        selected = self.records.get(self._current())
        if self.checked:
            self.checked.clear()
        elif selected:
            def category(r):
                return (r['source'], r['level'], r.get('kind'), r.get('action_label'),
                        bool(r.get('conflict')), r.get('ink'), r.get('shape'))
            self.checked = {key for key in self.rows if pending(self.records[key])
                            and category(self.records[key]) == category(selected)}
        self.items.blockSignals(True)
        for key, row in self.rows.items():
            state = Qt.CheckState.Checked if key in self.checked else Qt.CheckState.Unchecked
            self.items.item(row).setCheckState(state)
        self.items.blockSignals(False)
        self.refresh()

    def refresh(self):
        keys = self._target_keys()
        current = self.records.get(self._current())
        self.select_similar.setText('清空勾选' if self.checked else '勾选同类')
        self.select_similar.setEnabled(bool(self.checked or (current and pending(current))))
        if current:
            source = current.get('source', '')
            region_label = current.get('original') if current.get('region_id') else None
            detail = f'{region_label or SOURCES.get(source, source)}  ·  {current.get("reason", "")}'
            if change := current.get('boundary_change'):
                detail = _boundary_preview(change)
                if current.get('manual_only'):
                    detail += '\n' + current['reason']
                elif change['exposed']:
                    detail += '\n不再遮蔽　' + '、'.join(change['exposed'])
                else:
                    detail += '\n【】内为机构名称，每个选区单独替换。'
            elif current.get('original') and not region_label:
                detail += '\n' + current['original']
        elif self.items.count():
            detail = '点击条目定位到原件。高风险须明确处理后才能导出。'
        elif self.visible_ids:
            detail = '本文件没有符合条件的风险。点击“下一处风险”检查其他材料。'
        else:
            detail = '没有符合条件的风险，请继续核对原件和脱敏成果。'
        self.details.setText(detail)
        self.details.setToolTip('<qt>' + escape(detail).replace('\n', '<br>') + '</qt>')
        self.hint.setText(f'操作仅应用到勾选的 {len(keys)} 项' if self.checked else
                          '勾选可批量处理。取消筛选可撤销决定。')
        actions = {self.records[k].get('action_label') or '遮蔽' for k in keys}
        action = next(iter(actions)) if len(actions) == 1 else '遮蔽'
        if len(keys) > 1 and any(self.records[k].get('boundary_change', {}).get('exposed') for k in keys):
            actions.clear()
            self.hint.setText('缩短选区会使部分文字可见，请取消勾选后逐项核对。')
        self.keep.setText('不采纳' if keys and all(self.records[k]['source'] == 'has' for k in keys) else '保留')
        self.mask.setText(action if len(action) <= 8 else '采纳建议')
        self.mask.setToolTip(action if len(actions) <= 1 else '请分开处理不同类型的建议')
        self.mask.setEnabled(bool(keys) and len(actions) == 1 and
                             all(self.records[k]['source'] != 'migration' and not self.records[k].get('manual_only')
                                 for k in keys))
        self.keep.setEnabled(bool(keys))
        self.reset.setVisible(bool(keys) and all(not pending(self.records[k]) for k in keys))
        self.select_similar.setVisible(len(self.visible_ids)>1)
        for control in (self.previous, self.next):
            control.setVisible(len(self.visible_ids)>1)
        self.reset.setEnabled(bool(keys) and all(not pending(self.records[k]) for k in keys))

    def apply(self, decision):
        keys = self._target_keys()
        if not keys or not self.isEnabled():
            return
        request = {'ids': [key[1] for key in keys], 'decision': decision}
        current = self.records[keys[0]]
        change = current.get('boundary_change')
        if decision == 'mask' and not self.mask.isEnabled():
            return
        if decision == 'mask' and change and change['exposed']:
            detail = escape(_boundary_preview(change)).replace('\n', '<br>')
            shown = '、'.join('“' + escape(part) + '”' for part in change['exposed'])
            note = (f'<qt>{detail}<br><br>【】内的机构名将替换为代号。<br>'
                    f'<b>原来遮蔽的 {shown} 将以原文显示。</b><br>确认仅调整这一处吗？</qt>')
            if QMessageBox.question(self, '核对机构边界', note,
                                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
            request['approved_boundary_id'] = current['id']
        elif decision == 'keep' or len(keys) > 1 or current['source'] == 'alias':
            action = {'keep': '明确保留', 'mask': self.mask.text(), 'pending': '撤销决定'}[decision]
            note = '保留的内容可能出现在外发文件中。' if decision == 'keep' else ''
            if decision == 'keep' and all(self.records[k]['source'] == 'has' for k in keys):
                action = '不采纳'
                note = '将使用采纳这些建议前的标记。'
            if decision == 'mask' and self.records[keys[0]]['source'] == 'alias':
                note = '将同时查找并关联本文件中的全称和简称。'
            if QMessageBox.question(self, '复核风险',
                                    f'将对当前文件中的 {len(keys)} 项执行“{action}”。{note}继续吗？',
                                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
        self.decide.emit({'risk_decision': request})
