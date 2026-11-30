from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QCheckBox,QDialog,QWidget,QVBoxLayout,QFormLayout,QComboBox,QLineEdit,QLabel,QPushButton,QHBoxLayout,QMessageBox
from core.i18n import _


class ImageRangeDialog(QDialog):
    submitted=Signal(str,int,int)

    def __init__(self,counts,download=False,current='',parent=None):
        super().__init__(parent);self.counts=counts;self.download=download
        self.setProperty('dmt_presentation','image-range-dialog')
        self.setWindowTitle(_('이미지 다운로드 범위') if download else _('이미지 추가 보기 범위'))
        layout=QVBoxLayout(self);fields=QWidget();form=QFormLayout(fields);self.code=QComboBox();self.code.addItems(sorted(counts))
        self.start=QLineEdit();self.end=QLineEdit();self.total=QLabel()
        form.addRow(_('불량코드'),self.code);form.addRow(_('전체 이미지 세트'),self.total)
        form.addRow(_('시작 번호 (1 기준)'),self.start);form.addRow(_('끝 번호 (포함)'),self.end);layout.addWidget(fields)
        note=QLabel(_('이미지 1세트는 같은 검사 항목의 조명 이미지입니다. 실제 파일은 조회·다운로드할 때 읽습니다.'))
        note.setWordWrap(True);layout.addWidget(note)
        if not download:layout.addWidget(QLabel(_('기본 10건에 선택한 범위를 추가합니다. 한 번에 최대 200건까지 볼 수 있습니다.')))
        row=QHBoxLayout();apply=QPushButton(_('다운로드') if download else _('추가로 보기'));cancel=QPushButton(_('취소'))
        apply.clicked.connect(self.choose);cancel.clicked.connect(self.reject);row.addWidget(apply);row.addWidget(cancel);layout.addLayout(row)
        self.code.currentTextChanged.connect(self.change_code)
        if current in counts:self.code.setCurrentText(current)
        self.change_code(self.code.currentText())

    def change_code(self,code):
        total=self.counts.get(code,0);self.total.setText(str(total))
        start=1 if self.download or total<=10 else 11
        self.start.setText(str(start));self.end.setText(str(total if self.download else min(total,start+9)))

    def choose(self):
        code=self.code.currentText();total=self.counts.get(code,0)
        try:
            start,end=int(self.start.text()),int(self.end.text())
        except ValueError:
            QMessageBox.warning(self,_('범위 확인'),_('범위는 1부터 전체 건수 안에서 선택하세요.'));return
        try:
            if not 1<=start<=end<=total:raise ValueError(_('범위는 1부터 전체 건수 안에서 선택하세요.'))
            if not self.download and end-start+1>200:raise ValueError(_('한 번에 추가로 볼 범위는 최대 200건입니다.'))
        except ValueError as error:
            QMessageBox.warning(self,_('범위 확인'),str(error));return
        self.accept();self.submitted.emit(code,start,end)


class FollowupImageRequestDialog(QDialog):
    submitted = Signal(dict)

    def __init__(self, title, codes, parent=None):
        super().__init__(parent)
        self.setProperty('dmt_presentation', 'image-range-dialog')
        self.setWindowTitle(title)
        self.quantities = {}
        layout = QVBoxLayout(self)
        fields = QWidget()
        form = QFormLayout(fields)
        for code in codes:
            quantity = QLineEdit('10')
            self.quantities[code] = quantity
            form.addRow(code, quantity)
        layout.addWidget(fields)
        note = QLabel(_('코드별 세트 수를 입력하세요. 0을 입력한 코드는 건너뜁니다.'))
        note.setWordWrap(True)
        layout.addWidget(note)
        code_note = QLabel(_('원본 XML의 ivs_1이 선택한 코드와 일치하는 이미지를 저장합니다.'))
        code_note.setWordWrap(True)
        layout.addWidget(code_note)
        format_note = QLabel(_('조명 3장을 각각 원본 형식으로 저장합니다.'))
        format_note.setWordWrap(True)
        layout.addWidget(format_note)
        row = QHBoxLayout()
        download = QPushButton(_('다운로드'))
        cancel = QPushButton(_('취소'))
        download.clicked.connect(self.choose)
        cancel.clicked.connect(self.reject)
        row.addWidget(download)
        row.addWidget(cancel)
        layout.addLayout(row)

    def choose(self):
        try:
            sizes = {code: int(field.text().strip()) for code, field in self.quantities.items()}
            if not any(sizes.values()) or any(size < 0 for size in sizes.values()):
                raise ValueError
        except ValueError:
            QMessageBox.warning(self, _('범위 확인'), _('받을 불량 코드에 1 이상의 세트 수를 입력하세요.'))
            return
        self.accept()
        self.submitted.emit({code: size for code, size in sizes.items() if size})


