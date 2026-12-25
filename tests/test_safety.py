r"""Failure-safety and file-selection tests.
Run with QGIS's Python, e.g.  "C:\Program Files\QGIS 4.4.0\bin\python-qgis.bat" tests/test_safety.py"""
import ctypes
import os
import random
import shutil
import sqlite3
import sys
import tempfile
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from qgis.core import (QgsApplication, QgsCoordinateReferenceSystem, QgsCoordinateTransformContext,
                       QgsFeature, QgsGeometry, QgsPointXY, QgsProject, QgsRasterLayer, QgsRasterRange,
                       QgsVectorFileWriter, QgsVectorLayer, Qgis)

app = QgsApplication([], False)
app.initQgis()
print("QGIS", Qgis.version())
from layer_backup_restore import core  # noqa: E402

P = QgsProject.instance()
ROOT = tempfile.mkdtemp(prefix="lbr safety ")


def fresh_dir(name):
    d = os.path.join(ROOT, name)
    os.makedirs(d)
    return d


def write(path, driver, layername, npts, geom="Point?crs=EPSG:4326&"):
    mem = QgsVectorLayer(geom + "field=id:integer", layername, "memory")
    feats = []
    for i in range(npts):
        f = QgsFeature(mem.fields())
        f.setAttributes([i])
        if geom:
            f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(i, i)))
        feats.append(f)
    mem.dataProvider().addFeatures(feats)
    o = QgsVectorFileWriter.SaveVectorOptions()
    o.driverName = driver
    o.layerName = layername
    if os.path.exists(path):
        o.actionOnExistingFile = QgsVectorFileWriter.ActionOnExistingFile.CreateOrOverwriteLayer
    r = QgsVectorFileWriter.writeAsVectorFormatV3(mem, path, QgsCoordinateTransformContext(), o)
    assert r[0] == QgsVectorFileWriter.WriterError.NoError, r


def add(layer):
    assert layer.isValid(), layer.name()
    P.addMapLayer(layer)
    return layer


def names(paths):
    return sorted(os.path.basename(p) for p in paths)


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print("  ok:", msg)


# ----------------------------------------------------------------------------
print("1. revert with the original missing keeps the layer restored and valid")
d = fresh_dir("missing")
gj = os.path.join(d, "pts.geojson")
write(gj, "GeoJSON", "pts", 3)
L = add(QgsVectorLayer(gj, "pts", "ogr"))
z = core.create_backup(L)
_, _, probs = core.restore_layers([L], z, gj)
check(probs == [] and core.is_restored(L), "restored")
restored_src = L.source()
os.rename(gj, gj + ".aside")
probs = core.revert_layers([L])
check(len(probs) == 1 and probs[0].status == core.SKIPPED, "revert reported as skipped: %s" % (probs[0].reason,))
check(L.isValid() and L.source() == restored_src, "layer still valid on the restored copy")
check(core.is_restored(L), "revert bookkeeping kept")
os.rename(gj + ".aside", gj)
check(core.revert_layers([L]) == [] and not core.is_restored(L) and L.featureCount() == 3,
      "revert works once the original is back")

# ----------------------------------------------------------------------------
print("2. revert with the original locked by another program")
if os.name != "nt":
    print("  skipped: needs Windows exclusive file locks")
else:
    GENERIC_READ, OPEN_EXISTING = 0x80000000, 3
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = ctypes.c_void_p
    d = fresh_dir("locked")
    shp = os.path.join(d, "roads.shp")
    write(shp, "ESRI Shapefile", "roads", 2)
    L = add(QgsVectorLayer(shp, "roads_locked", "ogr"))
    z = core.create_backup(L)
    core.restore_layers([L], z, shp)
    restored_src = L.source()
    handles = []
    for ext in (".shp", ".dbf", ".shx"):
        h = k32.CreateFileW(os.path.splitext(shp)[0] + ext, GENERIC_READ, 0, None, OPEN_EXISTING, 0, None)
        handles.append(h)
    locked = all(h not in (None, ctypes.c_void_p(-1).value) for h in handles)
    print("  exclusive lock acquired:", locked)
    probs = core.revert_layers([L])
    for h in handles:
        if h not in (None, ctypes.c_void_p(-1).value):
            k32.CloseHandle(ctypes.c_void_p(h))
    if locked:
        check(len(probs) == 1 and probs[0].status == core.SKIPPED, "locked original -> skipped: %s" % probs[0].reason)
        check(L.isValid() and L.source() == restored_src and core.is_restored(L), "layer untouched and revertible")
    check(core.revert_layers([L]) == [] and not core.is_restored(L), "revert works after the lock is released")

