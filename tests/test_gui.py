r"""Run with QGIS's Python, e.g.  "C:\Program Files\QGIS 4.4.0\bin\python-qgis.bat" tests/test_gui.py"""
import os, sys, tempfile
os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from qgis.core import QgsApplication, QgsProject, QgsVectorLayer, QgsLayerTreeModel, Qgis
app = QgsApplication([], True); app.initQgis()
from qgis.gui import QgsLayerTreeView, QgsMapCanvas, QgsMessageBar
from qgis.PyQt.QtWidgets import QMenu, QMainWindow, QToolBar
from qgis.PyQt.QtCore import QTimer
import layer_backup_restore as pkg
from layer_backup_restore import core, dialogs

d = tempfile.mkdtemp()
shp = os.path.join(d, "a.csv"); open(shp, "w").write("id,x,y\n1,1,1\n")
P = QgsProject.instance()
l1 = QgsVectorLayer(shp, "l1", "ogr"); l2 = QgsVectorLayer(shp, "l2", "ogr"); P.addMapLayers([l1, l2])
grp = P.layerTreeRoot().addGroup("G");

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
    def messageBar(s):
        it = s
        class B:
            def pushMessage(_, t, m, lvl, dur): it.msgs.append((lvl, m))
        return B()

iface = Iface()
plg = pkg.classFactory(iface); plg.initGui()
plg.backup(l1); print(iface.msgs[-1]); assert iface.msgs[-1][0] == Qgis.MessageLevel.Success
iface.view.setCurrentLayer(l1)
m = QMenu(); iface.view.contextMenuAboutToShow.emit(m)
def texts(menu): return [a.text() for a in menu.actions()]
print("menu:", texts(m))
sub = [a.menu() for a in m.actions() if a.menu()][0]; print("restore sub:", texts(sub))
zip_path = core.list_backups(shp)[0][1]

# Auto-accept the chooser dialog (2 layers share the file)
def accept_dialog():
    for w in app.topLevelWidgets():
        if isinstance(w, dialogs.LayerChooserDialog) and w.isVisible():
            print("dialog items:", [w.list.item(i).text() for i in range(w.list.count())]); w.accept()
QTimer.singleShot(300, accept_dialog)
plg.restore(l1, zip_path); print(iface.msgs[-1])
assert core.is_restored(l1) and core.is_restored(l2)
m2 = QMenu(); iface.view.contextMenuAboutToShow.emit(m2); print("menu after restore:", texts(m2))
sub2 = [a.menu() for a in m2.actions() if a.menu()][0]; print("checked:", [(a.text(), a.isChecked()) for a in sub2.actions()])
QTimer.singleShot(300, accept_dialog)
plg.revert(l1); print(iface.msgs[-1]); assert not core.is_restored(l1) and not core.is_restored(l2)
plg.unload()
print("GUI OK", Qgis.version())
