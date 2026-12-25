r"""Run with QGIS's Python, e.g.  "C:\Program Files\QGIS 4.4.0\bin\python-qgis.bat" tests/test_gui.py"""
import os, sys, tempfile
os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from qgis.core import QgsApplication, QgsProject, QgsVectorLayer, QgsLayerTreeModel, Qgis
app = QgsApplication([], True); app.initQgis()
from qgis.gui import QgsLayerTreeView, QgsMapCanvas, QgsMessageBar
from qgis.PyQt.QtWidgets import QMainWindow
from qgis.PyQt.QtCore import QTimer
import layer_backup_restore as pkg
from layer_backup_restore import core, dialogs

d = tempfile.mkdtemp()
shp = os.path.join(d, "a.csv"); open(shp, "w").write("id,x,y\n1,1,1\n")
P = QgsProject.instance()
l1 = QgsVectorLayer(shp, "l1", "ogr"); l2 = QgsVectorLayer(shp, "l2", "ogr"); P.addMapLayers([l1, l2])
mem = QgsVectorLayer("Point?crs=EPSG:4326", "mem", "memory"); P.addMapLayer(mem)

class Iface:
    def __init__(s):
        s.mw = QMainWindow(); s.view = QgsLayerTreeView(); s.model = QgsLayerTreeModel(P.layerTreeRoot()); s.view.setModel(s.model)
        s.bar = QgsMessageBar(); s.canvas = QgsMapCanvas(); s.msgs = []
    def mainWindow(s): return s.mw
    def layerTreeView(s): return s.view
    def activeLayer(s): return l1
    def addToolBarIcon(s, a): pass
    def removeToolBarIcon(s, a): pass
    def addPluginToMenu(s, n, a): pass
    def removePluginMenu(s, n, a): pass
    def mapCanvas(s): return s.canvas
    custom = []
    def addCustomActionForLayerType(s, a, menu, t, all_layers):
        assert isinstance(t, Qgis.LayerType) and all_layers
        if a not in s.custom: s.custom.append(a)
    def removeCustomActionForLayerType(s, a): s.custom.remove(a); return True
    def messageBar(s):
        it = s
        class B:
            def pushMessage(_, t, m, lvl, dur): it.msgs.append((lvl, m))
        return B()

iface = Iface()
plg = pkg.classFactory(iface); plg.initGui()
plg.backup(l1); print(iface.msgs[-1]); assert iface.msgs[-1][0] == Qgis.MessageLevel.Success
def texts(menu): return [a.text() for a in menu.actions()]
def ctx(layer):
    """Visible plugin entries QGIS would add to `layer`'s right-click menu."""
    iface.view.setCurrentLayer(layer)
    return [a.text() for a in iface.custom if a.isVisible()]
def restore_sub():
    plg.ctx_restore_menu.aboutToShow.emit(); return plg.ctx_restore_menu
print("memory layer:", ctx(mem)); assert ctx(mem) == []
print("menu:", ctx(l1)); assert ctx(l1) == ["Backup Layer Data (zip)", "Restore Backup"]
print("restore sub:", texts(restore_sub()))
zip_path = core.list_backups(shp)[0][1]

# Auto-accept the chooser dialog (2 layers share the file)
def accept_dialog():
    for w in app.topLevelWidgets():
        if isinstance(w, dialogs.LayerChooserDialog) and w.isVisible():
            print("dialog items:", [w.list.item(i).text() for i in range(w.list.count())]); w.accept()
QTimer.singleShot(300, accept_dialog)
plg.restore(l1, zip_path); print(iface.msgs[-1])
assert core.is_restored(l1) and core.is_restored(l2)
print("menu after restore:", ctx(l1)); assert ctx(l1)[2].startswith("Revert to Original Data")
print("checked:", [(a.text(), a.isChecked()) for a in restore_sub().actions()])
QTimer.singleShot(300, accept_dialog)
plg.revert(l1); print(iface.msgs[-1]); assert not core.is_restored(l1) and not core.is_restored(l2)
assert len(ctx(l1)) == 2

