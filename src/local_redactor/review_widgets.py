"""Local review surfaces with occurrence-aware, non-destructive interactions."""
from __future__ import annotations

import html
import math

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap, QTextCursor, QTextLine
from PySide6.QtWidgets import (
    QApplication, QGraphicsScene, QGraphicsView, QMenu, QTextEdit, QToolTip,
)


def _identity(item):
    return str(item.get('finding_id') or item.get('id') or '')


def _entity(item):
    # Missing entity IDs must never join otherwise unrelated occurrences.
    return ('entity', str(item['entity_id'])) if item.get('entity_id') else ('finding', _identity(item))


class _FindingSupport:
    def _init_findings(self):
        self.findings = []
        self.selected_entity_id = None
        self._hovered_finding_id = ''
        self._hovered_entity = None
        self._press_position = None
        self._press_scroll = None
        self._pressed_finding_id = ''
        self._pointer_dragged = False
        self._press_modifiers = Qt.KeyboardModifier.NoModifier
        self._right_pressed_finding = ''
        self._finding_menu = None
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)

    def _assign_findings(self, items, selected_entity_id):
        self.findings = items
        self.selected_entity_id = str(selected_entity_id) if selected_entity_id is not None else None
        hovered = next((item for item in items if item.get('enabled', True)
                        and _identity(item) == self._hovered_finding_id), None)
        if hovered is None and self._hovered_finding_id:
            self._hovered_finding_id = ''
            self._hovered_entity = None
            QToolTip.hideText()
            self.finding_hovered.emit('')
        elif hovered:
            self._hovered_entity = _entity(hovered)
        self._refresh_findings()

    def _active_finding(self, item):
        return (bool(item.get('selected')) or _entity(item) == self._hovered_entity or
                (self.selected_entity_id is not None and item.get('entity_id') is not None
                 and str(item['entity_id']) == self.selected_entity_id))

    def _set_hover(self, item, global_position=None):
        ident = _identity(item) if item else ''
        if ident != self._hovered_finding_id:
            self._hovered_finding_id = ident
            self._hovered_entity = _entity(item) if item else None
            self._refresh_findings()
            self.finding_hovered.emit(ident)
        if item and item.get('tooltip') and global_position is not None:
            # Qt auto-detects rich text; escape material-derived strings first.
            tooltip = '<qt>' + html.escape(str(item['tooltip'])).replace('\n', '<br>') + '</qt>'
            QToolTip.showText(global_position, tooltip, self.viewport())
        elif not item:
            QToolTip.hideText()

    def _remember_press(self, event):
        self._press_position = event.position().toPoint()
        self._press_scroll = (self.horizontalScrollBar().value(), self.verticalScrollBar().value())
        item = self.finding_at(self._press_position)
        self._pressed_finding_id = _identity(item) if item else ''
        self._pointer_dragged = False
        self._press_modifiers = event.modifiers()

    def _track_drag(self, event):
        if self._press_position is not None:
            distance = (event.position().toPoint() - self._press_position).manhattanLength()
            self._pointer_dragged |= distance >= QApplication.startDragDistance()

    def _finish_click(self, event, *, selection=False):
        self._track_drag(event)
        if self._press_scroll != (self.horizontalScrollBar().value(), self.verticalScrollBar().value()):
            self._pointer_dragged = True
        item = self.finding_at(event.position().toPoint())
        if (self._pressed_finding_id and not self._pointer_dragged and not selection
                and self._press_modifiers == Qt.KeyboardModifier.NoModifier
                and item and _identity(item) == self._pressed_finding_id):
            self.finding_clicked.emit(self._pressed_finding_id)
        self._press_position = None
        self._pressed_finding_id = ''

    def _open_finding_menu(self, item, global_position):
        if self._finding_menu is not None and self._finding_menu.isVisible():
            return
        menu = QMenu(self)
        self._finding_menu = menu
        enabled = item.get('enabled', True)
        choices = [
            ('取消此处脱敏' if enabled else '恢复此处脱敏', 'exclude_here' if enabled else 'include_here'),
            ('取消本文件同项' if enabled else '恢复本文件同项',
             'exclude_document_entity' if enabled else 'include_document_entity'),
            ('拆分 / 修正选区', 'resegment'),
            ('查看出现位置', 'locate'),
        ]
        ident = _identity(item)
        for label, code in choices:
            action = menu.addAction(label)
            action.setData(code)
            action.triggered.connect(lambda checked=False, key=code, finding=ident:
                                     self.finding_action.emit(finding, key))
        def closed():
            if self._finding_menu is menu:
                self._finding_menu = None
            menu.deleteLater()
        menu.aboutToHide.connect(closed)
        QToolTip.hideText()
        menu.popup(global_position)

    def _right_press(self, event):
        if event.button() != Qt.MouseButton.RightButton:
            return False
        item = self.finding_at(event.position().toPoint())
        self._right_pressed_finding = _identity(item) if item else ''
        if item:
            event.accept()
            return True
        return False

    def _right_release(self, event):
        if event.button() != Qt.MouseButton.RightButton or not self._right_pressed_finding:
            return False
        item = self.finding_at(event.position().toPoint())
        if item and _identity(item) == self._right_pressed_finding:
            self._open_finding_menu(item, event.globalPosition().toPoint())
        self._right_pressed_finding = ''
        event.accept()
        return True