# ----------------------------------------------------------------------------
print("3. two layers of one GeoPackage, one table absent")
d = fresh_dir("gpkg")
gp = os.path.join(d, "data.gpkg")
write(gp, "GPKG", "a", 2)
A = add(QgsVectorLayer(gp + "|layername=a", "A", "ogr"))
z_only_a = core.create_backup(A)          # backup has no table b yet
write(gp, "GPKG", "b", 4)
B = add(QgsVectorLayer(gp + "|layername=b", "B", "ogr"))
b_src = B.source()
_, _, probs = core.restore_layers([A, B], z_only_a, gp)
check([p.layer for p in probs] == [B] and probs[0].status == core.SKIPPED, "B (table missing in backup) skipped")
check(core.is_restored(A) and "restored" in A.source() and A.featureCount() == 2, "A switched")
check(not core.is_restored(B) and B.source() == b_src and B.isValid() and B.featureCount() == 4,
      "B untouched, no restore bookkeeping")

# revert where the ORIGINAL lacks a table that the restored copy has
z_both = core.create_backup(B)
core.restore_layers([A, B], z_both, gp)
check(core.is_restored(A) and core.is_restored(B), "both on backup with a and b")
con = sqlite3.connect(gp)
con.execute("DROP TABLE b")
con.execute("DELETE FROM gpkg_contents WHERE table_name='b'")
con.execute("DELETE FROM gpkg_geometry_columns WHERE table_name='b'")
con.commit()
con.close()
b_restored_src = B.source()
probs = core.revert_layers([A, B])
check([p.layer for p in probs] == [B], "B could not revert (table gone from original)")
check(not core.is_restored(A) and "restored" not in A.source() and A.isValid(), "A reverted")
check(core.is_restored(B) and B.isValid() and B.source() == b_restored_src and B.featureCount() == 4,
      "B stays on its working restored copy and stays revertible")

# a restore that switches nothing leaves no extracted folder behind
before = set(os.listdir(os.path.join(d, "restored")))
_, _, probs = core.restore_layers([B], z_only_a, gp)
check(len(probs) == 1 and set(os.listdir(os.path.join(d, "restored"))) == before,
      "unused extraction cleaned up")

# ----------------------------------------------------------------------------
print("4. same-stem files of other formats are not backed up silently")
d = fresh_dir("stems")
shp = os.path.join(d, "roads.shp")
write(shp, "ESRI Shapefile", "roads", 2)
write(os.path.join(d, "roads.gpkg"), "GPKG", "roads", 5)
for extra in ("roads.pdf", "roads.shp.notes", "roads.qml", "roads.shp.xml", "roads.old.shp"):
    open(os.path.join(d, extra), "w").write("x")
files, extras = core.backup_candidates(shp)
print("  files:", names(files), "\n  extras:", names(extras))
check(names(files) == ["roads.cpg", "roads.dbf", "roads.prj", "roads.qml", "roads.shp", "roads.shp.xml", "roads.shx"],
      "only shapefile parts + its QGIS style + metadata")
check(names(extras) == ["roads.gpkg", "roads.old.shp", "roads.pdf", "roads.shp.notes"], "others offered as extras")
S = add(QgsVectorLayer(shp, "roads_s", "ogr"))
G = add(QgsVectorLayer(os.path.join(d, "roads.gpkg") + "|layername=roads", "roads_g", "ogr"))
zs = core.create_backup(S)
zg = core.create_backup(G)
with zipfile.ZipFile(zs) as zf:
    check("roads.pdf" not in zf.namelist() and "roads.gpkg" not in zf.namelist(), "shp zip has no pdf/gpkg")
check(os.path.basename(zs).startswith("roads.shp_") and os.path.basename(zg).startswith("roads.gpkg_"),
      "zip names carry the data file extension")
check([p for _, p in core.list_backups(shp)] == [zs] and [p for _, p in core.list_backups(G.source().split("|")[0])] == [zg],
      "shp and gpkg backups are listed separately")
zx = core.create_backup(S, extra_files=[os.path.join(d, "roads.pdf")])
with zipfile.ZipFile(zx) as zf:
    check("roads.pdf" in zf.namelist(), "an extra is included when the user ticks it")

# ----------------------------------------------------------------------------
print("5. ordering: same second, counters 2 and 10, shuffled directory listing")
d = fresh_dir("order")
shp = os.path.join(d, "t.shp")
write(shp, "ESRI Shapefile", "t", 1)
zb = core.create_backup(add(QgsVectorLayer(shp, "t", "ogr")))
stamp = core.parse_backup_name(os.path.basename(zb), "t.shp")[0].strftime(core.STAMP_FORMAT)
for n in (2, 10, 3):
    shutil.copy(zb, os.path.join(d, "t.shp_{}_{}.zip".format(stamp, n)))