# Same-name extra file: the extras dialog appears; tick a.pdf and accept
import zipfile
from qgis.PyQt.QtWidgets import QApplication, QMessageBox
from qgis.PyQt.QtCore import Qt
open(os.path.join(d, "a.pdf"), "w").write("pdf")
seen = {}
def tick_extra():
    for w in app.topLevelWidgets():
        if isinstance(w, dialogs.FileChooserDialog) and w.isVisible():
            seen["extras"] = [w.list.item(i).text() for i in range(w.list.count())]
            w.list.item(0).setCheckState(Qt.CheckState.Checked); w.accept()
QTimer.singleShot(300, tick_extra)
plg.backup(l1)
print("extras dialog:", seen.get("extras"), iface.msgs[-1])
assert seen.get("extras") == ["a.pdf"] and iface.msgs[-1][0] == Qgis.MessageLevel.Success
with zipfile.ZipFile(iface.msgs[-1][1].split(": ", 1)[1]) as zf:
    assert "a.pdf" in zf.namelist()

# Cancelling the extras dialog cancels the backup
n_before = len(core.list_backups(shp))
def cancel_extra():
    for w in app.topLevelWidgets():
        if isinstance(w, dialogs.FileChooserDialog) and w.isVisible():
            w.reject()
QTimer.singleShot(300, cancel_extra)
plg.backup(l1); assert len(core.list_backups(shp)) == n_before

# Failed revert: original moved aside -> problem report box, layer stays restored
QTimer.singleShot(300, accept_dialog)
plg.restore(l1, zip_path)
os.rename(shp, shp + ".aside")
def close_box():
    w = QApplication.activeModalWidget()
    for w2 in [w] + app.topLevelWidgets():
        if isinstance(w2, QMessageBox) and w2.isVisible():
            seen["box"] = w2.text(); w2.accept(); return
    QTimer.singleShot(200, close_box)
QTimer.singleShot(300, accept_dialog)
QTimer.singleShot(600, close_box)
plg.revert(l1)
print("problem box:", seen.get("box"))
assert seen.get("box") and "left unchanged" in seen["box"] and "l1" in seen["box"]
assert core.is_restored(l1) and l1.isValid()
os.rename(shp + ".aside", shp)
QTimer.singleShot(300, accept_dialog)
plg.revert(l1); assert not core.is_restored(l1) and not core.is_restored(l2)

# Unsaved edits in another layer of the same file: warned about, default answer No
from qgis.core import QgsCoordinateTransformContext, QgsFeature, QgsVectorFileWriter
gpkg = os.path.join(d, "two.gpkg")
for name in ("a", "b"):
    o = QgsVectorFileWriter.SaveVectorOptions(); o.driverName = "GPKG"; o.layerName = name
    if os.path.exists(gpkg): o.actionOnExistingFile = QgsVectorFileWriter.ActionOnExistingFile.CreateOrOverwriteLayer
    r = QgsVectorFileWriter.writeAsVectorFormatV3(mem, gpkg, QgsCoordinateTransformContext(), o)
    assert r[0] == QgsVectorFileWriter.WriterError.NoError, r
ga = QgsVectorLayer(gpkg + "|layername=a", "ga", "ogr"); gb = QgsVectorLayer(gpkg + "|layername=b", "gb", "ogr"); P.addMapLayers([ga, gb])
gb.startEditing(); gb.addFeature(QgsFeature(gb.fields())); assert gb.isModified()
def answer(button):
    def click():
        w = QApplication.activeModalWidget()
        if isinstance(w, QMessageBox):
            seen["edits"] = w.text(); w.button(button).click()
    seen.pop("edits", None); QTimer.singleShot(300, click)
answer(QMessageBox.StandardButton.No); plg.backup(ga)
print("unsaved edits box:", seen.get("edits"))
assert "gb" in seen.get("edits", "") and core.list_backups(gpkg) == []
answer(QMessageBox.StandardButton.Yes); plg.backup(ga); assert len(core.list_backups(gpkg)) == 1
ga.startEditing(); ga.addFeature(QgsFeature(ga.fields())); gb.rollBack()
answer(QMessageBox.StandardButton.No); plg.backup(ga); print("unsaved edits box:", seen.get("edits"))
assert seen["edits"].startswith("'ga' has unsaved edits. They will NOT be in the backup."); ga.rollBack()

plg.unload(); assert iface.custom == []
print("GUI OK", Qgis.version())