class PageCanvas(QGraphicsView, _FindingSupport):
    """Image preview. Manual marks and finding overlays have separate lifetimes."""
    region_selected = Signal(list)
    finding_hovered = Signal(str)
    finding_clicked = Signal(str)
    finding_action = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.image_rect = QRectF()
        self.draw_mode = False
        self.select_text = False
        self.anchor = None
        self.rubber = None
        self.mark_items = []
        self.finding_items = []
        self.fit_mode = 'width'
        self._init_findings()

    def show_image(self, path):
        self.scene().clear()
        self.mark_items = []
        self.finding_items = []
        self.rubber = None
        self.anchor = None
        self.image_rect = QRectF()
        self._assign_findings([], None)
        pixmap = QPixmap(str(path)) if path else QPixmap()
        if pixmap.isNull():
            self.scene().addText('尚无页面预览')
            return
        self.scene().addPixmap(pixmap)
        self.image_rect = QRectF(0, 0, pixmap.width(), pixmap.height())
        self.scene().setSceneRect(self.image_rect)
        if self.fit_mode == 'width': self.fit_width()
        elif self.fit_mode == 'page': self.fit()
        self.verticalScrollBar().setValue(self.verticalScrollBar().minimum())

    def fit(self):
        self.fit_mode = 'page'
        if not self.image_rect.isEmpty():
            self.fitInView(self.image_rect, Qt.AspectRatioMode.KeepAspectRatio)

    def fit_width(self):
        self.fit_mode = 'width'
        if not self.image_rect.isEmpty():
            top = max(0, self.mapToScene(self.viewport().rect().topLeft()).y())
            self.resetTransform()
            ratio = max(1, self.viewport().width()-12) / self.image_rect.width()
            self.scale(ratio, ratio)
            self.centerOn(self.image_rect.center().x(), top + self.viewport().height() / ratio / 2)

    def zoom(self, factor):
        self.fit_mode = 'manual'
        self.scale(factor, factor)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.fit_mode == 'width': self.fit_width()
        elif self.fit_mode == 'page': self.fit()

    def highlight(self, boxes, reveal=False):
        for item in self.mark_items:
            self.scene().removeItem(item)
        self.mark_items = []
        for box in boxes:
            if box and len(box) == 4:
                rect = QRectF(box[0], box[1], box[2] - box[0], box[3] - box[1])
                item = self.scene().addRect(rect, QPen(QColor('#ba8d35'), 2), QColor(241, 198, 86, 60))
                item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
                item.setZValue(3)
                self.mark_items.append(item)
                if reveal: self.ensureVisible(rect, 30, 45)

    def set_findings(self, items, selected_entity_id=None):
        normalized = []
        for item in items or []:
            box = item.get('bbox')
            if not _identity(item) or not box or len(box) != 4:
                continue
            try:
                box = [float(value) for value in box]
            except (ValueError, TypeError):
                continue
            if not all(math.isfinite(value) for value in box) or box[2] <= box[0] or box[3] <= box[1]:
                continue
            normalized.append({**item, 'finding_id': _identity(item), 'bbox': box})
        self._assign_findings(normalized, selected_entity_id)

    def _refresh_findings(self):
        for item in self.finding_items:
            self.scene().removeItem(item)
        self.finding_items = []
        for finding in self.findings:
            if not finding.get('enabled', True):
                continue
            box = finding['bbox']
            active = self._active_finding(finding)
            selected = bool(finding.get('selected'))
            enabled = finding.get('enabled', True)
            color = QColor('#a45a1b' if selected and enabled else '#59636f' if selected else
                           '#b1843e' if active else '#3a7293' if enabled else '#909aa5')
            pen = QPen(color, 3.0 if selected else 2.0 if active else 1.2)
            pen.setCosmetic(True)
            if not enabled: pen.setStyle(Qt.PenStyle.DashLine)
            fill = QColor('#dfad68' if selected and enabled else '#7f8b99' if selected else
                          '#e8c786' if active and enabled else '#8bb4cd' if enabled else '#a6adb5')
            fill.setAlpha(105 if selected else 85 if active else 35)
            item = self.scene().addRect(QRectF(box[0], box[1], box[2]-box[0], box[3]-box[1]), pen, fill)
            item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            item.setZValue(2 if active else 1)
            item.setData(0, _identity(finding))
            item.setData(1, active)
            self.finding_items.append(item)

    def finding_at(self, position):
        if self.draw_mode or self.image_rect.isEmpty():
            return None
        point = self.mapToScene(position)
        if not self.image_rect.contains(point):
            return None
        matches = [item for item in self.findings if item.get('enabled', True) and
                   QRectF(item['bbox'][0], item['bbox'][1], item['bbox'][2]-item['bbox'][0],
                          item['bbox'][3]-item['bbox'][1]).contains(point)]
        return min(matches, key=lambda item: (item['bbox'][2]-item['bbox'][0]) *
                   (item['bbox'][3]-item['bbox'][1])) if matches else None

    def set_draw_mode(self, active, *, text=False):
        if self.rubber is not None:
            self.scene().removeItem(self.rubber)
            self.rubber = None
        self.anchor = None
        self.draw_mode = active
        self.select_text = active and text
        self._press_position = None
        self._pressed_finding_id = ''
        self._right_pressed_finding = ''
        if active:
            self._set_hover(None)
            if self._finding_menu is not None: self._finding_menu.close()
        self.setDragMode(QGraphicsView.DragMode.NoDrag if active else QGraphicsView.DragMode.ScrollHandDrag)
        self.setCursor(Qt.CursorShape.IBeamCursor if self.select_text else
                       Qt.CursorShape.CrossCursor if active else Qt.CursorShape.ArrowCursor)

    def mousePressEvent(self, event):
        if self.draw_mode:
            if event.button() == Qt.MouseButton.LeftButton and not self.image_rect.isEmpty():
                self.anchor = self.mapToScene(event.position().toPoint())
                if self.image_rect.contains(self.anchor):
                    pen = QPen(QColor('#255f85' if self.select_text else '#bd4f42'), 2)
                    fill = QColor(39, 107, 155, 56) if self.select_text else QColor(190, 65, 52, 50)
                    self.rubber = self.scene().addRect(QRectF(self.anchor, self.anchor), pen, fill)
                    self.rubber.setZValue(4)
                    return
                self.anchor = None
            super().mousePressEvent(event)
            return
        if self._right_press(event): return
        if event.button() == Qt.MouseButton.LeftButton: self._remember_press(event)
        super().mousePressEvent(event)

    def _drag_rect(self, event):
        rect = QRectF(self.anchor, self.mapToScene(event.position().toPoint())).normalized()
        if self.select_text and rect.height() < 3:
            rect = rect.adjusted(0, -1.5, 0, 1.5)
        return rect.intersected(self.image_rect)

    def mouseMoveEvent(self, event):
        if self.anchor is not None and self.rubber is not None:
            self.rubber.setRect(self._drag_rect(event))
            return
        self._track_drag(event)
        if not self.draw_mode and not event.buttons():
            self._set_hover(self.finding_at(event.position().toPoint()), event.globalPosition().toPoint())
        else:
            self._set_hover(None)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.anchor is not None and self.rubber is not None:
            rect = self._drag_rect(event)
            self.scene().removeItem(self.rubber)
            self.rubber = None
            self.anchor = None
            if rect.width() >= 3 and rect.height() >= (1 if self.select_text else 3):
                self.region_selected.emit([round(rect.left(), 2), round(rect.top(), 2), round(rect.right(), 2), round(rect.bottom(), 2)])
            return
        if self.draw_mode:
            super().mouseReleaseEvent(event)
            return
        if self._right_release(event): return
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton: self._finish_click(event)

    def contextMenuEvent(self, event):
        if self.draw_mode:
            event.accept()
            return
        item = self.finding_at(event.pos())
        if item:
            self._open_finding_menu(item, event.globalPos())
            event.accept()
        else:
            super().contextMenuEvent(event)

    def leaveEvent(self, event):
        self._set_hover(None)
        super().leaveEvent(event)

    def viewportEvent(self, event):
        if event.type() == QEvent.Type.Leave:
            self._set_hover(None)
        return super().viewportEvent(event)


