# -*- coding: utf-8 -*-
# Author: jjyaking
"""IMS-MS extraction and CCS calibration application."""
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
from matplotlib.patches import Rectangle
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QTimer, QSignalBlocker, QSize
from PyQt6.QtWidgets import (QApplication, QMainWindow, QFileDialog, QDialog,
                             QMenu, QPushButton, QTableWidgetItem, QMessageBox)

if __package__:
    from .convert_gui import Ui_Form, Ui_InstrumentDialog
    from .Ui_child_fig import Ui_child1
    from .calibration_ccs_function import (
        IMSData, IMSCalibration, compare_n2, CALIBRATION_COLUMNS, default_instrument,
        read_calibration, validate_calibration, td_to_tc, ccs_n2_he, normal_minmax)
else:
    from convert_gui import Ui_Form, Ui_InstrumentDialog
    from Ui_child_fig import Ui_child1
    from calibration_ccs_function import (
        IMSData, IMSCalibration, compare_n2, CALIBRATION_COLUMNS, default_instrument,
        read_calibration, validate_calibration, td_to_tc, ccs_n2_he, normal_minmax)


if __package__:
    from .compare_files import AcquisitionPicker, BatchFilesDialog, is_acquisition
else:
    from compare_files import AcquisitionPicker, BatchFilesDialog, is_acquisition


class IMSLoader(QThread):
    progress = pyqtSignal(str)
    loaded = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, filename, mass_range, parent=None):
        super().__init__(parent)
        self.filename = filename
        self.mass_range = mass_range

    def run(self):
        try:
            data = IMSData(self.filename)
            source = 'RAW' if Path(self.filename).suffix.lower() == '.raw' else 'mzML'
            data.read(progress_callback=lambda count: self.progress.emit(
                f'Reading {source}… {count:,} spectra scanned'))
            self.progress.emit('Checking the file’s m/z range…')
            mass_range = data.file_mass_range(step=self.mass_range[2])
            self.progress.emit('Extracting drift-time and mass spectra…' if data.has_ims
                               else 'No IMS data found; extracting mass spectrum…')
            data.process(mass_range)
            self.loaded.emit(data)
        except Exception as error:
            self.failed.emit(str(error))