class CodeImageRequestDialog(QDialog):
    submitted = Signal(str, int, str)

    def __init__(self, title, model, lot, codes, parent=None):
        super().__init__(parent)
        self.setProperty('dmt_presentation', 'image-range-dialog')
        self.setWindowTitle(title)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f'{model} · {lot}'))
        self.originals = QCheckBox(_('FC·BC 원본 폴더에서 직접 찾기'))
        layout.addWidget(self.originals)
        fields = QWidget()
        form = QFormLayout(fields)
        self.code = QComboBox()
        self.code.setEditable(True)
        self.code.setInsertPolicy(QComboBox.NoInsert)
        self.code.setProperty('dmt_literal_text', True)
        self.code.addItems(codes)
        self.code.setCurrentIndex(-1)
        self.code.lineEdit().setPlaceholderText(_('불량 코드 선택 또는 직접 입력'))
        self.originals.toggled.connect(lambda checked: self.code.setEnabled(not checked))
        self.face = QComboBox()
        self.face.addItem(_('양면'), '')
        self.face.addItem('BC', 'BC')
        self.face.addItem('FC', 'FC')
        self.quantity = QLineEdit('10')
        form.addRow(_('불량코드'), self.code)
        form.addRow(_('면'), self.face)
        form.addRow(_('요청 세트'), self.quantity)
        layout.addWidget(fields)

        for message in ('코드를 선택하거나 원본 폴더에서 직접 찾으세요.',
                        '조명 3장을 각각 원본 형식으로 저장합니다.'):
            note = QLabel(_(message))
            note.setWordWrap(True)
            layout.addWidget(note)
        row = QHBoxLayout()
        download = QPushButton(_('다운로드'))
        cancel = QPushButton(_('취소'))
        download.clicked.connect(self.choose)
        cancel.clicked.connect(self.reject)
        row.addWidget(download)
        row.addWidget(cancel)
        layout.addLayout(row)

    def choose(self):
        from core.xml_followup import source_image_code

        code = '' if self.originals.isChecked() else source_image_code(self.code.currentText())
        if not self.originals.isChecked() and not code:
            QMessageBox.warning(self, _('범위 확인'), _('유효한 불량 코드를 선택하거나 입력하세요.'))
            return
        try:
            quantity = int(self.quantity.text().strip())
            if quantity < 1:
                raise ValueError
        except ValueError:
            QMessageBox.warning(self, _('범위 확인'), _('받을 불량 코드에 1 이상의 세트 수를 입력하세요.'))
            return
        self.accept()
        self.submitted.emit(code, quantity, self.face.currentData())


class SavedImageSetsDialog(QDialog):
    def __init__(self, directory, rows, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_('저장한 이미지 보기'))
        self.directory = directory
        groups = {}
        for row in rows:
            groups.setdefault(row['image_set'], []).append(row)
        self.sets = list(groups.values())
        self.index = 0

        layout = QVBoxLayout(self)
        content = QWidget()
        content.setProperty('dmt_presentation', 'saved-image-gallery')
        layout.addWidget(content)
        content_layout = QVBoxLayout(content)
        self.caption = QLabel()
        self.caption.setWordWrap(True)
        content_layout.addWidget(self.caption)
        lights = QHBoxLayout()
        self.photos = []
        for number in range(3):
            panel = QWidget()
            panel_layout = QVBoxLayout(panel)
            panel_layout.addWidget(QLabel(f'LIGHT_{number}'))
            photo = QLabel()
            photo.setAlignment(Qt.AlignCenter)
            photo.setProperty('dmt_image_slot', f'saved-light-{number}')
            self.photos.append(photo)
            panel_layout.addWidget(photo)
            lights.addWidget(panel)
        content_layout.addLayout(lights)
        actions = QHBoxLayout()
        self.previous = QPushButton(_('이전'))
        self.previous.setProperty('dmt_presentation', 'saved-image-previous')
        self.previous.clicked.connect(lambda: self.show_set(self.index - 1))
        self.next = QPushButton(_('다음'))
        self.next.setProperty('dmt_presentation', 'saved-image-next')
        self.next.clicked.connect(lambda: self.show_set(self.index + 1))
        close = QPushButton(_('닫기'))
        close.clicked.connect(self.reject)
        for button in (self.previous, self.next, close):
            actions.addWidget(button)
        content_layout.addLayout(actions)
        self.resize(1100, 600)
        self.show_set(0)

    def show_set(self, index):
        if not 0 <= index < len(self.sets):
            return
        self.index = index
        rows = self.sets[index]
        first = rows[0]
        identity = first['strip_id'] if first['strip_id'] != 'UNKNOWN' else first['strip_folder']
        self.caption.setText(f"{index + 1} / {len(self.sets)} · {identity} · U{first['unit_idx']} · "
                             f"{first['face']} · p{first['img_merge_idx']} · {first['machine']}/T{first['trial']}"
                             + (f" · {first['ivs_1']}" if first['ivs_1'] else ''))
        for row in rows:
            label = self.photos[row['light']]
            pixmap = QPixmap(str(self.directory / row['output_file']))
            label.setProperty('dmt_full_pixmap', pixmap)
            if pixmap.isNull():
                label.setText(_('이미지 없음'))
            else:
                label.setPixmap(pixmap.scaled(450, 450, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        self.previous.setEnabled(index > 0)
        self.next.setEnabled(index + 1 < len(self.sets))