class ReviewTextEdit(QTextEdit, _FindingSupport):
    """Continuous review text; all finding offsets are Qt UTF-16 positions."""
    finding_hovered = Signal(str)
    finding_clicked = Signal(str)
    finding_action = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._base_selections = []
        self._standard_menu = None
        self._selection_context_pressed = False
        self._init_findings()
        self.document().contentsChanged.connect(self._clear_changed_findings)

    def _clear_changed_findings(self):
        if self.findings:
            self._assign_findings([], None)

    def set_findings(self, items, selected_entity_id=None):
        normalized = []
        limit = self.document().characterCount()-1
        for item in items or []:
            try:
                start, end = int(item['start']), int(item['end'])
            except (KeyError, ValueError, TypeError):
                continue
            if _identity(item) and 0 <= start < end <= limit:
                normalized.append({**item, 'finding_id': _identity(item), 'start': start, 'end': end})
        self._assign_findings(normalized, selected_entity_id)

    def setExtraSelections(self, selections):
        self._base_selections = list(selections)
        self._refresh_findings()

    def _refresh_findings(self):
        selections = list(self._base_selections)
        for item in self.findings:
            if not item.get('enabled', True):
                continue
            active = self._active_finding(item)
            chosen = bool(item.get('selected'))
            enabled = item.get('enabled', True)
            selected = QTextEdit.ExtraSelection()
            cursor = QTextCursor(self.document())
            cursor.setPosition(item['start'])
            cursor.setPosition(item['end'], QTextCursor.MoveMode.KeepAnchor)
            selected.cursor = cursor
            selected.format.setBackground(QColor('#e6b978' if chosen and enabled else
                                                 '#bcc6d0' if chosen else
                                                 '#ead2a2' if active and enabled else
                                                 '#d2dce5' if active else
                                                 '#e8f0f5' if enabled else '#eef0f2'))
            if active or not enabled:
                selected.format.setUnderlineColor(QColor('#9d541c' if chosen and enabled else
                                                        '#59636f' if chosen else
                                                        '#ad8555' if active else '#929aa2'))
                selected.format.setFontUnderline(True)
            selections.append(selected)
        super().setExtraSelections(selections)

    def finding_at(self, position):
        if not self.viewport().rect().contains(position):
            return None
        # cursorForPosition alone snaps to nearby text, including the blank area
        # after a line. First restrict the pointer to the actual laid-out line.
        cursor = self.cursorForPosition(position)
        block = cursor.block()
        layout = block.layout()
        if layout is None:
            return None
        point = QPointF(position.x()+self.horizontalScrollBar().value(),
                        position.y()+self.verticalScrollBar().value())
        point -= layout.position()
        for index in range(layout.lineCount()):
            line = layout.lineAt(index)
            if not line.naturalTextRect().contains(point):
                continue
            offset = line.xToCursor(point.x(), QTextLine.CursorPosition.CursorOnCharacter)
            if offset >= line.textStart()+line.textLength():
                return None
            at = block.position()+offset
            matches = [item for item in self.findings if item.get('enabled', True)
                       and item['start'] <= at < item['end']]
            return min(matches, key=lambda item: item['end']-item['start']) if matches else None
        return None

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton and self.textCursor().hasSelection():
            # Preserve a deliberately selected substring for normal Copy / text
            # actions, even when that substring overlaps an enabled finding.
            self._selection_context_pressed = True
            self._right_pressed_finding = ''
            event.accept()
            return
        if (event.button() == Qt.MouseButton.LeftButton
                and event.modifiers() == Qt.KeyboardModifier.NoModifier):
            cursor = self.textCursor()
            at = self.cursorForPosition(event.position().toPoint()).position()
            if cursor.hasSelection() and (self.isReadOnly() or
                                           not cursor.selectionStart() <= at < cursor.selectionEnd()):
                # The read-only review surface uses drags to choose a new span,
                # never to drag the old selection elsewhere. Shift expansion
                # and right-click Copy retain the existing selection.
                cursor.clearSelection()
                self.setTextCursor(cursor)
        if self._right_press(event): return
        if event.button() == Qt.MouseButton.LeftButton: self._remember_press(event)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        self._track_drag(event)
        if not event.buttons():
            self._set_hover(self.finding_at(event.position().toPoint()), event.globalPosition().toPoint())
        else:
            self._set_hover(None)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton and self._selection_context_pressed:
            self._selection_context_pressed = False
            self._open_standard_menu(event.globalPosition().toPoint())
            event.accept()
            return
        if self._right_release(event): return
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            self._finish_click(event, selection=self.textCursor().hasSelection())

    def contextMenuEvent(self, event):
        if self.textCursor().hasSelection() or self._selection_context_pressed:
            self._selection_context_pressed = False
            self._open_standard_menu(event.globalPos())
            event.accept()
            return
        item = self.finding_at(event.pos())
        if item:
            self._open_finding_menu(item, event.globalPos())
            event.accept()
        else:
            super().contextMenuEvent(event)

    def _open_standard_menu(self, global_position):
        if self._standard_menu is not None and self._standard_menu.isVisible():
            return
        menu = self.createStandardContextMenu()
        self._standard_menu = menu
        def closed():
            if self._standard_menu is menu:
                self._standard_menu = None
            menu.deleteLater()
        menu.aboutToHide.connect(closed)
        QToolTip.hideText()
        menu.popup(global_position)

    def leaveEvent(self, event):
        self._set_hover(None)
        super().leaveEvent(event)

    def viewportEvent(self, event):
        if event.type() == QEvent.Type.Leave:
            self._set_hover(None)
        return super().viewportEvent(event)
