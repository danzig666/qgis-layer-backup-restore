# -*- coding: utf-8 -*-
"""Layer Backup & Restore - dialogs (Qt5 and Qt6 compatible via qgis.PyQt)."""
import os

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
)
from qgis.core import QgsProject

from . import core


def _tree_path(layer):
    """'Group/Subgroup' of a layer in the layer tree, '' at the root."""
    node = QgsProject.instance().layerTreeRoot().findLayer(layer.id())
    parts = []
    parent = node.parent() if node else None
    while parent is not None and parent.parent() is not None:
        parts.append(parent.name())
        parent = parent.parent()
    return "/".join(reversed(parts))


class LayerChooserDialog(QDialog):
    """Checkable list of layers; all ticked by default."""

    def __init__(self, layers, title, message, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(520)
        self._layers = layers

        lay = QVBoxLayout(self)
        lbl = QLabel(message)
        lbl.setWordWrap(True)
        lay.addWidget(lbl)

        self.list = QListWidget()
        for lyr in layers:
            group = _tree_path(lyr)
            text = lyr.name() + ("   [{}]".format(group) if group else "")
            if core.is_restored(lyr):
                text += "   (currently a restored backup)"
            item = QListWidgetItem(text)
            item.setToolTip(lyr.source())
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            self.list.addItem(item)
        lay.addWidget(self.list)

        row = QHBoxLayout()
        b_all = QPushButton("Select all")
        b_none = QPushButton("Select none")
        b_all.clicked.connect(lambda: self._set_all(Qt.CheckState.Checked))
        b_none.clicked.connect(lambda: self._set_all(Qt.CheckState.Unchecked))
        row.addWidget(b_all)
        row.addWidget(b_none)
        row.addStretch()
        lay.addLayout(row)

        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _set_all(self, state):
        for i in range(self.list.count()):
            self.list.item(i).setCheckState(state)

    def selected_layers(self):
        return [self._layers[i] for i in range(self.list.count())
                if self.list.item(i).checkState() == Qt.CheckState.Checked]


def choose_layers(layers, title, message, parent=None):
    """Return the chosen layers. Asks only when there is more than one;
    returns [] on cancel."""
    if len(layers) <= 1:
        return list(layers)
    dlg = LayerChooserDialog(layers, title, message, parent)
    if dlg.exec() != QDialog.DialogCode.Accepted:
        return []
    return dlg.selected_layers()


class FileChooserDialog(QDialog):
    """Checkable list of files; none ticked by default."""

    def __init__(self, paths, title, message, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(480)
        self._paths = paths
        lay = QVBoxLayout(self)
        lbl = QLabel(message)
        lbl.setWordWrap(True)
        lay.addWidget(lbl)
        self.list = QListWidget()
        for p in paths:
            item = QListWidgetItem(os.path.basename(p))
            item.setToolTip(p)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            self.list.addItem(item)
        lay.addWidget(self.list)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def selected_paths(self):
        return [self._paths[i] for i in range(self.list.count())
                if self.list.item(i).checkState() == Qt.CheckState.Checked]


def choose_extra_files(paths, parent=None):
    """Ask which same-name, non-dataset files to add to a backup.
    Returns the chosen paths ([] = none), or None if the user cancelled."""
    if not paths:
        return []
    dlg = FileChooserDialog(
        paths, "Other files with the same name",
        "These files share the layer's file name but are not part of its data, "
        "so they are not backed up. Tick any you want to include anyway:", parent)
    if dlg.exec() != QDialog.DialogCode.Accepted:
        return None
    return dlg.selected_paths()
