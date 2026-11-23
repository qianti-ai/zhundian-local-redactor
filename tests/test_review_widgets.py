"""Synthetic Qt interactions: occurrence identity, exact text hits and selection."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QFont, QPixmap, QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QTextEdit

from local_redactor.review_widgets import PageCanvas, ReviewTextEdit


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def canvas(app, tmp_path):
    image = QPixmap(800, 600); image.fill(QColor('white'))
    path = tmp_path/'synthetic.png'; image.save(str(path))
    widget = PageCanvas(); widget.resize(820, 620); widget.show_image(path)
    widget.show(); app.processEvents()
    widget.set_findings([
        {'id':'f1','entity_id':'person-a','bbox':[40,40,130,80],'enabled':True,'tooltip':'张三 · 第一次'},
        {'id':'f2','entity_id':'person-a','bbox':[40,140,130,180],'enabled':True,'tooltip':'张三 · 第二次'},
        {'id':'f3','entity_id':'person-b','bbox':[240,40,330,80],'enabled':True,'tooltip':'张三 · 不同的人'},
    ])
    yield widget
    if widget._finding_menu: widget._finding_menu.close()
    widget.close(); app.processEvents()


def scene_point(widget, x, y):
    return widget.mapFromScene(QPointF(x,y))


def active_canvas_ids(widget):
    return {item.data(0) for item in widget.finding_items if item.data(1)}


def choose_menu(widget, app, code):
    app.processEvents()
    menu = widget._finding_menu
    assert menu is not None and menu.isVisible()
    action = next(action for action in menu.actions() if action.data() == code)
    QTest.mouseClick(menu,Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,menu.actionGeometry(action).center())
    app.processEvents()


def test_canvas_hover_links_enabled_entity_but_not_same_name(canvas, app):
    hovered=[];canvas.finding_hovered.connect(hovered.append)
    QTest.mouseMove(canvas.viewport(),scene_point(canvas,70,60));app.processEvents()
    assert hovered[-1]=='f1'
    assert active_canvas_ids(canvas)=={'f1','f2'}
    assert next(i for i in canvas.finding_items if i.data(0)=='f2').pen().style()==Qt.PenStyle.SolidLine
    QTest.mouseMove(canvas.viewport(),scene_point(canvas,270,60));app.processEvents()
    assert active_canvas_ids(canvas)=={'f3'}
    QTest.mouseMove(canvas.viewport(),scene_point(canvas,500,400));app.processEvents()
    assert hovered[-1]=='' and not active_canvas_ids(canvas)


def test_canvas_selected_group_and_manual_marks_do_not_clear_each_other(canvas):
    canvas.highlight([[500,300,600,350]])
    mark=canvas.mark_items[0]
    canvas.set_findings(canvas.findings,selected_entity_id='person-a')
    assert canvas.mark_items==[mark] and mark.scene() is canvas.scene()
    assert active_canvas_ids(canvas)=={'f1','f2'}
    canvas.highlight([])
    assert len(canvas.finding_items)==3 and active_canvas_ids(canvas)=={'f1','f2'}
    canvas.set_findings([])
    assert not canvas.finding_items


def test_canvas_click_and_right_click_emit_precise_identity(canvas, app):
    clicks=[];actions=[]
    canvas.finding_clicked.connect(clicks.append)
    canvas.finding_action.connect(lambda ident,action:actions.append((ident,action)))
    QTest.mouseClick(canvas.viewport(),Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,scene_point(canvas,70,60))
    assert clicks==['f1']
    QTest.mouseClick(canvas.viewport(),Qt.MouseButton.RightButton,Qt.KeyboardModifier.NoModifier,scene_point(canvas,70,60))
    choose_menu(canvas,app,'exclude_here')
    assert actions==[('f1','exclude_here')]
    QTest.mouseClick(canvas.viewport(),Qt.MouseButton.RightButton,Qt.KeyboardModifier.NoModifier,scene_point(canvas,70,160))
    choose_menu(canvas,app,'exclude_document_entity')
    assert actions[-1]==('f2','exclude_document_entity')


def test_canvas_pan_and_draw_mode_never_trigger_entity_action(canvas,app):
    clicks=[];actions=[];regions=[];hover=[]
    canvas.finding_clicked.connect(clicks.append)
    canvas.finding_action.connect(lambda *args:actions.append(args))
    canvas.finding_hovered.connect(hover.append)
    canvas.region_selected.connect(regions.append)
    start=scene_point(canvas,70,60);end=scene_point(canvas,115,75)
    QTest.mousePress(canvas.viewport(),Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,start)
    QTest.mouseMove(canvas.viewport(),end,20)
    QTest.mouseRelease(canvas.viewport(),Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,end)
    assert not clicks and not actions
    canvas.set_draw_mode(True)
    QTest.mouseMove(canvas.viewport(),start)
    QTest.mousePress(canvas.viewport(),Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,start)
    QTest.mouseMove(canvas.viewport(),end,20)
    QTest.mouseRelease(canvas.viewport(),Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,end)
    QTest.mouseClick(canvas.viewport(),Qt.MouseButton.RightButton,Qt.KeyboardModifier.NoModifier,start)
    app.processEvents()
    assert regions and not clicks and not actions and canvas._finding_menu is None
    assert not [ident for ident in hover if ident]


def utf16(text):
    return len(text.encode('utf-16-le'))//2


@pytest.fixture
def text_editor(app):
    editor=ReviewTextEdit();editor.resize(560,310);editor.setFont(QFont('Arial',16));editor.setReadOnly(True)
    editor.setPlainText('😀原告张三提出请求。\n再次出现张三。\n另一人张三。')
    editor.show();app.processEvents()
    text=editor.toPlainText();positions=[];start=0
    while (index:=text.find('张三',start))>=0:
        positions.append(utf16(text[:index]));start=index+2
    editor.set_findings([
        {'finding_id':'f1','entity_id':'person-a','start':positions[0],'end':positions[0]+2,'enabled':True,'tooltip':'张三'},
        {'finding_id':'f2','entity_id':'person-a','start':positions[1],'end':positions[1]+2,'enabled':True,'tooltip':'张三'},
        {'finding_id':'f3','entity_id':'person-b','start':positions[2],'end':positions[2]+2,'enabled':True,'tooltip':'同名不同人'},
    ])
    yield editor
    if editor._finding_menu: editor._finding_menu.close()
    if editor._standard_menu: editor._standard_menu.close()
    editor.close();app.processEvents()


def character_point(editor,position):
    cursor=QTextCursor(editor.document());cursor.setPosition(position)
    left=editor.cursorRect(cursor)
    cursor.movePosition(QTextCursor.MoveOperation.NextCharacter)
    right=editor.cursorRect(cursor)
    x=(left.x()+right.x())//2 if left.y()==right.y() and right.x()>left.x() else left.x()+3
    return QPoint(x,left.center().y())


def test_text_utf16_emoji_second_paragraph_and_same_entity_hover(text_editor,app):
    editor=text_editor;hover=[];clicks=[]
    editor.finding_hovered.connect(hover.append);editor.finding_clicked.connect(clicks.append)
    first,second,third=editor.findings
    assert first['start']==4  # The leading emoji consumes two UTF-16 units.
    point=character_point(editor,second['start'])
    assert editor.finding_at(point)['finding_id']=='f2'
    QTest.mouseMove(editor.viewport(),point);app.processEvents()
    assert hover[-1]=='f2'
    selections=editor.extraSelections()
    assert selections[0].format.fontUnderline() and selections[1].format.fontUnderline()
    assert selections[1].format.background().color().name()=='#ead2a2'
    assert not selections[2].format.fontUnderline()
    QTest.mouseClick(editor.viewport(),Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,character_point(editor,third['start']))
    assert clicks==['f3']


def test_text_line_tail_blank_does_not_snap_to_finding(text_editor,app):
    editor=text_editor
    # End the first line with a sensitive item; blank space after it must miss.
    editor.setPlainText('😀张三\n普通第二行')
    editor.set_findings([{'finding_id':'end','entity_id':'e','start':2,'end':4,'enabled':True}])
    app.processEvents()
    hit=character_point(editor,3)
    assert editor.finding_at(hit)['finding_id']=='end'
    assert editor.finding_at(QPoint(editor.viewport().width()-25,hit.y())) is None
    hover=[];editor.finding_hovered.connect(hover.append)
    QTest.mouseMove(editor.viewport(),hit);QTest.mouseMove(editor.viewport(),QPoint(editor.viewport().width()-25,hit.y()))
    assert hover[-1]==''


def test_text_cross_paragraph_drag_preserves_selection_without_actions(text_editor,app):
    editor=text_editor;clicks=[];actions=[]
    editor.finding_clicked.connect(clicks.append)
    editor.finding_action.connect(lambda *args:actions.append(args))
    start=character_point(editor,editor.findings[0]['start'])
    end=character_point(editor,editor.findings[1]['end'])
    QTest.mousePress(editor.viewport(),Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,start)
    QTest.mouseMove(editor.viewport(),end,30)
    QTest.mouseRelease(editor.viewport(),Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,end)
    app.processEvents()
    selection=editor.textCursor().selectedText()
    assert '张三' in selection and '\u2029' in selection
    assert not clicks and not actions
    before=editor.textCursor()
    editor.set_findings(editor.findings,selected_entity_id='person-a')
    assert editor.textCursor().anchor()==before.anchor() and editor.textCursor().position()==before.position()


def test_text_right_click_enabled_occurrence_can_be_excluded(text_editor,app):
    editor=text_editor;actions=[]
    editor.finding_action.connect(lambda ident,action:actions.append((ident,action)))
    point=character_point(editor,editor.findings[1]['start'])
    QTest.mouseClick(editor.viewport(),Qt.MouseButton.RightButton,Qt.KeyboardModifier.NoModifier,point)
    choose_menu(editor,app,'exclude_here')
    assert actions==[('f2','exclude_here')]


def test_text_findings_preserve_external_search_highlight(text_editor):
    editor=text_editor;extra=QTextEdit.ExtraSelection();cursor=QTextCursor(editor.document())
    cursor.setPosition(0);cursor.setPosition(2,QTextCursor.MoveMode.KeepAnchor);extra.cursor=cursor
    extra.format.setBackground(QColor('yellow'))
    editor.setExtraSelections([extra])
    assert len(editor.extraSelections())==4
    editor.set_findings([])
    assert len(editor.extraSelections())==1 and editor.extraSelections()[0].cursor.selectedText()=='😀'


def test_text_wrapped_and_scrolled_coordinates_hit_the_visible_occurrence(text_editor,app):
    editor=text_editor;editor.resize(220,140)
    # Remain scrollable under either the standalone font or a previously
    # installed application-wide stylesheet (which may force a smaller font).
    prefix='背景说明文字。'*120+'😀'
    editor.setPlainText(prefix+'张三提出请求，随后张三补充说明。')
    first=utf16(prefix);second=utf16(prefix+'张三提出请求，随后')
    editor.set_findings([
        {'id':'wrap-first','entity_id':'e','start':first,'end':first+2,'enabled':True},
        {'id':'wrap-second','entity_id':'e','start':second,'end':second+2,'enabled':True},
    ])
    cursor=QTextCursor(editor.document());cursor.setPosition(second)
    editor.setTextCursor(cursor);editor.ensureCursorVisible();app.processEvents()
    assert editor.verticalScrollBar().value()>0
    point=character_point(editor,second)
    assert editor.viewport().rect().contains(point)
    assert editor.finding_at(point)['finding_id']=='wrap-second'
    clicks=[];editor.finding_clicked.connect(clicks.append)
    QTest.mouseClick(editor.viewport(),Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,point)
    assert clicks==['wrap-second']


def test_canvas_selected_occurrence_is_stronger_than_linked_entity(canvas):
    items=[{**item,'selected':item['finding_id']=='f1'} for item in canvas.findings]
    canvas.set_findings(items,selected_entity_id='person-a')
    overlays={item.data(0):item for item in canvas.finding_items}
    assert active_canvas_ids(canvas)=={'f1','f2'}
    assert overlays['f1'].pen().widthF()>overlays['f2'].pen().widthF()
    assert overlays['f1'].brush().color().alpha()>overlays['f2'].brush().color().alpha()
    assert overlays['f1'].pen().color().name()=='#a45a1b'
    assert overlays['f2'].pen().style()==Qt.PenStyle.SolidLine
    # Excluded occurrences stay hidden even if the list still selects one.
    canvas.set_findings([{**item,'selected':item['finding_id']=='f2','enabled':item['finding_id']!='f2'}
                         for item in items],selected_entity_id='person-a')
    overlays={item.data(0):item for item in canvas.finding_items}
    assert 'f2' not in overlays


def test_text_selected_occurrence_differs_from_other_linked_occurrences(text_editor):
    editor=text_editor
    # Use two enabled occurrences to compare selection against entity linking.
    items=[{**item,'enabled':True,'selected':item['finding_id']=='f1'} for item in editor.findings]
    editor.set_findings(items,selected_entity_id='person-a')
    first,second,third=editor.extraSelections()
    assert first.format.background().color().name()=='#e6b978'
    assert second.format.background().color().name()=='#ead2a2'
    assert third.format.background().color().name()=='#e8f0f5'
    assert first.format.underlineColor()!=second.format.underlineColor()
    items[0]['enabled']=False
    editor.set_findings(items,selected_entity_id='person-a')
    assert len(editor.extraSelections())==2
    assert all(selection.cursor.selectionStart()!=items[0]['start'] for selection in editor.extraSelections())


def test_canvas_disabled_findings_are_hidden_and_do_not_steal_smaller_valid_hit(canvas,app):
    items=[
        {'id':'cancelled-block','bbox':[40,40,300,80],'entity_id':'wrong','enabled':False},
        {'id':'valid-parent','bbox':[40,40,220,80],'entity_id':'parent','enabled':True},
        {'id':'valid-child','bbox':[40,40,130,80],'entity_id':'child','enabled':True},
        {'id':'cancelled-small','bbox':[45,45,65,70],'entity_id':'wrong','enabled':False},
    ]
    canvas.set_findings(items)
    assert len(canvas.findings)==4
    assert {item.data(0) for item in canvas.finding_items}=={'valid-parent','valid-child'}
    assert canvas.finding_at(scene_point(canvas,55,60))['finding_id']=='valid-child'
    assert canvas.finding_at(scene_point(canvas,270,60)) is None
    clicks=[];hover=[];actions=[]
    canvas.finding_clicked.connect(clicks.append);canvas.finding_hovered.connect(hover.append)
    canvas.finding_action.connect(lambda *args:actions.append(args))
    QTest.mouseMove(canvas.viewport(),scene_point(canvas,55,60));app.processEvents()
    assert hover[-1]=='valid-child'
    canvas.set_findings([{**item,'enabled':False} for item in items])
    assert hover[-1]=='' and not canvas.finding_items
    QTest.mouseClick(canvas.viewport(),Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,scene_point(canvas,55,60))
    QTest.mouseClick(canvas.viewport(),Qt.MouseButton.RightButton,Qt.KeyboardModifier.NoModifier,scene_point(canvas,55,60))
    assert not clicks and not actions and canvas._finding_menu is None


def test_resegment_menu_action_is_available_on_canvas_and_text(canvas,text_editor,app):
    for widget,point in [(canvas,scene_point(canvas,70,60)),
                         (text_editor,character_point(text_editor,text_editor.findings[0]['start']))]:
        actions=[];widget.finding_action.connect(lambda ident,action:actions.append((ident,action)))
        QTest.mouseClick(widget.viewport(),Qt.MouseButton.RightButton,Qt.KeyboardModifier.NoModifier,point)
        assert any(action.text()=='拆分 / 修正选区' for action in widget._finding_menu.actions())
        choose_menu(widget,app,'resegment')
        assert actions==[('f1','resegment')]


def test_cancelled_combined_name_allows_valid_subitem_and_dragging_each_half(text_editor,app):
    editor=text_editor;editor.setPlainText('示例理工大学星海知库')
    editor.set_findings([
        {'id':'combined','entity_id':'incorrect','start':0,'end':10,'enabled':False,'selected':True},
        {'id':'university','entity_id':'university','start':0,'end':6,'enabled':True},
        {'id':'cancelled-small','entity_id':'incorrect','start':1,'end':3,'enabled':False},
    ])
    assert len(editor.findings)==3 and len(editor.extraSelections())==1
    assert editor.finding_at(character_point(editor,1))['finding_id']=='university'
    assert editor.finding_at(character_point(editor,7)) is None
    clicks=[];actions=[]
    editor.finding_clicked.connect(clicks.append)
    editor.finding_action.connect(lambda *args:actions.append(args))
    for start,end,expected in [(0,6,'示例理工大学'),(6,10,'星海知库')]:
        cursor=QTextCursor(editor.document());cursor.setPosition(start)
        # Start just inside the next character, outside a previous selection's
        # exact right boundary, so Qt does not begin dragging the old selection.
        first=editor.cursorRect(cursor).center()+QPoint(2,0);cursor.setPosition(end)
        last=editor.cursorRect(cursor).center()
        QTest.mousePress(editor.viewport(),Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,first)
        QTest.mouseMove(editor.viewport(),last,30)
        QTest.mouseRelease(editor.viewport(),Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,last)
        assert editor.textCursor().selectedText()==expected
        assert not clicks and not actions
        # Even selection inside the enabled university goes to the normal
        # text menu, so Copy is not replaced by finding actions.
        QTest.mouseClick(editor.viewport(),Qt.MouseButton.RightButton,Qt.KeyboardModifier.NoModifier,
                         character_point(editor,start))
        app.processEvents()
        menu=editor._standard_menu
        assert menu is not None and editor._finding_menu is None
        copy_action=next(action for action in menu.actions()
                         if 'copy' in action.text().lower() or '复制' in action.text())
        assert copy_action.isEnabled() and editor.textCursor().selectedText()==expected
        # This test runs on Qt's offscreen platform, using its private clipboard.
        assert app.platformName()=='offscreen'
        QTest.mouseClick(menu,Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,
                         menu.actionGeometry(copy_action).center())
        app.processEvents()
        assert app.clipboard().text()==expected


def test_reselection_inside_preselected_full_name_starts_fresh_readonly_drag(text_editor,app):
    editor=text_editor;editor.setPlainText('示例理工大学星海知库')
    editor.set_findings([{'id':'cancelled','entity_id':'incorrect','start':0,'end':10,'enabled':False}])
    cursor=QTextCursor(editor.document());cursor.setPosition(0)
    cursor.setPosition(10,QTextCursor.MoveMode.KeepAnchor);editor.setTextCursor(cursor)
    first_cursor=QTextCursor(editor.document());first_cursor.setPosition(0)
    first=editor.cursorRect(first_cursor).center()+QPoint(2,0)
    first_cursor.setPosition(6);last=editor.cursorRect(first_cursor).center()
    actions=[];editor.finding_action.connect(lambda *args:actions.append(args))
    QTest.mousePress(editor.viewport(),Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,first)
    QTest.mouseMove(editor.viewport(),last,30)
    QTest.mouseRelease(editor.viewport(),Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,last)
    assert editor.textCursor().selectedText()=='示例理工大学'
    assert not actions
    # Shift extends the newly selected prefix instead of discarding its anchor.
    first_cursor.setPosition(10);end=editor.cursorRect(first_cursor).center()
    QTest.mouseClick(editor.viewport(),Qt.MouseButton.LeftButton,Qt.KeyboardModifier.ShiftModifier,end)
    assert editor.textCursor().selectedText()=='示例理工大学星海知库'
