from pathlib import Path
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel,
                             QListWidget, QListWidgetItem, QPushButton, QVBoxLayout,
                             QTreeWidget, QTreeWidgetItem, QHeaderView)


def is_acquisition(path):
    suffix = path.suffix.lower()
    return ((suffix == '.raw' and path.is_dir()) or
            (suffix == '.mzml' and path.is_file()))


class AcquisitionPicker(QDialog):
    def __init__(self, folder, loaded, parent):
        super().__init__(parent)
        self.setWindowTitle('Choose IMS acquisitions')
        self.resize(640, 440)
        self.loaded = loaded
        self.chosen = {}
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel('Check each .raw or .mzML to import. Double-click ordinary folders to browse.'))
        controls = QHBoxLayout()
        layout.addLayout(controls)
        for label, callback in [('Browse folder…', self.browse), ('Up', lambda: self.show_folder(self.folder.parent))]:
            button = QPushButton(label)
            button.clicked.connect(callback)
            controls.addWidget(button)
        self.location = QLabel()
        self.location.setWordWrap(True)
        layout.addWidget(self.location)
        self.listing = QListWidget()
        layout.addWidget(self.listing)
        self.listing.itemChanged.connect(self.toggle)
        self.listing.itemDoubleClicked.connect(self.navigate)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Open | QDialogButtonBox.StandardButton.Cancel)
        self.open = self.buttons.button(QDialogButtonBox.StandardButton.Open)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.show_folder(Path(folder).resolve())

    def browse(self):
        path = QFileDialog.getExistingDirectory(self, 'Choose a folder or a Waters .raw acquisition', str(self.folder))
        if path:
            self.show_folder(Path(path).resolve())

    def show_folder(self, folder):
        if is_acquisition(folder):
            if folder not in self.loaded:
                self.chosen[folder] = None
            folder = folder.parent
        if not folder.is_dir():
            folder = folder.parent
        self.folder = folder
        self.location.setText(str(folder))
        self.listing.clear()
        try:
            entries = sorted(folder.iterdir(), key=lambda p: p.name.casefold())
        except OSError as error:
            self.location.setText(str(error))
            entries = []
        for p in entries:
            if p.name.startswith('.'):
                continue
            run = is_acquisition(p)
            if not run and not p.is_dir():
                continue
            item = QListWidgetItem(p.name if run else p.name + '/')
            item.setData(Qt.ItemDataRole.UserRole, p)
            if run:
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked if p in self.chosen or p in self.loaded else Qt.CheckState.Unchecked)
                if p in self.loaded:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
            self.listing.addItem(item)
        self.update_count()

    def navigate(self, item):
        p = item.data(Qt.ItemDataRole.UserRole)
        if p.is_dir() and not is_acquisition(p):
            self.show_folder(p)

    def toggle(self, item):
        p = item.data(Qt.ItemDataRole.UserRole)
        if item.checkState() == Qt.CheckState.Checked:
            self.chosen[p] = None
        else:
            self.chosen.pop(p, None)
        self.update_count()

    def update_count(self):
        self.open.setText(f'Import ({len(self.chosen)})')
        self.open.setEnabled(bool(self.chosen))


class BatchFilesDialog(QDialog):
    '''Manage the acquisitions in the current comparison without blocking the plots.'''

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle('Batch IMS')
        self.resize(760, 410)
        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        self.add_button = QPushButton('Add IMS files…')
        self.remove_button = QPushButton('Remove selected')
        self.remove_button.setToolTip('Remove selected files from this session. Files on disk are kept.')
        self.count_label = QLabel()
        controls.addWidget(self.add_button)
        controls.addWidget(self.remove_button)
        controls.addStretch()
        controls.addWidget(self.count_label)
        layout.addLayout(controls)

        self.listing = QTreeWidget()
        self.listing.setHeaderLabels(['File', 'Data', 'Folder'])
        self.listing.setRootIsDecorated(False)
        self.listing.setAlternatingRowColors(True)
        self.listing.setUniformRowHeights(True)
        self.listing.setSelectionMode(QTreeWidget.SelectionMode.ExtendedSelection)
        self.listing.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.listing.setColumnWidth(0, 380)
        self.listing.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.listing.itemSelectionChanged.connect(
            lambda: self.remove_button.setEnabled(bool(self.listing.selectedItems())))
        layout.addWidget(self.listing)
        layout.addWidget(QLabel('CSV exports include all displayed curves. Row selection only affects removal.'))
        exports = QHBoxLayout()
        self.dt_button = QPushButton('Export DT CSV')
        self.ms_button = QPushButton('Export MS CSV')
        exports.addWidget(self.dt_button)
        exports.addWidget(self.ms_button)
        exports.addStretch()
        close = QPushButton('Close')
        close.clicked.connect(self.close)
        exports.addWidget(close)
        layout.addLayout(exports)
        self.set_files({})
        self.dt_button.setEnabled(False)
        self.ms_button.setEnabled(False)

    def set_files(self, runs):
        self.listing.clear()
        self.remove_button.setEnabled(False)
        self.count_label.setText(f'{len(runs)} file' + ('' if len(runs) == 1 else 's'))
        for path, data in runs.items():
            item = QTreeWidgetItem(self.listing, [path.name, 'IMS + MS' if data.has_ims else 'MS only',
                                                  str(path.parent)])
            item.setData(0, Qt.ItemDataRole.UserRole, path)
            item.setToolTip(0, str(path))
            item.setToolTip(2, str(path.parent))

    def selected_paths(self):
        return [item.data(0, Qt.ItemDataRole.UserRole) for item in self.listing.selectedItems()]
