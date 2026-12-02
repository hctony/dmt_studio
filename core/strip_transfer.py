"""Compare the Strip IDs saved for a yield report against its transfer workbook."""

from collections import defaultdict
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path, PureWindowsPath

from core.cancellation import check_cancelled
from core.i18n import _
from core.report_evidence import local_allowed


REPORT_STRIP_SCHEMA = 'dmt-studio-report-strips-v1'


def report_filename(lot, skipdata_folder):
    folder = PureWindowsPath(str(skipdata_folder).strip().strip('"')).name
    model, separator, number = folder.rpartition('&')
    if separator and model.strip() and number.strip():
        return f'{model.strip()}#{number.strip()}.xlsx'
    return f'{lot}_1차성적서.xlsx'


def strip_list(model, lot, values, total=None):
    if not isinstance(values, (list, tuple, set)) or any(not isinstance(value, str) or not value.strip() for value in values):
        raise ValueError(_('성적서에 사용된 Strip ID 목록을 확인할 수 없습니다.'))
    ids = sorted({value.strip().upper() for value in values})
    if total is not None and len(ids) != int(total):
        raise ValueError(_('성적서 Strip 수와 Strip ID 목록 개수가 다릅니다.'))
    return {'schema': REPORT_STRIP_SCHEMA, 'model': model.strip(), 'lot_id': lot.strip(),
            'strip_count': len(ids), 'strip_ids': ids}


def read_strip_list(path, model, lot):
    local_allowed(path)
    payload = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if not isinstance(payload, dict):
        raise ValueError(_('수율 결과 JSON 또는 성적서 Strip ID JSON을 선택하세요.'))
    schema = payload.get('schema')
    if schema == REPORT_STRIP_SCHEMA:
        data = payload
        values, total = data.get('strip_ids'), data.get('strip_count')
    elif schema == 'dmt-studio-yield-summary-v1':
        data = payload.get('summary', payload)
        if not isinstance(data, dict):
            raise ValueError(_('성적서에 사용된 Strip ID 목록을 확인할 수 없습니다.'))
        trace = data.get('report_trace', {})
        if not isinstance(trace, dict):
            raise ValueError(_('성적서에 사용된 Strip ID 목록을 확인할 수 없습니다.'))
        values, total = trace.get('selected_strip_ids'), data.get('total_strips')
    else:
        raise ValueError(_('수율 결과 JSON 또는 성적서 Strip ID JSON을 선택하세요.'))
    actual_model = str(data.get('model') or data.get('model_name') or payload.get('model_name') or '').strip()
    actual_lot = str(data.get('lot_id') or '').strip()
    lot_matches = actual_lot.upper().rstrip('-') == lot.upper().rstrip('-')
    model_matches = not actual_model or not model or actual_model.upper() == model.upper()
    if not lot_matches or not model_matches:
        raise ValueError(_('선택한 이력의 모델과 LOT가 JSON과 일치해야 합니다.'))
    result = strip_list(model, lot, values, total)
    if schema == REPORT_STRIP_SCHEMA and isinstance(data.get('report_file'), str):
        result['report_file'] = PureWindowsPath(data['report_file']).name
    return result


def _key(value):
    return ''.join(value.upper().split()) if isinstance(value, str) else ''


def _strip_keys(lot, ids):
    prefix = _key(lot).rstrip('-')
    exact = {_key(strip): strip for strip in ids}
    aliases = defaultdict(set)
    for full, strip in exact.items():
        aliases[prefix + full].add(strip)
        aliases[prefix + '-' + full].add(strip)
        if full.startswith(prefix + '-'):
            suffix = full[len(prefix) + 1:]
            aliases[prefix + suffix].add(strip)
    return {**{value: next(iter(strips)) for value, strips in aliases.items() if len(strips) == 1}, **exact}


def _blank(value):
    return value is None or (isinstance(value, str) and not value.strip())


def _display(value):
    if _blank(value):
        return ''
    return value.isoformat(sep=' ') if isinstance(value, datetime) else str(value)


def compare_xlsx(path, snapshot, sheet_name='', should_stop=None):
    from openpyxl import load_workbook

    local_allowed(path)
    aliases = _strip_keys(snapshot['lot_id'], snapshot['strip_ids'])
    matches = defaultdict(list)
    with closing(load_workbook(path, read_only=True, data_only=True, keep_links=False)) as book:
        sheets = [sheet.title for sheet in book.worksheets]
        if not sheets:
            raise ValueError(_('엑셀 파일에 비교할 워크시트가 없습니다.'))
        active = getattr(book.active, 'title', '')
        selected = sheet_name or (active if active in sheets else sheets[0])
        if selected not in sheets:
            raise ValueError(_('선택한 워크시트를 찾을 수 없습니다.'))
        sheet = book[selected]
        sheet.reset_dimensions()
        for number, values in enumerate(sheet.iter_rows(min_col=1, max_col=5, values_only=True), 1):
            check_cancelled(should_stop)
            strip = aliases.get(_key(values[0]))
            if strip:
                matches[strip].append((number, values[3], values[4]))

    rows = []
    matched = missing = blank_time = 0
    for strip in snapshot['strip_ids']:
        check_cancelled(should_stop)
        evidence = matches.get(strip, [])
        if not evidence:
            rows.append((strip, 'missing_a', '', '', ''))
            missing += 1
            continue
        if any(not _blank(d) and not _blank(e) for _, d, e in evidence):
            matched += 1
            continue
        blank_time += 1
        for number, d, e in evidence:
            status = 'blank_de' if _blank(d) and _blank(e) else 'blank_d' if _blank(d) else 'blank_e'
            rows.append((strip, status, str(number), _display(d), _display(e)))
    return {'sheets': sheets, 'sheet': selected, 'rows': rows, 'matched': matched,
            'missing_a': missing, 'blank_time': blank_time}
