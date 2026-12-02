"""Inspect Strip ID fields while parsing process result files."""

from collections import defaultdict
from pathlib import Path, PureWindowsPath


STRIP_ID_WARNING = '공정 TXT의 Strip ID 확인 필요'


def txt_rows(lines, audit=None):
    for number, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line:
            continue
        parts = [field.strip() for field in line.split(',')]
        if audit is not None:
            audit.inspect(number, parts)
        yield number, line, parts


class StripIdAudit:
    def __init__(self):
        self.lot = ''
        self.widths = defaultdict(dict)
        self.blank_count = defaultdict(int)
        self.blank_lines = defaultdict(list)

    def inspect(self, number, parts):
        marker = parts[-1].upper()
        if marker in {'EOS', 'EOL'}:
            if marker == 'EOS' and len(parts) > 1:
                self.record(parts[0].upper() or self.lot, parts[1] if len(parts) > 2 else '', number)
            self.lot = ''
        elif len(parts) in (2, 3) and parts[0].isdigit():
            self.lot = parts[1].upper()
            self.record(self.lot, parts[2] if len(parts) == 3 else '', number)
        elif len(parts) >= 5:
            lot = parts[0].upper() or self.lot
            # A missing comma can shift the coordinates and side into columns B–D.
            missing_field = (len(parts) == 5 and (not self.lot or lot == self.lot)
                             and parts[1].isdigit() and parts[2].isdigit() and parts[3].upper() in {'T', 'B', 'F'})
            if not parts[1] or missing_field:
                self.record(lot, '', number)
            elif parts[2].lstrip('+-').isdigit() and parts[3].lstrip('+-').isdigit():
                self.record(lot, parts[1], number)

    def record(self, lot, strip, number):
        if strip:
            self.widths[lot].setdefault(len(strip), (number, strip))
        else:
            self.blank_count[lot] += 1
            if len(self.blank_lines[lot]) < 5:
                self.blank_lines[lot].append(number)

    def findings(self):
        for lot in sorted(self.widths.keys() | self.blank_count.keys()):
            widths = self.widths.get(lot, {})
            blanks = self.blank_count.get(lot, 0)
            if blanks or len(widths) > 1:
                yield {
                    'lot': lot, 'blank_count': blanks, 'blank_lines': self.blank_lines.get(lot, []),
                    'lengths': [{'length': width, 'line': line, 'strip_id': strip}
                                for width, (line, strip) in sorted(widths.items())] if len(widths) > 1 else [],
                }


def source_findings(findings, path, lot='', has_lot=False):
    if not findings:
        return
    expected = lot.strip().upper().rstrip('-')
    windows_path = PureWindowsPath(path)
    name = windows_path.stem.upper()
    original_path = str(path) if windows_path.is_absolute() else str(Path(path).absolute())
    for finding in findings:
        source_lot = finding['lot'].rstrip('-')
        if (not expected or source_lot == expected or
                not source_lot and (has_lot or expected in name)):
            yield {**finding, 'path': original_path}


def format_strip_id_findings(findings):
    from core.i18n import _

    lines = []
    for finding in findings:
        context = ' · '.join(filter(None, (finding.get('process'), finding['lot'])))
        if context:
            lines.append(context)
        lines.append(finding['path'])
        if finding['blank_count']:
            rows = ', '.join(f'L{line}' for line in finding['blank_lines'])
            lines.append(f"  {_('Strip ID 공백')} {finding['blank_count']:,} · {rows}")
        if finding['lengths']:
            groups = ', '.join(f"{item['length']} · {item['strip_id']} (L{item['line']})"
                               for item in finding['lengths'])
            lines.append(f"  {_('Strip ID 자릿수 불일치')} · {groups}")
    return '\n'.join(lines)