shutil.copy(zb, os.path.join(d, "t_20200101T1200.zip"))       # legacy name, holds t.shp
real_listdir = os.listdir
for seed in range(5):
    random.seed(seed)
    os.listdir = lambda p: random.sample(real_listdir(p), len(real_listdir(p)))
    order = [os.path.basename(p) for _, p in core.list_backups(shp)]
    os.listdir = real_listdir
    assert order == ["t.shp_{}_10.zip".format(stamp), "t.shp_{}_3.zip".format(stamp),
                     "t.shp_{}_2.zip".format(stamp), os.path.basename(zb), "t_20200101T1200.zip"], order
check(True, "newest first, counter 10 > 3 > 2 > none, stable under shuffling")

# legacy zip WITHOUT a manifest (old 'Backup layer' plugin): listed only for
# the data file it really contains
d2 = fresh_dir("legacy")
open(os.path.join(d2, "roads.shp"), "w").write("x")
open(os.path.join(d2, "roads.gpkg"), "w").write("x")
with zipfile.ZipFile(os.path.join(d2, "roads20200101T1200.zip"), "w") as zf:
    zf.writestr("roads.shp", "x")
    zf.writestr("roads.dbf", "x")
check(len(core.list_backups(os.path.join(d2, "roads.shp"))) == 1, "manifest-less legacy zip listed for roads.shp")
check(core.list_backups(os.path.join(d2, "roads.gpkg")) == [], "...and not for roads.gpkg")

# ----------------------------------------------------------------------------
print("6. GeoPackage backup is a consistent snapshot (data still in -wal)")
d = fresh_dir("wal")
gp = os.path.join(d, "w.gpkg")
write(gp, "GPKG", "w", 1, geom="None?")          # attribute table: no spatial triggers
con = sqlite3.connect(gp)
con.execute("PRAGMA journal_mode=WAL")
con.execute("PRAGMA wal_autocheckpoint=0")
con.execute("INSERT INTO w (fid, id) VALUES (100, 100)")
con.commit()                                           # committed, but only in w.gpkg-wal
check(os.path.exists(gp + "-wal") and os.path.getsize(gp + "-wal") > 0, "row sits in the -wal file")
W = add(QgsVectorLayer(gp + "|layername=w", "W", "ogr"))
zw = core.create_backup(W)
con.close()
with zipfile.ZipFile(zw) as zf:
    check(not any(n.endswith(("-wal", "-shm")) for n in zf.namelist()), "no -wal/-shm in the zip")
_, _, probs = core.restore_layers([W], zw, gp)
check(probs == [] and W.featureCount() == 2, "restored copy contains the WAL-only row")

# ----------------------------------------------------------------------------
print("7. live switch fails after a good probe -> previous source is put back")
d = fresh_dir("rollback")
shp = os.path.join(d, "r.shp")
write(shp, "ESRI Shapefile", "r", 2)
R = add(QgsVectorLayer(shp, "r", "ogr"))
zr = core.create_backup(R)
real_set = core.set_layer_source
calls = []


def flaky_set(layer, source, provider):
    calls.append(source)
    if len(calls) == 1:   # the switch to the backup: simulate the file vanishing mid-switch
        return real_set(layer, os.path.join(d, "vanished.shp"), provider)
    return real_set(layer, source, provider)


core.set_layer_source = flaky_set
_, _, probs = core.restore_layers([R], zr, shp)
core.set_layer_source = real_set
check(len(probs) == 1 and probs[0].status == core.ROLLED_BACK, "reported as rolled back")
check(R.isValid() and R.source() == shp and not core.is_restored(R) and R.featureCount() == 2,
      "layer back on its original source, no restore bookkeeping")

# ----------------------------------------------------------------------------
print("8. a CRS or nodata values set by the user survive restore and revert")
d = fresh_dir("overrides")
gj = os.path.join(d, "c.geojson")
write(gj, "GeoJSON", "c", 2)
C = add(QgsVectorLayer(gj, "c", "ogr"))
C.setCrs(QgsCoordinateReferenceSystem("EPSG:23700"))
zc = core.create_backup(C)
check(core.restore_layers([C], zc, gj)[2] == [] and C.crs().authid() == "EPSG:23700", "vector CRS kept by restore")
check(core.revert_layers([C]) == [] and C.crs().authid() == "EPSG:23700", "vector CRS kept by revert")
asc = os.path.join(d, "dem.asc")
with open(asc, "w") as f:
    f.write("ncols 2\nnrows 2\nxllcorner 0\nyllcorner 0\ncellsize 1\nNODATA_value -9\n1 2\n3 -9\n")
