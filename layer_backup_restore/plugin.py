# -*- coding: utf-8 -*-
"""
Layer Backup & Restore - QGIS plugin (QGIS 3.32+ and QGIS 4 / Qt6).

Inspired by the "Backup layer" plugin by Josef Källgården (GPL).
"""
import os

from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction, QFileDialog, QMenu, QMessageBox
from qgis.core import Qgis

from . import core
from .dialogs import choose_extra_files, choose_layers

MENU_NAME = "&Layer Backup && Restore"
TITLE = "Layer Backup & Restore"


class LayerBackupRestore:

    def __init__(self, iface):
        self.iface = iface
        self.plugin_dir = os.path.dirname(__file__)
        self.actions = []
        self.restore_menu = None

    # ------------------------------------------------------------------ GUI
    def initGui(self):
        icon = QIcon(os.path.join(self.plugin_dir, "icon.png"))
        mw = self.iface.mainWindow()

        self.backup_action = QAction(icon, "Backup active layer (zip)", mw)
        self.backup_action.setToolTip("Layer Backup & Restore: zip the active layer's data files")
        self.backup_action.triggered.connect(self.backup_active)
        self.iface.addToolBarIcon(self.backup_action)
        self.iface.addPluginToMenu(MENU_NAME, self.backup_action)
        self.actions.append(self.backup_action)

        self.restore_menu = QMenu("Restore backup of active layer", mw)
        self.restore_menu.setIcon(icon)
        self.restore_menu.aboutToShow.connect(
            lambda: self._fill_restore_menu(self.restore_menu, self.iface.activeLayer()))
        self.iface.addPluginToMenu(MENU_NAME, self.restore_menu.menuAction())
        self.actions.append(self.restore_menu.menuAction())

        self.revert_action = QAction("Revert active layer to original data", mw)
        self.revert_action.triggered.connect(
            lambda: self.revert(self.iface.activeLayer()))
        self.iface.addPluginToMenu(MENU_NAME, self.revert_action)
        self.actions.append(self.revert_action)

        # Layers panel right-click entries. They are registered with QGIS's own
        # custom-action API (not by editing the menu when it is shown), so they
        # also appear when another plugin builds the layer tree menu itself.
        self.ctx_backup = QAction(icon, "Backup Layer Data (zip)", mw)
        self.ctx_backup.triggered.connect(lambda: self.backup(self._ctx_layer()))
        self.ctx_restore_menu = QMenu("Restore Backup", mw)
        self.ctx_restore_menu.setIcon(icon)
        self.ctx_restore_menu.aboutToShow.connect(
            lambda: self._fill_restore_menu(self.ctx_restore_menu, self._ctx_layer()))
        self.ctx_restore = self.ctx_restore_menu.menuAction()
        self.ctx_revert = QAction("Revert to Original Data", mw)
        self.ctx_revert.triggered.connect(lambda: self.revert(self._ctx_layer()))
        self.ctx_actions = [self.ctx_backup, self.ctx_restore, self.ctx_revert]
        for action in self.ctx_actions:
            for layer_type in (Qgis.LayerType.Vector, Qgis.LayerType.Raster):
                self.iface.addCustomActionForLayerType(action, "", layer_type, True)

        view = self.iface.layerTreeView()
        view.currentLayerChanged.connect(self._update_ctx_actions)
        self._update_ctx_actions(view.currentLayer())

    def unload(self):
        try:
            self.iface.layerTreeView().currentLayerChanged.disconnect(self._update_ctx_actions)
        except (TypeError, RuntimeError):
            pass
        for action in getattr(self, "ctx_actions", []):
            self.iface.removeCustomActionForLayerType(action)
        for action in self.actions:
            self.iface.removePluginMenu(MENU_NAME, action)
        self.iface.removeToolBarIcon(self.backup_action)
        for menu in (self.restore_menu, getattr(self, "ctx_restore_menu", None)):
            if menu is not None:
                menu.deleteLater()
        self.actions = []
        self.ctx_actions = []

    # ------------------------------------------------------------ helpers
    def _msg(self, text, level=Qgis.MessageLevel.Info, duration=6):
        self.iface.messageBar().pushMessage(TITLE, text, level, duration)

    def _error(self, text):
        self._msg(text, Qgis.MessageLevel.Critical, 10)

    @staticmethod
    def _fmt(stamp):
        return stamp.strftime("%Y-%m-%d %H:%M:%S")

    # ------------------------------------------------- layer context menu
    def _ctx_layer(self):
        return self.iface.layerTreeView().currentLayer()

    def _update_ctx_actions(self, layer=None):
        """Show only the right-click entries that make sense for `layer`.
        QGIS adds these same QAction objects to every layer menu, so hiding an
        action hides it in the menu."""
        if layer is None:
            layer = self._ctx_layer()
        is_file = layer is not None and core.layer_file_path(layer) is not None
        restored = core.is_restored(layer)
        self.ctx_backup.setVisible(is_file)
        self.ctx_restore.setVisible(is_file or restored)
        self.ctx_revert.setVisible(restored)
        stamp = (layer.customProperty(core.PROP_RESTORED_STAMP) or "") if restored else ""
        self.ctx_revert.setText("Revert to Original Data" + (
            "  (now showing backup {})".format(stamp.replace("T", " ")) if stamp else ""))

    def _fill_restore_menu(self, menu, layer):
        menu.clear()
        if layer is None:
            menu.addAction("No active layer").setEnabled(False)
            return
        base = core.base_file_path(layer)
        if not base:
            menu.addAction("Not a file based layer").setEnabled(False)
            return
        current = core.restored_zip(layer)
        backups = core.list_backups(base)
        if not backups:
            menu.addAction("No backups found next to {}".format(os.path.basename(base))).setEnabled(False)
        for stamp, zip_path in backups:
            a = menu.addAction(self._fmt(stamp))
            a.setToolTip(zip_path)
            if current and core.norm_path(current) == core.norm_path(zip_path):
                a.setCheckable(True)
                a.setChecked(True)
            a.triggered.connect(
                lambda checked=False, l=layer, z=zip_path: self.restore(l, z))
        menu.addSeparator()
        a = menu.addAction("Browse for a backup zip…")
        a.triggered.connect(lambda checked=False, l=layer: self.restore_browse(l))

    # ------------------------------------------------------------ actions
    def backup_active(self):
        layer = self.iface.activeLayer()
        if layer is None:
            self._error("Select a layer first.")
            return
        main = core.layer_file_path(layer)
        if not main:
            self._error("'{}' is not a file based layer (databases, web and memory "
                        "layers cannot be backed up).".format(layer.name()))
            return
        reply = QMessageBox.question(
            self.iface.mainWindow(), "Backup layer?",
            "This will zip these files:\n\n  {}\n\ninto\n\n  {}\n\nContinue?".format(
                "\n  ".join(os.path.basename(f) for f in core.companion_files(main)),
                core.backup_zip_name(core.base_file_path(layer) or main)),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes)
        if reply == QMessageBox.StandardButton.Yes:
            self.backup(layer)

    def backup(self, layer):
        if layer is None:
            self._error("Select a layer first.")
            return
        unsaved = core.unsaved_layers(layer)
        if unsaved:
            if unsaved == [layer]:
                text = "'{}' has unsaved edits. ".format(layer.name())
            else:
                text = "These layers use the same data file and have unsaved edits:\n\n  {}\n\n".format(
                    "\n  ".join(l.name() for l in unsaved))
            reply = QMessageBox.warning(
                self.iface.mainWindow(), "Unsaved edits",
                text + "They will NOT be in the backup.\n\nBack up anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if reply != QMessageBox.StandardButton.Yes:
                return
        main = core.layer_file_path(layer)
        extras = choose_extra_files(core.backup_candidates(main)[1], self.iface.mainWindow()) if main else []
        if extras is None:
            return
        try:
            zip_path = core.create_backup(layer, extras)
        except core.BackupError as e:
            self._error(str(e))
            return
        self._msg("Backup created: {}".format(zip_path), Qgis.MessageLevel.Success)
        self._update_ctx_actions()

    def restore_browse(self, layer):
        base = core.base_file_path(layer)
        start = os.path.dirname(base) if base else ""
        zip_path, _ = QFileDialog.getOpenFileName(
            self.iface.mainWindow(), "Choose a backup zip", start, "Zip archives (*.zip)")
        if zip_path:
            self.restore(layer, zip_path)

    def restore(self, layer, zip_path):
        base = core.base_file_path(layer)
        if not base:
            self._error("Cannot find the original data file of '{}'.".format(layer.name()))
            return
        sharing = core.layers_sharing_base(base)
        if layer in sharing:  # right-clicked layer first
            sharing.remove(layer)
        sharing.insert(0, layer)
        chosen = choose_layers(
            sharing, "Restore backup",
            "{} layers in this project use\n{}\n\nTick the layers that should be "
            "switched to the backup '{}':".format(len(sharing), base, os.path.basename(zip_path)),
            self.iface.mainWindow())
        if not chosen:
            return
        try:
            new_main, stamp, problems = core.restore_layers(chosen, zip_path, base)
        except core.BackupError as e:
            self._error(str(e))
            return
        self.iface.mapCanvas().refreshAllLayers()
        self._update_ctx_actions()
        done = len(chosen) - len(problems)
        if done:
            self._msg("{} layer(s) now show the backup from {} ({})".format(
                done, self._fmt(stamp), os.path.dirname(new_main)), Qgis.MessageLevel.Success)
        self._report_problems(problems, "switched to the backup")

    def revert(self, layer):
        if layer is None or not core.is_restored(layer):
            self._error("This layer is not showing a restored backup.")
            return
        base = core.base_file_path(layer)
        candidates = [l for l in core.layers_sharing_base(base) if core.is_restored(l)] if base else []
        if layer in candidates:
            candidates.remove(layer)
        candidates.insert(0, layer)
        chosen = choose_layers(
            candidates, "Revert to original data",
            "{} layers show a restored backup of\n{}\n\nTick the layers that should "
            "go back to the original data:".format(len(candidates), base),
            self.iface.mainWindow())
        if not chosen:
            return
        try:
            problems = core.revert_layers(chosen)
        except core.BackupError as e:
            self._error(str(e))
            return
        self.iface.mapCanvas().refreshAllLayers()
        self._update_ctx_actions()
        done = len(chosen) - len(problems)
        if done:
            self._msg("{} layer(s) reverted to the original data. The restored copies "
                      "were kept on disk.".format(done), Qgis.MessageLevel.Success)
        self._report_problems(problems, "reverted")

    def _report_problems(self, problems, verb):
        """Explain layers that could not be switched. Wording per outcome:
        skipped / rolled back = layer unchanged; rollback failed = broken."""
        if not problems:
            return
        what = {
            core.SKIPPED: "left unchanged",
            core.ROLLED_BACK: "switch failed, previous source put back",
            core.ROLLBACK_FAILED: "switch failed AND the previous source could not be put back",
        }
        lines = ["- {} ({}): {}".format(p.layer.name(), what.get(p.status, p.status), p.reason)
                 for p in problems]
        self._error("{} layer(s) could not be {}. See the details window.".format(len(problems), verb))
        QMessageBox.warning(self.iface.mainWindow(), TITLE,
                            "These layers could not be {}:\n\n{}".format(verb, "\n".join(lines)))
