"""Collect BGA Unit results from the configured IVS and VRS TXT shares."""
from collections import defaultdict
from pathlib import PureWindowsPath

from core.cancellation import check_cancelled
from core.gather import parse_gather_code
from core.inspection_stats import FILE_PATTERN
from core.rework_scope import txt_timestamp


CONFIG_KEY = 'BGA_TXT'


def unit_barcode(lot, value):
    """Join bare XML barcodes and LOT-prefixed TXT Unit identifiers."""
    value = str(value or '').strip().upper()
    lot = lot.strip().upper().rstrip('-')
    if value.startswith(lot) and value[len(lot):].startswith(('_', '-', ' ')):
        value = value[len(lot):].lstrip('_- ')
    return value if value and value not in {lot, 'UNKNOWN'} else ''


def summarize(lot, processes, should_stop):
    latest = {}
    clocks = {}
    for mode, results in processes.items():
        for source, block in results:
            check_cancelled(should_stop)
            if block.lot.strip().upper() != lot.upper():
                continue
            barcode = unit_barcode(lot, block.strip_id)
            if not barcode:
                continue
            clock_key = (source, block.source_mtime)
            if clock_key not in clocks:
                clocks[clock_key] = txt_timestamp(source, lot, block.source_mtime)[0]
            order = (clocks[clock_key], str(source).casefold(), block.source_order)
            key = (mode, barcode)
            if key not in latest or order > latest[key][0]:
                latest[key] = (order, block)

    units_by_code = defaultdict(set)
    barcodes = {barcode for _, barcode in latest}
    for barcode in barcodes:
        check_cancelled(should_stop)
        ivs_order, ivs = latest.get(('IVS', barcode), (None, None))
        vrs_order, vrs = latest.get(('VRS', barcode), (None, None))
        ivs_codes = {parse_gather_code(line).upper() for line in ivs.defect_lines} if ivs else set()
        vrs_codes = {parse_gather_code(line).upper() for line in vrs.defect_lines} if vrs else set()
        if ivs and vrs and vrs_order[0] >= ivs_order[0]:
            ivs_codes.discard('9998')
        for code in (ivs_codes | vrs_codes) - {'0'}:
            units_by_code[code].add(barcode)
    return {
        'matched': len(barcodes),
        'total_defective': len(set().union(*units_by_code.values())),
        'units_by_code': dict(units_by_code),
    }


def collect_unit_defects(paths, model, lot, should_stop, progress):
    from core.collection import collect
    from core.rework_scope import load

    def named_result(path):
        match = FILE_PATTERN.match(PureWindowsPath(str(path)).stem)
        return bool(match and match['model'].upper() == model.upper() and match['lot'].upper() == lot.upper())

    scope = load(model, lot)
    processes = {}
    reports = []
    for mode in ('IVS', 'VRS'):
        roots = list(dict.fromkeys(paths.get(mode, [])))
        if not roots:
            continue
        progress(mode)
        parsed, report = collect(roots, 30, lot, mode, should_stop,
                                 lambda message: progress(f'{mode} · {message}'),
                                 scope=scope, source_filter=named_result)
        reports.append(report)
        processes[mode] = [item for results in parsed.values() for item in results]
    check_cancelled(should_stop)
    return {**summarize(lot, processes, should_stop), 'reports': reports, 'scope': scope}