D = add(QgsRasterLayer(asc, "dem", "gdal"))
D.setCrs(QgsCoordinateReferenceSystem("EPSG:23700"))
D.dataProvider().setUserNoDataValue(1, [QgsRasterRange(2, 3)])
D.dataProvider().setUseSourceNoDataValue(1, False)


def raster_state():
    p = D.dataProvider()
    return D.crs().authid(), [(r.min(), r.max()) for r in p.userNoDataValues(1)], p.useSourceNoDataValue(1)


wanted = ("EPSG:23700", [(2.0, 3.0)], False)
check(raster_state() == wanted, "raster set up")
zd = core.create_backup(D)
check(core.restore_layers([D], zd, asc)[2] == [] and raster_state() == wanted, "raster settings kept by restore")
check(core.revert_layers([D]) == [] and raster_state() == wanted, "raster settings kept by revert")

# ----------------------------------------------------------------------------
print("9. a GeoPackage locked by another program does not freeze the backup")
d = fresh_dir("busy")
gp = os.path.join(d, "busy.gpkg")
write(gp, "GPKG", "busy", 1)
Y = add(QgsVectorLayer(gp + "|layername=busy", "busy", "ogr"))
con = sqlite3.connect(gp, isolation_level=None)
con.execute("PRAGMA journal_mode=DELETE")
con.execute("BEGIN EXCLUSIVE")
core.LOCK_TIMEOUT = 1
try:
    core.create_backup(Y)
    message = ""
except core.BackupError as e:
    message = str(e)
con.execute("ROLLBACK")
con.close()
check("locked by another program" in message, "reported: %s" % message)
check(names(os.listdir(d)) == ["busy.gpkg"], "no partial zip or temp folder left")
check(os.path.exists(core.create_backup(Y)), "backup works once the lock is released")

# ----------------------------------------------------------------------------
print("10. file dates before 1980, folder without write access, damaged zip")
d = fresh_dir("misc")
gj = os.path.join(d, "m.geojson")
write(gj, "GeoJSON", "m", 2)
os.utime(gj, (0, 0))
M = add(QgsVectorLayer(gj, "m", "ogr"))
zm = core.create_backup(M)
check(os.path.exists(zm), "file dated 1970 backed up")
real_mkdtemp = tempfile.mkdtemp


def denied(*args, **kwargs):
    raise PermissionError(13, "Permission denied")


tempfile.mkdtemp = denied
try:
    core.create_backup(M)
    message = ""
except core.BackupError as e:
    message = str(e)
tempfile.mkdtemp = real_mkdtemp
check("Permission denied" in message, "no write access is reported as a backup error")
with zipfile.ZipFile(zm) as zf:
    info = zf.getinfo("m.geojson")
with open(zm, "r+b") as f:
    f.seek(info.header_offset + 30 + len(info.filename) + 5)
    f.write(b"\xff" * 8)
try:
    core.restore_layers([M], zm, gj)
    message = ""
except core.BackupError as e:
    message = str(e)
check("Could not extract" in message, "damaged zip reported")
check(os.listdir(os.path.join(d, "restored")) == [], "no partly extracted folder left")
check(M.isValid() and not core.is_restored(M), "layer untouched")

# ----------------------------------------------------------------------------
print("11. revert after the project folder was moved or copied")
d = fresh_dir("project")
gp = os.path.join(d, "data", "m.gpkg")
os.makedirs(os.path.dirname(gp))
write(gp, "GPKG", "m", 2)
write(gp, "GPKG", "n", 3)
csv = os.path.join(d, "data", "t.csv")
with open(csv, "w") as f:
    f.write("id,x,y\n1,1,1\n2,2,2\n")
P.clear()
G = add(QgsVectorLayer(gp + "|layername=n", "G", "ogr"))
G.setSubsetString('"id" > 0')
T = add(QgsVectorLayer("file:///" + csv.replace("\\", "/").lstrip("/") + "?delimiter=,&xField=x&yField=y&crs=EPSG:4326",
                       "T", "delimitedtext"))
P.setFileName(os.path.join(d, "p.qgz"))
zips = {"G": core.create_backup(G), "T": core.create_backup(T)}
check(core.restore_layers([G], zips["G"], gp)[2] == [] and core.restore_layers([T], zips["T"], csv)[2] == [], "restored")
check(P.write(), "project saved")
P.clear()
G = T = None


