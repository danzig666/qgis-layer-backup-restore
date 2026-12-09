r"""Run with QGIS's Python, e.g.  "C:\Program Files\QGIS 4.4.0\bin\python-qgis.bat" tests/test_core.py"""
import os, sys, shutil, time, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from qgis.core import (QgsApplication, QgsProject, QgsVectorLayer, QgsRasterLayer, QgsVectorFileWriter,
                       QgsFeature, QgsGeometry, QgsPointXY, QgsCoordinateTransformContext, QgsSingleSymbolRenderer,
                       QgsMarkerSymbol, Qgis)
app = QgsApplication([], False); app.initQgis()
print("QGIS", Qgis.version())
from layer_backup_restore import core

d = tempfile.mkdtemp(prefix="lbr test ")  # space in path on purpose
def make(path, driver, layername, npts):
    mem = QgsVectorLayer("Point?crs=EPSG:4326&field=id:integer", layername, "memory")
    feats = []
    for i in range(npts):
        f = QgsFeature(mem.fields()); f.setAttributes([i]); f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(i, i))); feats.append(f)
    mem.dataProvider().addFeatures(feats)
    o = QgsVectorFileWriter.SaveVectorOptions(); o.driverName = driver; o.layerName = layername
    if os.path.exists(path): o.actionOnExistingFile = QgsVectorFileWriter.ActionOnExistingFile.CreateOrOverwriteLayer
    r = QgsVectorFileWriter.writeAsVectorFormatV3(mem, path, QgsCoordinateTransformContext(), o)
    assert r[0] == QgsVectorFileWriter.WriterError.NoError, r

shp = os.path.join(d, "roads.shp"); make(shp, "ESRI Shapefile", "roads", 3)
open(os.path.join(d, "roads.old.shp"), "w").write("x")   # must NOT be included
gpkg = os.path.join(d, "data.gpkg"); make(gpkg, "GPKG", "a", 2); make(gpkg, "GPKG", "b", 5)
csv = os.path.join(d, "pts.csv"); open(csv, "w").write("id,x,y\n1,1,1\n2,2,2\n")

P = QgsProject.instance()
l1 = QgsVectorLayer(shp, "roads1", "ogr"); l2 = QgsVectorLayer(shp, "roads2", "ogr")
ga = QgsVectorLayer(gpkg + "|layername=a", "ga", "ogr"); gb = QgsVectorLayer(gpkg + "|layername=b", "gb", "ogr")
cl = QgsVectorLayer("file:///" + csv.replace("\\", "/") + "?delimiter=,&xField=x&yField=y&crs=EPSG:4326", "csv", "delimitedtext")
for l in (l1, l2, ga, gb, cl): assert l.isValid(), l.name(); P.addMapLayer(l)
l1.setRenderer(QgsSingleSymbolRenderer(QgsMarkerSymbol.createSimple({"color": "255,0,0", "size": "7"})))

print("companions:", [os.path.basename(f) for f in core.companion_files(shp)])
assert not any("old" in f for f in core.companion_files(shp))

z1 = core.create_backup(l1); print("zip1", os.path.basename(z1))
# change the data after backup
l1.startEditing(); l1.deleteFeature(next(l1.getFeatures()).id()); l1.commitChanges()
assert l1.featureCount() == 2
time.sleep(1.1); z2 = core.create_backup(l1)
assert [p for _, p in core.list_backups(shp)] == [z2, z1], core.list_backups(shp)
# old-plugin-style name
shutil.copy(z1, os.path.join(d, "roads20200101T1200.zip"))
assert len(core.list_backups(shp)) == 3

share = core.layers_sharing_base(shp); assert set(share) == {l1, l2}, share
new_main, stamp, failed = core.restore_layers(share, z1, shp)
print("restored to", new_main, failed)
assert not failed and l1.featureCount() == 3 and l2.featureCount() == 3
assert core.norm_path(core.layer_file_path(l1)) == core.norm_path(new_main)
assert l1.renderer().symbol().color().red() == 255 and abs(l1.renderer().symbol().size() - 7) < 1e-6, "style lost"
assert l1.name() == "roads1"
# restore again from a restored state -> still knows the original
assert core.norm_path(core.base_file_path(l1)) == core.norm_path(shp)
assert set(core.layers_sharing_base(shp)) == {l1, l2}
core.restore_layers([l1], z2, shp); assert l1.featureCount() == 2
assert l1.customProperty(core.PROP_ORIG_SOURCE) == shp
# editing guard
l2.startEditing()
try: core.revert_layers([l2]); raise SystemExit("guard failed")
except core.BackupError as e: print("guard ok")
l2.rollBack()
assert core.revert_layers([l1, l2]) == []
assert core.norm_path(core.layer_file_path(l1)) == core.norm_path(shp) and not core.is_restored(l1)
assert l1.featureCount() == 2 and l1.renderer().symbol().size() == 7