class MyMainForm(QMainWindow, Ui_Form):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setupUi(self)
        self.setWindowTitle('IMS / CCS Converter · DSJ')
        self.filepath = str(Path.cwd())
        self.fname = ''
        self.instrument = default_instrument()
        self.ims_data = None
        self.calibration = None
        self.ccs_np = np.empty((0, 2))
        self.mass_np = np.empty((0, 2))
        self.dt_np = np.empty((0, 2))
        self.ccs_dialog = None
        self.loader = None
        self._updating_plots = False
        self._dt_range = None
        self._dt_preview = None
        self._dt_background = None
        self._dt_lines = {}
        self._dt_offsets = {}
        self._offset_drag = None
        self._before_dt = None
        self._mass_view_dragging = False
        self._mass_view_timer = QTimer(self)
        self._mass_view_timer.setSingleShot(True)
        self._mass_view_timer.setInterval(250)
        self._mass_view_timer.timeout.connect(self.apply_mass_view_range)
        self.widget_2figs.set_auto_scale_y(True)
        self.runs = {}
        self.file_bounds = {}
        self.pending_files = []
        self.full_bounds = None
        self.export_data = {}
        self.selection_start = None
        self.setAcceptDrops(True)
        self.auto_popout_checkbox.setChecked(False)
        self.files_dialog = BatchFilesDialog(self)
        self.setup_connections()
        self.clear_ccs_plot('Load calibration and IMS data to plot CCS.')
        self.statusBar().showMessage('Set instrument parameters to match the acquisition.')

    def setup_connections(self):
        self.files_button.clicked.connect(self.show_files)
        self.files_dialog.add_button.clicked.connect(self.compare_files)
        self.files_dialog.remove_button.clicked.connect(
            lambda: self.remove_files(self.files_dialog.selected_paths()))
        self.files_dialog.dt_button.clicked.connect(lambda: self.export_spectrum('ims'))
        self.files_dialog.ms_button.clicked.connect(lambda: self.export_spectrum('ms'))
        self.widget_2figs.nav.restore_spectrum = self.restore_full_spectrum
        self.source_combo.currentIndexChanged.connect(self.change_source)
        self.load_raw_action.triggered.connect(self.load_raw)
        self.load_mzml_action.triggered.connect(self.load_tofms)
        self.load_calib_buttom.clicked.connect(self.load_calibration)
        self.save_calibration_button.clicked.connect(self.save_mass_list)
        self.toggle_use_button.clicked.connect(self.toggle_calibration_use)
        self.mass_list_tableWidget.customContextMenuRequested.connect(self.calibration_row_menu)
        self.ass_fit_buttom.clicked.connect(self.fit_new_mass)
        self.validate_button.clicked.connect(self.compare_models)
        self.update_buttom.clicked.connect(self.update_tof_plot)
        self.save_button.clicked.connect(self.save_source)
        self.save_type_combo.currentIndexChanged.connect(self.update_save_controls)
        self.popout_button.clicked.connect(self.fig_pop_plot)
        self.auto_popout_checkbox.toggled.connect(self.auto_popout_changed)
        self.instrument_button.clicked.connect(self.edit_instrument)
        self.method_combo.currentIndexChanged.connect(self.calibration_method_changed)
        self.ccs_gas_combo.currentIndexChanged.connect(self.calibration_method_changed)
        self.mass_list_tableWidget.itemChanged.connect(self.invalidate_calibration)
        for widget in (self.mass_min_input, self.mass_max_input):
            widget.valueChanged.connect(self.mass_range_changed)
        self.mass_step_input.valueChanged.connect(self.update_tof_plot)
        for widget in (self.target_mz_input, self.charge_input):
            widget.valueChanged.connect(self.update_ccs)
        self.charge_input.lineEdit().textEdited.connect(self.charge_text_edited)
        canvas = self.widget_2figs.canvas1
        canvas.ax_ms.callbacks.connect('xlim_changed', self.mass_view_changed)
        canvas.mpl_connect('button_press_event', self.spectrum_press)
        canvas.mpl_connect('button_release_event', self.spectrum_release)
        canvas.mpl_connect('motion_notify_event', self.dt_view_motion)
        canvas.mpl_connect('draw_event', self.refresh_dt_background)
        nav = self.widget_2figs.nav
        nav.setIconSize(QSize(20, 20))
        # Give up coordinate readout space before overflowing the spectrum buttons.
        if hasattr(nav, 'locLabel'):
            nav.locLabel.setMinimumWidth(1)
        nav.addSeparator()
        self.normalize = QPushButton('Normalize')
        self.normalize.setCheckable(True)
        self.normalize.setChecked(True)
        self.normalize.setToolTip(
            'Scale each DT and mass trace independently from its minimum (0) to its maximum (1). '
            'Click again for raw intensity.')
        self.normalize.toggled.connect(self.update_tof_plot)
        self.offset_button = QPushButton('Offset')
        self.offset_button.setCheckable(True)
        self.offset_button.setEnabled(False)
        self.offset_button.setToolTip(
            'Space DT curves vertically. Shift + left-drag a trace to move it. '
            'Turn off to clear all display offsets. Exported intensities stay unchanged.')
        self.offset_button.toggled.connect(self.toggle_dt_offsets)
        self.reset_dt_button = QPushButton('Reset DT')
        self.reset_dt_button.setToolTip('Clear the DT selection and restore the previous m/z range and ion m/z.')
        self.reset_dt_button.setEnabled(False)
        self.reset_dt_button.clicked.connect(self.reset_dt_selection)
        for button in (self.normalize, self.offset_button, self.reset_dt_button):
            button.setMinimumHeight(28)
            nav.addWidget(button)
        self.sync_load_font()

    def restore_full_spectrum(self):
        if self.full_bounds is None or self.loader is not None:
            return
        self._mass_view_timer.stop()
        self.clear_dt_selection()
        self.selection_start = None
        self._mass_view_dragging = False
        low, high = self.full_bounds
        with QSignalBlocker(self.mass_min_input), QSignalBlocker(self.mass_max_input), QSignalBlocker(self.target_mz_input):
            self.mass_min_input.setValue(low)
            self.mass_max_input.setValue(high)
            if not low <= self.target_mz_input.value() <= high:
                self.target_mz_input.setValue((low + high) / 2)
        self.update_tof_plot()

    def clear_dt_selection(self):
        self._dt_range = self._before_dt = None
        self.reset_dt_button.setEnabled(False)

    def toggle_dt_offsets(self, enabled):
        # Store display shifts as fractions of the tallest DT trace so they
        # remain proportional when normalization or the mass window changes.
        self._dt_offsets.clear()
        if enabled:
            self._dt_offsets.update((path, 0.3 * i) for i, path in enumerate(self._dt_lines))
        self.apply_dt_offsets()
        canvas = self.widget_2figs.canvas1
        canvas.rescale_y()
        canvas.draw_idle()

    def apply_dt_offsets(self):
        canvas = self.widget_2figs.canvas1
        self.offset_button.setEnabled(len(self._dt_lines) > 1)
        if len(self._dt_lines) < 2:
            self._dt_offsets.clear()
            with QSignalBlocker(self.offset_button):
                self.offset_button.setChecked(False)
        self._dt_scale = max((self.export_data[p]['ims'][2].max(initial=0.)
                              for p in self._dt_lines), default=0.) or 1.
        for path, line in self._dt_lines.items():
            values = self.export_data[path]['ims'][2]
            line.set_ydata(values + self._dt_offsets.get(path, 0.) * self._dt_scale)
        label = 'Relative intensity' if self.normalize.isChecked() else 'Intensity (a.u.)'
        shifted = self.offset_button.isChecked()
        canvas.ax.set_ylabel(label + (' + offset' if shifted else ''))
        # Keep peak tops accessible while dragging, even with long acquisition names.
        legend = canvas.ax.get_legend()
        if legend is not None:
            for text, line in zip(legend.get_texts(), self._dt_lines.values()):
                name = line.get_label()
                if shifted and len(name) > 20:
                    name = name[:5] + '…' + name[-14:]
                text.set_text(name)

    def nearest_dt_trace(self, event):
        """Hit-test the actual line segments in screen space, including steep peaks."""
        mouse = np.array([event.x, event.y])
        best = (7 * event.canvas.figure.dpi / 72) ** 2
        picked = None
        for path, line in self._dt_lines.items():
            if not line.get_visible():
                continue
            points = line.get_transform().transform(line.get_xydata())
            if not points.size:
                continue
            delta = mouse - points
            if len(points) > 1:
                segments = np.diff(points, axis=0)
                lengths = (segments * segments).sum(axis=1)
                dots = (delta[:-1] * segments).sum(axis=1)
                t = np.divide(dots, lengths, out=np.zeros_like(dots), where=lengths > 0)
                delta = delta[:-1] - t.clip(0, 1)[:, None] * segments
            distance = (delta * delta).sum(axis=1).min()
            if distance < best or (distance == best and path == self.source_combo.currentData()):
                picked, best = path, distance
        return picked

    def start_offset_drag(self, event):
        if len(self._dt_lines) < 2:
            return
        path = self.nearest_dt_trace(event)
        if path is None:
            self.statusBar().showMessage('Shift + drag directly on a DT curve to move it.', 3000)
            return
        # Direct dragging starts from the current position without staggering the other traces.
        if not self.offset_button.isChecked():
            with QSignalBlocker(self.offset_button):
                self.offset_button.setChecked(True)
            self.apply_dt_offsets()
        line = self._dt_lines[path]
        self._offset_drag = (path, event.ydata, self._dt_offsets.get(path, 0.))
        self.statusBar().showMessage(f'DT offset · {path.name}')
        if event.canvas.supports_blit:
            line.set_animated(True)
            event.canvas.draw()

    def spectrum_press(self, event):
        canvas = self.widget_2figs.canvas1
        self.selection_start = None
        if self.widget_2figs.nav.mode:
            self._mass_view_dragging = event.inaxes is canvas.ax_ms
        elif (event.button == 1 and event.inaxes is canvas.ax
              and ('shift' in getattr(event, 'modifiers', ()) or getattr(event, 'key', None) == 'shift')):
            if self.loader is None and not self._updating_plots:
                self.start_offset_drag(event)
        elif event.button == 1 and event.inaxes is canvas.ax_ms and self.runs:
            self.selection_start = (event.x, event.xdata)
        elif (event.button == 1 and event.inaxes is canvas.ax and self.dt_np.size
              and self.loader is None and not self._updating_plots):
            self._dt_preview = Rectangle((event.xdata, 0), 0, 1, transform=canvas.ax.get_xaxis_transform(),
                                         color='tab:orange', alpha=0.25, animated=canvas.supports_blit)
            canvas.ax.add_artist(self._dt_preview)
            if canvas.supports_blit:
                self._dt_background = canvas.copy_from_bbox(canvas.ax.bbox)

    def refresh_dt_background(self, event):
        # A resize or a full redraw invalidates the saved pixels during a drag.
        artist = self._dt_lines[self._offset_drag[0]] if self._offset_drag else self._dt_preview
        if artist is not None and event.canvas.supports_blit:
            ax = self.widget_2figs.canvas1.ax
            self._dt_background = event.canvas.copy_from_bbox(ax.bbox)
            ax.draw_artist(artist)

    def dt_view_motion(self, event):
        canvas = self.widget_2figs.canvas1
        if event.inaxes is not canvas.ax:
            return
        if self._offset_drag:
            path, start, initial = self._offset_drag
            self._dt_offsets[path] = initial + (event.ydata - start) / self._dt_scale
            artist = self._dt_lines[path]
            artist.set_ydata(self.export_data[path]['ims'][2] + self._dt_offsets[path] * self._dt_scale)
        elif self._dt_preview is not None:
            artist = self._dt_preview
            artist.set_width(event.xdata - artist.get_x())
        else:
            return
        if self._dt_background is None:
            canvas.draw_idle()
            return
        canvas.restore_region(self._dt_background)
        canvas.ax.draw_artist(artist)
        canvas.blit(canvas.ax.bbox)

    def spectrum_release(self, event):
        if self._offset_drag:
            path = self._offset_drag[0]
            self._dt_lines[path].set_animated(False)
            self._offset_drag = self._dt_background = None
            self.statusBar().showMessage('DT display offset applied. Turn off Offset to clear.', 3000)
            self.widget_2figs.canvas1.draw_idle()
            return
        press, self.selection_start = self.selection_start, None
        if press and event.inaxes is self.widget_2figs.canvas1.ax_ms and abs(event.x - press[0]) >= 4:
            low, high = sorted((press[1], event.xdata))
            self.set_mass_window(low, high, (low + high)/2)
            self.update_tof_plot()
            return
        if self._mass_view_dragging:
            self._mass_view_dragging = False
            self.mass_view_changed(self.widget_2figs.canvas1.ax_ms)
        if self._dt_preview is not None:
            canvas = self.widget_2figs.canvas1
            start = self._dt_preview.get_x()
            self._dt_preview.remove()
            self._dt_preview = None
            self._dt_background = None
            canvas.draw_idle()
            if event.inaxes is canvas.ax and event.button == 1 and not self.widget_2figs.nav.mode:
                # Treat a few pixels of mouse movement as a single click.
                x_press = canvas.ax.transData.transform((start, 0))[0]
                self.select_dt(start, start if abs(event.x - x_press) < 3 else event.xdata)

    def select_dt(self, start, stop):
        """Select a single bin on click or the bins inside a dragged interval."""
        if not self.dt_np.size or self.loader is not None or self._updating_plots:
            return
        times = self.dt_np[:, 0]
        low, high = sorted((start, stop))
        selected = times[(times >= low) & (times <= high)]
        if start == stop:
            nearest = times[np.argmin(np.abs(times - start))]
            dt_range = (nearest, nearest)
        elif selected.size:
            dt_range = (selected[0], selected[-1])
        else:
            self.statusBar().showMessage('No time bins in the selection. Click to select the nearest bin.')
            return
        try:
            window = self.ims_data.mass_window_for_dt(dt_range, self.mass_step_input.value())
        except (ValueError, RuntimeError) as error:
            self.statusBar().showMessage(str(error))
            return
        if self._dt_range is None:
            self._before_dt = (self.mass_min_input.value(), self.mass_max_input.value(),
                               self.target_mz_input.value())
        if start != stop and len(self.runs) > 1:
            dt_range = (low, high)
        self._dt_range = dt_range
        self.reset_dt_button.setEnabled(True)
        self.set_mass_window(*window)
        self.update_tof_plot()

    def reset_dt_selection(self):
        if self._dt_range is None:
            return
        self.set_mass_window(*self._before_dt)
        self._dt_range = self._before_dt = None
        self.reset_dt_button.setEnabled(False)
        self.update_tof_plot()

    def mass_view_changed(self, axes):
        if self._updating_plots or self.ims_data is None or self.loader is not None:
            return
        self._mass_view_timer.start()

    def apply_mass_view_range(self):
        """Apply a completed mass-axis zoom/pan once, without signal recursion."""
        if (self._updating_plots or self._mass_view_dragging
                or self.ims_data is None or self.loader is not None):
            return
        limits = self.widget_2figs.canvas1.ax_ms.get_xlim()
        if not np.all(np.isfinite(limits)):
            return
        low, high = sorted(limits)
        low = round(max(self.mass_min_input.minimum(), low), self.mass_min_input.decimals())
        high = round(min(self.mass_max_input.maximum(), high), self.mass_max_input.decimals())
        if low >= high or (low == self.mass_min_input.value() and high == self.mass_max_input.value()):
            return
        self.set_mass_window(low, high, (low + high) / 2)
        self.update_tof_plot()

    def set_mass_window(self, low, high, target):
        with QSignalBlocker(self.mass_min_input), QSignalBlocker(self.mass_max_input), QSignalBlocker(self.target_mz_input):
            self.mass_min_input.setValue(low)
            self.mass_max_input.setValue(high)
            self.target_mz_input.setValue(target)

    def mass_range_changed(self, *_):
        low, high = self.mass_min_input.value(), self.mass_max_input.value()
        if low < high:
            self.target_mz_input.blockSignals(True)
            try:
                self.target_mz_input.setValue((low + high) / 2)
            finally:
                self.target_mz_input.blockSignals(False)
        self.update_tof_plot()

    def charge_text_edited(self, text):
        # Clearing a spin box normally restores its last number on focus loss.
        # Reset to the unset sentinel instead, so an old charge cannot be reused.
        if not text.strip():
            self.charge_input.setValue(0)

    def report_error(self, error):
        self.statusBar().showMessage(str(error))
        QMessageBox.warning(self, 'IMS / CCS Converter', str(error))

    def choose_file(self, title, filters):
        filename, _ = QFileDialog.getOpenFileName(self, title, self.filepath, filters)
        if filename:
            self.filepath = str(Path(filename).parent)
        return filename

    def load_calibration(self):
        filename = self.choose_file('Load CCS calibration',
                                    'Calibration tables (*.csv *.tsv *.txt *.dat);;All files (*)')
        if not filename:
            return
        try:
            frame = read_calibration(filename)
            self.update_table(frame)
            self.calibration_file_input.setText(Path(filename).name)
            self.calibration_file_input.setCursorPosition(0)
            self.calibration_file_input.setToolTip(str(Path(filename).resolve()))
            self.fit_new_mass()
        except (ValueError, OSError, KeyError, pd.errors.ParserError) as error:
            self.report_error(error)

    def update_table(self, frame):
        enabled = frame.get('Use', pd.Series(True, index=frame.index))
        enabled = enabled.map(lambda value: str(value).strip().lower() not in ('false', '0', 'no'))
        frame = frame.drop(columns=['Use'], errors='ignore')
        table = self.mass_list_tableWidget
        table.blockSignals(True)
        try:
            table.setColumnCount(len(frame.columns) + 1)
            table.setHorizontalHeaderLabels(['Use', *frame.columns])
            table.setRowCount(len(frame))
            for row, values in enumerate(frame.itertuples(index=False, name=None)):
                table.setItem(row, 0, self.calibration_use_item(bool(enabled.iloc[row])))
                for column, value in enumerate(values, start=1):
                    item = QTableWidgetItem('' if pd.isna(value) else str(value))
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                    table.setItem(row, column, item)
        finally:
            table.blockSignals(False)
        self.invalidate_calibration()

    @staticmethod
    def calibration_use_item(enabled=True):
        item = QTableWidgetItem()
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable |
                      Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(Qt.CheckState.Checked if enabled else Qt.CheckState.Unchecked)
        item.setToolTip('Include this point in the calibration fit. Click Fit calibration after changing.')
        return item

    def calibration_frame(self, selected_only=True):
        table = self.mass_list_tableWidget
        columns = [table.horizontalHeaderItem(i).text() for i in range(1, table.columnCount())]
        enabled = [table.item(row, 0) is not None and
                   table.item(row, 0).checkState() == Qt.CheckState.Checked
                   for row in range(table.rowCount())]
        rows = [[table.item(row, column).text() if table.item(row, column) else ''
                 for column in range(1, table.columnCount())]
                for row in range(table.rowCount()) if not selected_only or enabled[row]]
        if selected_only and len(rows) < 2:
            raise ValueError('Select at least two calibration points in the Use column.')
        row_numbers = [row + 1 for row in range(table.rowCount())
                       if not selected_only or enabled[row]]
        frame = validate_calibration(pd.DataFrame(rows, columns=columns, index=row_numbers))
        if not selected_only:
            frame.insert(0, 'Use', enabled)
        return frame

    def invalidate_calibration(self, *_):
        self.toggle_use_button.setEnabled(self.mass_list_tableWidget.rowCount() > 0)
        self.toggle_use_button.setText('Deselect all' if self.all_calibrants_checked() else 'Select all')
        self.calibration = None
        self.clear_ccs_plot('Calibration changed. Click Fit calibration.')
        canvas = self.widget_figs_fit.canvas1
        message = ('Click Fit calibration to update the curve.'
                   if self.mass_list_tableWidget.rowCount()
                   else 'Load a calibration table to get started.')
        canvas.show_empty(canvas.ax, 'Calibration fit', message)

    def all_calibrants_checked(self):
        table = self.mass_list_tableWidget
        return table.rowCount() > 0 and all(
            table.item(row, 0).checkState() == Qt.CheckState.Checked
            for row in range(table.rowCount()))

    def toggle_calibration_use(self):
        table = self.mass_list_tableWidget
        state = Qt.CheckState.Unchecked if self.all_calibrants_checked() else Qt.CheckState.Checked
        with QSignalBlocker(table):
            for row in range(table.rowCount()):
                table.item(row, 0).setCheckState(state)
        self.invalidate_calibration()

    def calibration_row_menu(self, position):
        table = self.mass_list_tableWidget
        row = table.rowAt(position.y())
        # Preserve a multi-row selection when clicking anywhere on one of its rows.
        if row >= 0 and not table.selectionModel().rowIntersectsSelection(row):
            table.selectRow(row)
        menu = QMenu(table)
        add = menu.addAction('Add row')
        remove = menu.addAction('Remove selected rows')
        remove.setEnabled(row >= 0 and table.selectionModel().hasSelection())
        action = menu.exec(table.viewport().mapToGlobal(position))
        if action is add:
            self.add_one_row()
        elif action is remove:
            self.remove_selected_rows()

    def add_one_row(self):
        table = self.mass_list_tableWidget
        with QSignalBlocker(table):
            row = table.rowCount()
            table.insertRow(row)
            table.setItem(row, 0, self.calibration_use_item())
        table.setCurrentCell(row, 1)
        table.scrollToBottom()
        self.invalidate_calibration()

    def remove_selected_rows(self):
        table = self.mass_list_tableWidget
        rows = sorted({index.row() for index in table.selectedIndexes()}, reverse=True)
        if not rows:
            self.statusBar().showMessage('Select a calibration row or cell to remove.')
            return
        for row in rows:
            table.removeRow(row)
        self.invalidate_calibration()

    def compare_models(self):
        from PyQt6.QtWidgets import QVBoxLayout, QLabel, QTableWidget, QPushButton
        try:
            frame = self.calibration_frame()
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                summary, detail = compare_n2(frame, self.instrument)
            finally:
                QApplication.restoreOverrideCursor()
        except (ValueError,RuntimeError,KeyError,FloatingPointError) as exc:
            self.report_error(exc)
            return
        dialog = QDialog(self)
        dialog.setWindowTitle('N₂ CCS · Leave one Name out')
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel('Checked rows only · All charges of each Name held out together.\n'
                                'Lower MAPE is better. Incomplete predictions are unranked. Bound folds hit a fit limit.'))
        for data in (summary,detail):
            table = QTableWidget(len(data),len(data.columns))
            table.setHorizontalHeaderLabels(list(data.columns))
            table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
            for row, values in enumerate(data.itertuples(index=False,name=None)):
                for col,value in enumerate(values):
                    text = '—' if pd.isna(value) else (f'{value:.5g}' if isinstance(value,float) else str(value))
                    table.setItem(row,col,QTableWidgetItem(text))
            table.resizeColumnsToContents()
            layout.addWidget(table)
        save = QPushButton('Save predictions and summary CSV')
        layout.addWidget(save)
        def export():
            filename,_ = QFileDialog.getSaveFileName(dialog,'Save validation','validation.csv','CSV (*.csv)')
            if filename:
                try:
                    detail.merge(summary,on='Method').to_csv(filename,index=False,encoding='utf-8-sig')
                except OSError as exc:
                    QMessageBox.warning(dialog,'Save error',str(exc))
        save.clicked.connect(export)
        dialog.resize(920,610)
        dialog.exec()

    def fit_new_mass(self):
        self.invalidate_calibration()
        try:
            calibration = IMSCalibration(self.calibration_frame(), self.instrument,
                                         linear_gas=self.ccs_gas_combo.currentData())
            result = calibration.fit(self.method_combo.currentData())
            self.calibration = calibration
            self.plot_calibration()
            params = ', '.join(f'{value:.6g}' for value in result.x)
            self.statusBar().showMessage(f'{self.method_combo.currentText()} fitted: {params}')
            self.update_ccs()
        except (ValueError, RuntimeError, KeyError, FloatingPointError) as error:
            self.report_error(error)

    def calibration_method_changed(self, *_):
        if self.mass_list_tableWidget.rowCount():
            self.fit_new_mass()
        else:
            self.invalidate_calibration()

    def edit_instrument(self):
        dialog = QDialog(self)
        ui = Ui_InstrumentDialog()
        ui.setupUi(dialog, self.instrument)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.instrument = SimpleNamespace(
                voltage_factor=ui.voltage_factor,
                **{key: widget.value() for key, widget in ui.inputs.items()})
            self.calibration_method_changed()

    def plot_calibration(self):
        cal = self.calibration
        frame = cal.cal_data
        result = cal.fit_results[cal.method]
        params = result.x
        observed, predicted = result.observed, result.predicted
        method_name = self.method_combo.currentText()
        ax = self.widget_figs_fit.canvas1.ax
        ax.clear()
        ax.set_axis_on()
        ax.set_navigate(True)
        if cal.method == 'linear':
            corrected = td_to_tc(frame['dt'].to_numpy(), frame['m/z'].to_numpy(), cal.inst)
            x = np.linspace(corrected.min(), corrected.max(), 200)
            slope, intercept = params
            ax.plot(corrected, observed, 'o', label='Calibrants')
            point_x, point_y = corrected, observed
            ax.plot(x, slope*x + intercept, '-', label='Linear fit')
            title = f'{method_name}   CCS = {slope:.4g} × dt′ {intercept:+.4g}'
            ax.set_xlabel('EDC-corrected drift time (ms)', fontsize=8)
            gas = 'He' if cal.ccs_gas == 'He' else 'N₂'
            ax.set_ylabel(f'CCS {gas} (Å²)', fontsize=8)
        else:
            if cal.method == 'power':
                title = f'{method_name}   a={params[0]:.5g}, b={params[1]:.5g}'
                label = 'CCS N₂ (Å²)'
            else:
                a, g, t0, d = result.blend_params
                scale = ''
                if cal.method in ('blend_free', 'imscal'):
                    scale = f'a={a:.4g}, '
                title = (f'{method_name}   {scale}g={g:.4g}, '
                         f't₀={t0:.4g} ms, d={d:.4g}')
                label = 'Drift time (ms)'
            low, high = min(observed.min(), predicted.min()), max(observed.max(), predicted.max())
            ax.plot([low, high], [low, high], '--', color='gray')
            ax.plot(observed, predicted, 'o')
            point_x, point_y = observed, predicted
            ax.set_xlabel('Reference ' + label, fontsize=8)
            ax.set_ylabel('Fitted ' + label, fontsize=8)
        r2 = f'{result.r_squared:.5f}' if np.isfinite(result.r_squared) else 'N/A'
        title += f'\nR² = {r2}   RMSE = {result.rmse:.4g} {result.rmse_unit}   n = {len(frame)}'
        ax.set_title(title.replace(method_name + '   ', method_name + '\n') if len(method_name) > 25 else title, fontsize=8)
        for row_number, x_value, y_value in zip(frame.index, point_x, point_y):
            ax.annotate(str(row_number), (x_value, y_value), xytext=(6, 6),
                        textcoords='offset points', fontsize=8,
                        ha='left', va='bottom',
                        bbox=dict(facecolor='white', edgecolor='none', alpha=0.7, pad=0.5))
        ax.margins(x=0.10, y=0.18)
        ax.tick_params(labelsize=8)
        self.widget_figs_fit.canvas1.fig.set_layout_engine('tight')
        self.widget_figs_fit.canvas1.draw_idle()

    def show_files(self):
        self.files_dialog.show()
        self.files_dialog.raise_()
        self.files_dialog.activateWindow()

    def compare_files(self):
        picker = AcquisitionPicker(self.filepath, self.runs, self.files_dialog)
        if picker.exec():
            self.filepath = str(picker.folder)
            self.add_files(picker.chosen)
        picker.deleteLater()

    def add_files(self, paths):
        if self.loader is not None:
            return
        self.pending_files = [p for p in dict.fromkeys(Path(x).resolve() for x in paths) if p not in self.runs]
        if self.pending_files:
            self.start_ims_loading(str(self.pending_files.pop(0)))

    def dragEnterEvent(self, event):
        if self.loader is None and any(is_acquisition(Path(u.toLocalFile())) for u in event.mimeData().urls() if u.isLocalFile()):
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = [Path(u.toLocalFile()) for u in event.mimeData().urls() if u.isLocalFile()]
        self.add_files(p for p in paths if is_acquisition(p))
        event.acceptProposedAction()

    def remove_files(self, paths):
        active = self.source_combo.currentData()
        for path in paths:
            self.runs.pop(path)
            self.file_bounds.pop(path)
            self._dt_offsets.pop(path, None)
        self._mass_view_timer.stop()
        self.selection_start = None
        self.export_data.clear()
        # A combo with placeholder text can stay at index -1 after clear/addItem.
        # Keep the chosen source, otherwise prefer the latest remaining IMS run.
        if self.runs and active not in self.runs:
            active = next((path for path in reversed(self.runs) if self.runs[path].has_ims),
                          next(reversed(self.runs)))
        with QSignalBlocker(self.source_combo):
            self.source_combo.clear()
            for path in self.runs:
                self.source_combo.addItem(path.name, path)
                if path == active:
                    self.source_combo.setCurrentIndex(self.source_combo.count() - 1)
        self.ims_data = self.runs.get(self.source_combo.currentData())
        self.fname = self.ims_data.filename if self.ims_data else ''
        if self.ims_data is None or not self.ims_data.has_ims:
            self.clear_dt_selection()
        self.update_file_list()
        self.widget_2figs.nav.update()
        if self.runs:
            self.full_bounds = (min(r[0] for r in self.file_bounds.values()),
                                max(r[1] for r in self.file_bounds.values()))
            self.update_tof_plot()
        else:
            self.full_bounds = None
            self._dt_lines.clear()
            self._offset_drag = self._dt_background = self._dt_preview = None
            self.apply_dt_offsets()
            self.mass_np = np.empty((0, 2))
            self.dt_np = np.empty((0, 2))
            for control in (self.target_mz_input, self.charge_input, self.auto_popout_checkbox):
                control.setEnabled(True)
            self.clear_ccs_plot('Add IMS files to start a comparison.')
            canvas = self.widget_2figs.canvas1
            for ax, title in [(canvas.ax, 'Drift-time distribution'), (canvas.ax_ms, 'Mass spectrum')]:
                canvas.show_empty(ax, title, 'Add IMS files to display data.')
            self.widget_2figs.nav.hide()

    def update_file_list(self):
        self.files_dialog.set_files(self.runs)
        self.source_combo.setEnabled(bool(self.runs))
        self.source_combo.setToolTip(str(self.source_combo.currentData() or 'No file loaded'))
        with QSignalBlocker(self.source_combo):
            for index, path in enumerate(self.runs):
                duplicate = sum(p.name == path.name for p in self.runs) > 1
                self.source_combo.setItemText(index, str(path) if duplicate else path.name)
                self.source_combo.setItemData(index, str(path), Qt.ItemDataRole.ToolTipRole)
        self.size_combo_menus()

    def change_source(self):
        path = self.source_combo.currentData()
        if path in self.runs:
            self.source_combo.setToolTip(str(path))
            previous = self.ims_data
            self.ims_data = self.runs[path]
            self.fname = self.ims_data.filename
            # Switching between plotted sources leaves the overlaid curves intact.
            if (previous is not None and previous.has_ims == self.ims_data.has_ims
                    and path in self.export_data):
                self.select_plotted_source()
                self.update_ccs()
                return
            if not self.ims_data.has_ims:
                self.clear_dt_selection()
            self.update_tof_plot()

    def export_spectrum(self, kind):
        if self._mass_view_timer.isActive():
            self.apply_mass_view_range()
        if not any(kind in spectra for spectra in self.export_data.values()):
            self.statusBar().showMessage('Select a valid mass window before exporting.')
            return
        name = 'DT' if kind == 'ims' else 'MS'
        path, _ = QFileDialog.getSaveFileName(
            self.files_dialog, f'Export {name}', f'{name}_spectra.csv', 'CSV (*.csv)')
        if not path:
            return
        frames = []
        for source, spectra in self.export_data.items():
            if kind not in spectra:
                continue
            axis, raw, shown = spectra[kind]
            gate = self.runs[source].dt_range if kind == 'ms' else None
            frames.append(pd.DataFrame({'file': source.name, 'source_path': str(source),
                         'dt_ms' if kind == 'ims' else 'mz': axis,
                         'intensity': raw, 'display_intensity': shown,
                         'dt_min_ms': gate[0] if gate else '', 'dt_max_ms': gate[1] if gate else '',
                         'mz_min': self.mass_min_input.value(), 'mz_max': self.mass_max_input.value()}))
        try:
            pd.concat(frames, ignore_index=True).to_csv(path, index=False, encoding='utf-8-sig')
            self.statusBar().showMessage(f'Saved {name} for {len(frames)} acquisitions.')
        except OSError as exc:
            self.report_error(exc)

    def load_tofms(self):
        self.loadtof_buttom.setDefaultAction(self.load_mzml_action)
        if self.loader is not None:
            return
        filename = self.choose_file('Load IMS-MS data', 'mzML files (*.mzML *.mzml);;All files (*)')
        if not filename:
            return
        self.add_files([filename])

    def load_raw(self):
        self.loadtof_buttom.setDefaultAction(self.load_raw_action)
        if self.loader is not None:
            return
        filename = QFileDialog.getExistingDirectory(
            self, 'Select a Waters .raw acquisition folder', self.filepath)
        if not filename:
            return
        if Path(filename).suffix.lower() != '.raw':
            self.report_error('Select the .raw acquisition folder itself, not its parent folder.')
            return
        self.filepath = str(Path(filename).parent)
        self.add_files([filename])

    def start_ims_loading(self, filename):
        if self.loader is not None:
            return
        mass_range = (self.mass_min_input.value(), self.mass_max_input.value(),
                      self.mass_step_input.value())
        self.centralWidget().setEnabled(False)
        self.files_dialog.setEnabled(False)
        self.loader = IMSLoader(filename, mass_range, self)
        self.loader.progress.connect(self.show_load_progress)
        self.loader.loaded.connect(self.ims_loaded)
        self.loader.failed.connect(self.ims_failed)
        self.loader.finished.connect(self.ims_loading_finished)
        self.statusBar().showMessage('Loading ' + Path(filename).name)
        self.loader.start()

    def show_load_progress(self, text):
        if self.loader:
            self.statusBar().showMessage(f'{Path(self.loader.filename).name} · {text}')

    def ims_loaded(self, data):
        path = Path(data.filename).resolve()
        self.runs[path] = data
        if data.has_ims and self.offset_button.isChecked() and self._dt_offsets:
            self._dt_offsets[path] = max(self._dt_offsets.values()) + 0.3
        with QSignalBlocker(self.source_combo):
            self.source_combo.addItem(path.name, path)
            if data.has_ims or self.ims_data is None or not self.ims_data.has_ims:
                self.source_combo.setCurrentIndex(self.source_combo.count()-1)
        low, high, _ = data.mz_range
        self.file_bounds[path] = (low, high)
        current = (self.mass_min_input.value(), self.mass_max_input.value())
        previous = self.full_bounds
        self.full_bounds = (low, high) if previous is None else (min(low, previous[0]), max(high, previous[1]))
        low, high = self.full_bounds if previous is None or np.allclose(current, previous, rtol=0, atol=.0001) else current
        with QSignalBlocker(self.mass_min_input), QSignalBlocker(self.mass_max_input), QSignalBlocker(self.target_mz_input):
            self.mass_min_input.setValue(low)
            self.mass_max_input.setValue(high)
            if previous is None or not low <= self.target_mz_input.value() <= high:
                self.target_mz_input.setValue((low + high) / 2)
        self.ims_data = self.runs[self.source_combo.currentData()]
        if not self.ims_data.has_ims:
            self.clear_dt_selection()
        self.widget_2figs.nav.update()
        self.widget_2figs.nav.setEnabled(True)
        self.widget_2figs.nav.show()
        self.fname = self.ims_data.filename
        self.update_file_list()
        self.update_tof_plot()

    def ims_failed(self, message):
        self.report_error(message)

    def ims_loading_finished(self):
        self.centralWidget().setEnabled(True)
        self.files_dialog.setEnabled(True)
        self.loader.deleteLater()
        self.loader = None
        if self.pending_files:
            self.start_ims_loading(str(self.pending_files.pop(0)))

    def closeEvent(self, event):
        if self.loader is not None:
            self.statusBar().showMessage('Please wait for IMS data loading to finish before closing.')
            event.ignore()
            return
        super().closeEvent(event)

    def plot_runs(self, canvas, window):
        spectra = {}
        for index, (path, data) in enumerate(self.runs.items()):
            gate = self._dt_range
            if gate is not None and not data.has_ims:
                continue
            if gate is not None and gate[0] == gate[1]:
                times = data.processed_data['ims']['dt'].to_numpy()
                nearest = times[np.argmin(np.abs(times - gate[0]))]
                gate = (nearest, nearest)
            if data.mz_range != window or data.dt_range != gate:
                data.process(window, dt_range=gate, allow_empty=len(self.runs) > 1)
            label = path.name if sum(p.name == path.name for p in self.runs) == 1 else str(path)
            spectra[path] = {}
            for key, axis in [('ims', canvas.ax), ('ms', canvas.ax_ms)]:
                if key == 'ims' and not data.has_ims:
                    continue
                x, y = data.processed_data[key].to_numpy().T
                shown = normal_minmax(y) if self.normalize.isChecked() and y.size else y
                line, = axis.plot(x, shown, label=label, color=f'C{index % 10}',
                                  alpha=.58 if len(self.runs)>1 else 1.)
                if key == 'ims':
                    self._dt_lines[path] = line
                spectra[path][key] = (x, y, shown)
        legend_size = 9
        if canvas.ax.lines:
            canvas.ax.legend(fontsize=legend_size)
        if canvas.ax_ms.lines:
            # Matplotlib's automatic placement scans every mass point on every
            # draw. Place the legend opposite the stronger peaks just once.
            middle = (window[0] + window[1]) / 2
            left = right = 0.
            for traces in spectra.values():
                x, _, y = traces['ms']
                split = np.searchsorted(x, middle)
                left += y[:split].max(initial=0.)
                right += y[split:].max(initial=0.)
            canvas.ax_ms.legend(loc='upper left' if right > left else 'upper right', fontsize=legend_size)
        self.export_data = spectra
        self.select_plotted_source()

    def select_plotted_source(self):
        """Use the full-resolution displayed traces for saving and DT selection."""
        traces = self.export_data[self.source_combo.currentData()]
        mz, _, intensity = traces['ms']
        self.mass_np = np.column_stack((mz, intensity))
        if 'ims' in traces:
            dt, _, intensity = traces['ims']
            self.dt_np = np.column_stack((dt, intensity))
        else:
            self.dt_np = np.empty((0, 2))

    def update_tof_plot(self, *_):
        self._mass_view_timer.stop()
        if self.ims_data is None:
            return
        canvas = self.widget_2figs.canvas1
        self._updating_plots = True
        self._offset_drag = None
        self._dt_lines.clear()
        self._dt_preview = None
        self._dt_background = None
        self.selection_start = None
        canvas.ax.clear()
        canvas.ax_ms.clear()
        canvas.ax.set_axis_on()
        canvas.ax_ms.set_axis_on()
        canvas.ax.set_navigate(True)
        canvas.ax_ms.set_navigate(True)
        self.mass_np = np.empty((0, 2))
        self.dt_np = np.empty((0, 2))
        try:
            low, high = self.mass_min_input.value(), self.mass_max_input.value()
            self.export_data = {}
            for control in (self.target_mz_input, self.charge_input, self.auto_popout_checkbox):
                control.setEnabled(self.ims_data.has_ims)
            self.reset_dt_button.setVisible(self.ims_data.has_ims)
            self.plot_runs(canvas, (low, high, self.mass_step_input.value()))
            if canvas.ax.lines:
                canvas.ax.set_title(f'Drift-time distribution · m/z {low:g}–{high:g}')
                if self._dt_range is not None:
                    start, stop = self._dt_range
                    if start == stop:
                        canvas.ax.axvspan(start, stop, color='tab:orange', linewidth=2)
                        label = f'{start:.4f}'
                    else:
                        canvas.ax.axvspan(start, stop, color='tab:orange', alpha=0.25)
                        label = f'{start:.4f}–{stop:.4f}'
                    canvas.ax_ms.set_title(f'Mass spectrum · DT {label} ms')
            else:
                canvas.show_empty(canvas.ax, 'MS-only data',
                                  'No ion-mobility data found. The mass spectrum is shown below.')
            canvas.ax_ms.set_xlim(low, high)
            self.update_ccs()
        except (ValueError, RuntimeError, KeyError, FloatingPointError) as error:
            self.clear_ccs_plot(str(error))
        finally:
            if self.ims_data.has_ims:
                canvas.ax.set_xlabel('Drift time (ms) · Click or drag to select')
            if self.export_data:
                self.apply_dt_offsets()
            else:
                self._dt_lines.clear()
                self.offset_button.setEnabled(False)
            canvas.ax_ms.set_xlabel('m/z')
            canvas.ax_ms.set_ylabel('Relative intensity' if self.normalize.isChecked() else 'Intensity (a.u.)')
            # Axes.clear() replaces its callback registry; reconnect each redraw.
            canvas.ax_ms.callbacks.connect('xlim_changed', self.mass_view_changed)
            self._updating_plots = False
            canvas.draw_idle()

    def update_ccs(self, *_):
        """Refresh conversion without replotting the mass and drift-time axes."""
        if self.ims_data is None or not self.export_data:
            return
        low, high = self.mass_min_input.value(), self.mass_max_input.value()
        if not self._updating_plots and self.ims_data.mz_range != (low, high, self.mass_step_input.value()):
            self.update_tof_plot()
            return
        if not self.ims_data.has_ims:
            self.clear_ccs_plot('MS-only source. Choose an IMS source for DT selection and CCS.')
            return
        charge = self.charge_input.value()
        if charge <= 0:
            self.clear_ccs_plot('Set Charge z to a positive integer to convert drift time to CCS.')
            return
        if self.calibration is None:
            self.clear_ccs_plot('Load and fit calibration to plot CCS.')
            return
        try:
            mz = self.target_mz_input.value()
            if not low <= mz <= high:
                raise ValueError('Ion m/z must lie inside the selected mass range.')
            converter = self.calibration.converter((mz, charge))
            if self.calibration.ccs_gas == 'N2' and self.ccs_gas_combo.currentData() == 'He':
                self.ims_data.ccs_converter = lambda td: ccs_n2_he(converter(td))
            else:
                self.ims_data.ccs_converter = converter
            self.ims_data.convert_ims()
            self.ccs_np = self.ims_data.converted_ims
            self.statusBar().showMessage(
                f'{self.method_combo.currentText()} · m/z {low:g}–{high:g} · '
                f'{self.ims_data.excluded_points} drift-time points outside the valid CCS domain')
            self.update_save_controls()
            self.update_popup()
            if self.auto_popout_checkbox.isChecked() and (self.ccs_dialog is None or not self.ccs_dialog.isVisible()):
                self.fig_pop_plot()
        except (ValueError, RuntimeError, KeyError, FloatingPointError) as error:
            self.clear_ccs_plot(str(error))

    def clear_ccs_plot(self, message):
        self.ccs_np = np.empty((0, 2))
        if self.ims_data is not None:
            self.ims_data.converted_ims = None
            self.ims_data.ccs_converter = None
        self.statusBar().showMessage(message)
        self.update_save_controls()
        self.update_popup()

    def draw_ccs(self, ax):
        if self.ims_data is not None and not self.ims_data.has_ims:
            self.ccs_ui.widget_child.canvas1.show_empty(
                ax, 'CCS unavailable', 'This file contains no ion-mobility data.')
            return
        ax.clear()
        ax.set_axis_on()
        ax.set_navigate(True)
        if self.ccs_np.size:
            ax.plot(self.ccs_np[:, 0], self.ccs_np[:, 1])
        gas = 'He' if self.ccs_gas_combo.currentData() == 'He' else 'N₂'
        ax.set_xlabel(f'CCS {gas} (Å²)')
        ax.set_ylabel('Normalized intensity')
        charge_label = (f'z={self.charge_input.value()}' if self.charge_input.value() > 0
                        else 'charge not set')
        ax.set_title(f'{self.method_combo.currentText()} · ion m/z {self.target_mz_input.value():g}, '
                     f'{charge_label}')

    def update_popup(self):
        if self.ccs_dialog is not None:
            self.draw_ccs(self.ccs_ui.widget_child.canvas1.ax)
            self.ccs_ui.widget_child.canvas1.draw_idle()
            self.ccs_dialog.setWindowTitle(Path(self.fname).name + ' — CCS')

    def auto_popout_changed(self, enabled):
        if enabled:
            self.fig_pop_plot()
        elif self.ccs_dialog is not None:
            self.ccs_dialog.hide()

    def fig_pop_plot(self):
        if not self.ccs_np.size:
            return
        if self.ccs_dialog is None:
            self.ccs_dialog = QDialog(self)
            self.ccs_ui = Ui_child1()
            self.ccs_ui.setupUi(self.ccs_dialog)
        self.update_popup()
        self.ccs_dialog.show()
        self.ccs_dialog.raise_()

    def save_mass_list(self):
        try:
            frame = self.calibration_frame(selected_only=False)
            filename, _ = QFileDialog.getSaveFileName(self, 'Save calibration table',
                                                      str(Path(self.filepath) / 'ccs_calibration.csv'),
                                                      'CSV (*.csv);;TSV (*.tsv)')
            if filename:
                frame.to_csv(filename, index=False, sep='\t' if filename.lower().endswith('.tsv') else ',')
        except (ValueError, OSError) as error:
            self.report_error(error)

    def update_save_controls(self):
        combo = self.save_type_combo
        available = {'mass': bool(self.mass_np.size and self.export_data),
                     'dt': bool(self.dt_np.size and self.export_data),
                     'ccs': bool(self.ccs_np.size)}
        with QSignalBlocker(combo):
            for index in range(combo.count()):
                keys = combo.itemData(index).split('+')
                combo.model().item(index).setEnabled(all(available[key] for key in keys))
            if self.ims_data is None:
                combo.setCurrentIndex(0)
            elif not self.ims_data.has_ims:
                combo.setCurrentIndex(combo.findData('mass'))
        combo.setEnabled(any(available.values()))
        self.save_button.setEnabled(combo.model().item(combo.currentIndex()).isEnabled())
        self.save_button.setToolTip(
            'Fit a calibration and set a positive charge to save CCS.'
            if 'ccs' in combo.currentData() and not available['ccs']
            else 'Save the selected spectra from Source.')
        self.popout_button.setEnabled(available['ccs'])
        self.files_dialog.dt_button.setEnabled(any('ims' in s for s in self.export_data.values()))
        self.files_dialog.ms_button.setEnabled(any('ms' in s for s in self.export_data.values()))

    def save_source(self):
        """Save the selected traces together using one filename and overwrite check."""
        if self._mass_view_timer.isActive():
            self.apply_mass_view_range()
        if not self.save_button.isEnabled():
            return
        gas = self.ccs_gas_combo.currentData()
        traces = {
            'mass': ('_ms', self.mass_np, 'mz intensity'),
            'dt': ('_dt', self.dt_np, 'drift_time_ms intensity'),
            'ccs': ('_ccs_he_d' if gas == 'He' else '_ccs_d', self.ccs_np,
                    f'CCS_{gas}_Angstrom_squared normalized_intensity'),
        }
        keys = self.save_type_combo.currentData().split('+')
        selected = [traces[key] for key in keys]
        source = Path(self.fname)
        default = source.with_name(source.stem + selected[0][0] + '.dat')
        filename, selected_filter = QFileDialog.getSaveFileName(
            self, f'Save {self.save_type_combo.currentText()}', str(default),
            'Data (*.dat);;Text (*.txt)',
            options=QFileDialog.Option.DontConfirmOverwrite)
        if not filename:
            return
        path = Path(filename)
        if path.suffix.lower() not in ('.dat', '.txt'):
            path = Path(str(path) + ('.txt' if selected_filter == 'Text (*.txt)' else '.dat'))
        stem = path.stem
        for suffix in ('_ms', '_dt', '_ccs_d', '_ccs_he_d'):
            if stem.lower().endswith(suffix):
                stem = stem[:-len(suffix)]
                break
        exports = []
        for suffix, data, header in selected:
            # Preserve a custom filename for the existing CCS-only export.
            target = path if keys == ['ccs'] else path.with_name(stem + suffix + path.suffix)
            exports.append((target, data, header))
        existing = [str(target) for target, _, _ in exports if target.exists()]
        if existing:
            answer = QMessageBox.question(
                self, 'Replace existing spectra?',
                'Replace these existing files?\n\n' + '\n'.join(existing),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                return
        saved = []
        try:
            for target, data, header in exports:
                np.savetxt(target, data, delimiter='\t', header=header)
                saved.append(target.name)
        except OSError as error:
            detail = f' Already saved: {", ".join(saved)}.' if saved else ''
            self.report_error(f'Could not save {target.name}: {error}.{detail}')
            return
        self.statusBar().showMessage(f'Saved: {", ".join(saved)} — {path.parent}')


if __name__ == '__main__':
    app = QApplication(sys.argv)
    window = MyMainForm()
    window.show()
    sys.exit(app.exec())