def reopen(folder):
    P.clear()
    check(P.read(os.path.join(folder, "p.qgz")), "project opened in " + os.path.basename(folder))
    return P.mapLayersByName("G")[0], P.mapLayersByName("T")[0]


copy = os.path.join(ROOT, "copied")
shutil.copytree(d, copy)
G, T = reopen(copy)                                    # the old original still exists
check(core.revert_layers([G, T]) == [], "both reverted in the copied folder")
for lyr, name, count in ((G, "m.gpkg", 2), (T, "t.csv", 2)):
    check(core.norm_path(core.layer_file_path(lyr)) == core.norm_path(os.path.join(copy, "data", name))
          and lyr.featureCount() == count, name + " of the copy, not of the old folder")
P.clear()
G = T = None
moved = os.path.join(ROOT, "moved")
shutil.move(d, moved)
G, T = reopen(moved)
check(core.is_restored(G) and G.isValid(), "layer still shows the restored copy")
check(core.norm_path(core.base_file_path(G)) == core.norm_path(os.path.join(moved, "data", "m.gpkg")), "original found")
check(core.norm_path(core.restored_zip(G)) == core.norm_path(os.path.join(moved, "data", os.path.basename(zips["G"]))),
      "the backup shown now is recognized in the new folder")
check(core.layers_sharing_base(core.base_file_path(G)) == [G], "layers sharing the file found")
check(core.revert_layers([G, T]) == [], "both reverted in the moved folder")
check(G.featureCount() == 2 and "layername=n" in G.source() and G.subsetString() == '"id" > 0', "same table and filter")
check(T.featureCount() == 2 and "restored" not in T.source() and not core.is_restored(T), "text layer reverted")
P.clear()
G = T = None

# ----------------------------------------------------------------------------
print("12. a filter changed on the restored copy is kept by revert")
d = fresh_dir("filter")
gp = os.path.join(d, "f.gpkg")
write(gp, "GPKG", "f", 5)
F = add(QgsVectorLayer(gp + "|layername=f", "F", "ogr"))
F.setSubsetString('"id" > 0')
zf_ = core.create_backup(F)
for new_filter, count in (('"id" > 2', 2), ("", 5)):
    core.restore_layers([F], zf_, gp)
    F.setSubsetString(new_filter)
    check(core.revert_layers([F]) == [] and F.subsetString() == new_filter and F.featureCount() == count,
          "filter after revert: %r" % new_filter)
core.restore_layers([F], zf_, gp)
restored = core.layer_file_path(F)
con = sqlite3.connect(restored)
con.execute("ALTER TABLE f ADD COLUMN extra INTEGER")
con.commit()
con.close()
F.reload()
check(F.setSubsetString('"extra" IS NULL'), "filter on a field the original does not have")
probs = core.revert_layers([F])
check(len(probs) == 1 and probs[0].status == core.ROLLED_BACK and "filter" in probs[0].reason, "reported: %s" % probs[0].reason)
check(F.isValid() and core.is_restored(F) and core.layer_file_path(F) == restored and F.subsetString() == '"extra" IS NULL',
      "layer stays on the restored copy with its filter")
F.setSubsetString("")
check(core.revert_layers([F]) == [] and F.featureCount() == 5, "revert works without that filter")
F.setSubsetString('"id" > 1')
core.restore_layers([F], zf_, gp)
core.set_layer_source(F, os.path.join(d, "deleted", "f.gpkg") + "|layername=f", "ogr")
check(not F.isValid() and core.revert_layers([F]) == [] and F.subsetString() == '"id" > 1',
      "a layer whose restored copy is gone gets its original filter back")

# ----------------------------------------------------------------------------
print("13. unsaved edits of every layer in the same file are found")
write(gp, "GPKG", "g", 2)
F2 = add(QgsVectorLayer(gp + "|layername=g", "F2", "ogr"))
other = add(QgsVectorLayer("Point?crs=EPSG:4326&field=id:integer", "mem", "memory"))
check(core.unsaved_layers(F) == [], "none at first")
for lyr in (F2, other):
    lyr.startEditing()
check(core.unsaved_layers(F) == [], "edit mode alone is not an unsaved edit")
for lyr in (F2, other):
    lyr.addFeature(QgsFeature(lyr.fields()))
check(core.unsaved_layers(F) == [F2] and core.unsaved_layers(other) == [], "the other table is reported")
F2.rollBack()
other.rollBack()

print("ALL SAFETY OK", ROOT)
app.exitQgis()