# gpkg: both layers share, layername part preserved
zg = core.create_backup(ga); print("gpkg zip contents ok", os.path.basename(zg))
gs = core.layers_sharing_base(gpkg); assert set(gs) == {ga, gb}
core.restore_layers(gs, zg, gpkg)
print("ga src", ga.source())
assert "layername=a" in ga.source() and "restored" in ga.source() and ga.featureCount() == 2 and gb.featureCount() == 5
core.revert_layers(gs); assert core.norm_path(core.layer_file_path(gb)) == core.norm_path(gpkg)

# csv
zc = core.create_backup(cl)
core.restore_layers([cl], zc, csv); print("csv src", cl.source()); assert cl.isValid() and cl.featureCount() == 2 and "restored" in cl.source()
core.revert_layers([cl]); assert "restored" not in cl.source()

# property survives project save/load
core.restore_layers([l1], z1, shp)
pp = os.path.join(d, "p.qgz"); P.write(pp); P.clear(); P.read(pp)
L = P.mapLayersByName("roads1")[0]
assert core.is_restored(L) and L.featureCount() == 3
core.revert_layers([L]); assert L.featureCount() == 2
# subset string on shapefile and gpkg survives restore + revert
from qgis.core import QgsVectorLayerJoinInfo, QgsRasterFileWriter, QgsRasterPipe, QgsRectangle, QgsCoordinateReferenceSystem
s1 = QgsVectorLayer(shp, "sub", "ogr"); s1.setSubsetString('"id" > 0'); P.addMapLayer(s1)
s2 = QgsVectorLayer(gpkg + "|layername=b", "subg", "ogr"); s2.setSubsetString('"id" < 2'); P.addMapLayer(s2)
n1, n2 = s1.featureCount(), s2.featureCount(); print("subset counts", n1, n2)
core.restore_layers([s1], z1, shp); core.restore_layers([s2], zg, gpkg)
print("subset srcs", s1.source(), "|", s2.source())
assert s1.subsetString() == '"id" > 0' and s2.subsetString() == '"id" < 2', (s1.subsetString(), s2.subsetString())
assert "restored" in s1.source() and "restored" in s2.source() and s2.featureCount() == 2
core.revert_layers([s1, s2]); assert s1.subsetString() == '"id" > 0' and s2.subsetString() == '"id" < 2'

# join kept
L.addJoin((lambda j: (j.setJoinLayer(P.mapLayersByName("gb")[0]), j.setJoinFieldName("id"), j.setTargetFieldName("id"), j)[-1])(QgsVectorLayerJoinInfo()))
assert len(L.vectorJoins()) == 1
core.restore_layers([L], z1, shp); assert len(L.vectorJoins()) == 1, "join lost"; core.revert_layers([L])

# backup of a restored layer goes next to the original
core.restore_layers([L], z1, shp); zr = core.create_backup(L)
assert core.norm_path(os.path.dirname(zr)) == core.norm_path(d), zr
assert zr in [p for _, p in core.list_backups(shp)]
core.restore_layers([L], zr, shp); assert L.isValid() and L.featureCount() == 3; core.revert_layers([L])

# raster with aux.xml
from osgeo import gdal
tif = os.path.join(d, "dem.tif")
ds = gdal.GetDriverByName("GTiff").Create(tif, 10, 10, 1, gdal.GDT_Float32); ds.SetGeoTransform([0, 1, 0, 10, 0, -1])
ds.GetRasterBand(1).Fill(5); ds = None
open(tif + ".aux.xml", "w").write("<PAMDataset/>")
R = QgsRasterLayer(tif, "dem", "gdal"); assert R.isValid(); P.addMapLayer(R)
R.renderer().setOpacity(0.42)
print("tif companions", [os.path.basename(f) for f in core.companion_files(tif)])
assert any(f.endswith(".aux.xml") for f in core.companion_files(tif))
zt = core.create_backup(R); core.restore_layers([R], zt, tif)
assert R.isValid() and "restored" in R.source() and abs(R.renderer().opacity() - 0.42) < 1e-6, (R.source(), R.renderer().opacity())
core.revert_layers([R]); assert R.isValid() and core.norm_path(R.source()) == core.norm_path(tif)
print("ALL OK", d)
app.exitQgis()
