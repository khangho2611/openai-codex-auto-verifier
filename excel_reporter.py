"""Excel report writer for account lifecycle state."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

REPORT_COLUMNS = ['STT', 'Email', 'Password', 'Trạng thái', 'Chi tiết', 'SĐT xác minh', 'IP thực hiện', 'Trạng thái Ngâm / Proxy', 'Thời gian cập nhật']

_STATUS_FILL = {
    'ActiveProxy': 'C6EFCE', 'Error': 'FFC7CE', 'Deactivated': 'FFC7CE',
    'RawAging': 'FFEB9C', 'JsonAging': 'FFEB9C', 'ReadyForVer': 'DDEBF7', 'Pending': 'FFFFFF',
}


def write_report(accounts, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = 'Accounts'
    ws.append(REPORT_COLUMNS)
    for cell in ws[1]:
        cell.font = Font(bold=True, color='FFFFFF')
        cell.fill = PatternFill('solid', fgColor='305496')
        cell.alignment = Alignment(horizontal='center')
    for index, row in enumerate(accounts, 1):
        status = row.get('status')
        json_name = Path(str(row.get('json_filename') or '')).name
        proxy_status = {'ActiveProxy': 'Đã nạp Proxy', 'JsonAging': f"Đang ngâm JSON ({json_name})" if json_name else 'Đang ngâm JSON', 'RawAging': 'Đang ngâm acc thô', 'ReadyForVer': 'Sẵn sàng Ver'}.get(status, status or '')
        ws.append([index, row.get('email', ''), row.get('password', ''), row.get('status', ''), row.get('detail', ''),
                   row.get('phone', ''), row.get('ip', ''), proxy_status, row.get('updated_at', '')])
        fill = _STATUS_FILL.get(str(row.get('status', '')), 'FFFFFF')
        for cell in ws[ws.max_row]:
            cell.fill = PatternFill('solid', fgColor=fill)
            cell.alignment = Alignment(vertical='top')
    for col in ws.columns:
        letter = col[0].column_letter
        ws.column_dimensions[letter].width = min(60, max(10, max([len(str(c.value or '')) for c in col] + [0]) + 2))
    ws.freeze_panes = 'A2'
    fd, tmp_name = tempfile.mkstemp(prefix=path.stem + '.', suffix='.xlsx', dir=path.parent)
    os.close(fd)
    try:
        wb.save(tmp_name)
        try:
            os.replace(tmp_name, path)
        except PermissionError as exc:
            raise PermissionError(f'Không thể ghi {path}; hãy đóng file Excel đang mở rồi thử lại.') from exc
    finally:
        if os.path.exists(tmp_name): os.unlink(tmp_name)
    return path
