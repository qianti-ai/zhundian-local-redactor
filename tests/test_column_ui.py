"""Column reviews must use the source worksheet and a 1-based column."""
from test_ui import app, window, sample_state
from PySide6.QtWidgets import QMessageBox
import pytest


@pytest.mark.parametrize('mask', [True, False])
def test_confirmed_column_review(window, monkeypatch, mask):
    window.state = sample_state()
    doc = window.state['documents'][0]
    src = {'sheet': '原名称', 'sheet_index': 2, 'cell': 'AB9'}
    doc.update(kind='xlsx', findings=[], segments=[
        {'id':'a', 'location':{'sheet':'清单','sheet_index':0, 'cell':'C5'}, 'text':'1'},
        {'id':'b', 'location':src, 'text':'000000000123'},
        {'id':'c', 'location':{**src, 'comment':True}, 'text':'备注'}],
        candidate={'segments':[{'id':'d', 'location':{**src,'sheet':'〔机构_A〕'}, 'text':'〔账号_B〕'}]})
    window.render_snapshot()
    window.sheet_picker.setCurrentText('原名称')
    assert window.sheet_picker.count() == 2
    assert not window.mark_accounts.isEnabled()
    assert window.source_sheet_model.cells[8, 27] == '000000000123'
    assert window.target_sheet_model.cells[8, 27] == '〔账号_B〕'
    window.source_sheet_table.horizontalHeader().sectionClicked.emit(27)
    control = window.mark_accounts if mask else window.keep_accounts
    assert control.isEnabled()
    monkeypatch.setattr(QMessageBox, 'question', lambda *_: QMessageBox.StandardButton.No)
    control.click()
    assert not window.bridge.sent
    monkeypatch.setattr(QMessageBox, 'question', lambda *_: QMessageBox.StandardButton.Yes)
    control.click()
    assert window.bridge.sent[-1][:2] == ('update_review', ['d1', {
        'account_column': {'sheet_index': 2, 'column': 28, 'enabled': mask}}])
    assert not control.isEnabled()
