# -*- coding: utf-8 -*-
"""
Layer Backup & Restore - core logic (no GUI).

Everything that touches files, zip archives and layer data sources lives here,
so the GUI code in plugin.py stays thin.
"""
import datetime
import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
import zipfile
from collections import namedtuple
from urllib.parse import quote

from qgis.core import (
    QgsDataProvider,
    QgsProject,
    QgsRasterLayer,
    QgsVectorLayer,
    QgsProviderRegistry,
)

try:
    import zlib  # noqa: F401  (only checks availability)
    ZIP_COMPRESSION = zipfile.ZIP_DEFLATED
except ImportError:  # pragma: no cover
    ZIP_COMPRESSION = zipfile.ZIP_STORED

MANIFEST_NAME = "_layer_backup_restore.json"
RESTORED_DIR = "restored"
STAMP_FORMAT = "%Y%m%dT%H%M%S"
LOCK_TIMEOUT = 10  # seconds to wait for a GeoPackage/SQLite file locked by another program

# Custom layer properties (saved in the project file)
PROP_ORIG_SOURCE = "layer_backup_restore/original_source"
PROP_ORIG_PROVIDER = "layer_backup_restore/original_provider"
PROP_RESTORED_ZIP = "layer_backup_restore/restored_zip"
PROP_RESTORED_STAMP = "layer_backup_restore/restored_stamp"


class BackupError(Exception):
    """Raised with a user-readable message."""


# --------------------------------------------------------------------------
# Data source helpers
# --------------------------------------------------------------------------

def norm_path(path):
    """Normalized absolute path, suitable for comparing two paths."""
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


def decode_source(provider, source):
    """Decode a layer source with the provider registry (may return {})."""
    try:
        return dict(QgsProviderRegistry.instance().decodeUri(provider, source) or {})
    except Exception:
        return {}


def file_path_of(provider, source):
    """Return the data file path of a source, or None if it is not file based."""
    parts = decode_source(provider, source)
    path = parts.get("path") or parts.get("dbname") or ""
    if path and os.path.isfile(path):
        return path
    return None


def layer_file_path(layer):
    """The data file the layer currently reads from, or None."""
    if layer is None:
        return None
    if not isinstance(layer, (QgsVectorLayer, QgsRasterLayer)):
        return None
    return file_path_of(layer.providerType(), layer.source())


def _stored_path(source, provider):
    parts = decode_source(provider, source)
    return parts.get("path") or parts.get("dbname") or ""


def moved_folder(layer):
    """(old folder, new folder) of the original data if the project folder was
    moved or copied after the restore, else None. The original source is stored
    with an absolute path, but the restored copy, whose path QGIS keeps up to
    date, is always in <folder of the original>/restored/<name>_<stamp>/."""
    old_path = _stored_path(layer.customProperty(PROP_ORIG_SOURCE) or "",
                            layer.customProperty(PROP_ORIG_PROVIDER) or layer.providerType())
    current = _stored_path(layer.source(), layer.providerType())
    if not old_path or not current:
        return None
    # the stored path may come from another operating system
    old_folder, _, name = old_path.replace("\\", "/").rpartition("/")
    restored_dir, copy_dir = os.path.split(os.path.dirname(current))
    if (os.path.basename(restored_dir).lower() != RESTORED_DIR
            or not copy_dir.lower().startswith(os.path.splitext(name)[0].lower() + "_")):
        return None
    folder = os.path.dirname(restored_dir)
    if norm_path(folder) == norm_path(old_folder) or not os.path.isfile(os.path.join(folder, name)):
        return None
    return old_folder, folder


def original_source(layer):
    """(source, provider) the layer had before any restore by this plugin."""
    src = layer.customProperty(PROP_ORIG_SOURCE)
    if not src:
        return layer.source(), layer.providerType()
    prov = layer.customProperty(PROP_ORIG_PROVIDER) or layer.providerType()
    moved = moved_folder(layer)
    if moved:
        old_path = _stored_path(src, prov)
        name = old_path.replace("\\", "/").rpartition("/")[2]
        sep = "\\" if "\\" in moved[1] else "/"
        try:
            src = replace_path_in_source(prov, src, old_path, moved[1] + sep + name)
        except BackupError:
            pass
    return src, prov


def restored_zip(layer):
    """The backup the layer shows now (in its new place if the folder was moved)."""
    path = layer.customProperty(PROP_RESTORED_ZIP)
    moved = moved_folder(layer) if path else None
    if moved:
        folder, _, name = path.replace("\\", "/").rpartition("/")
        if norm_path(folder) == norm_path(moved[0]):
            return os.path.join(moved[1], name)
    return path


def base_file_path(layer):
    """The *original* data file of a layer (even when it now shows a restored copy)."""
    if layer is None:
        return None
    src, prov = original_source(layer)
    path = file_path_of(prov, src)
    if path:
        return path
    # The original may have been moved/deleted; still return the decoded path
    # so backups next to it can be listed if they exist.
    parts = decode_source(prov, src)
    return parts.get("path") or parts.get("dbname") or None


def is_restored(layer):
    return bool(layer is not None and layer.customProperty(PROP_ORIG_SOURCE))


def replace_path_in_source(provider, source, old_path, new_path):
    """Build a new source string identical to `source` but reading `new_path`."""
    parts = decode_source(provider, source)
    if parts.get("path"):
        parts["path"] = new_path
        try:
            new_src = QgsProviderRegistry.instance().encodeUri(provider, parts)
        except Exception:
            new_src = ""
        if new_src:
            return new_src
    # Fallback: textual replacement of every spelling of the old path
    candidates = {
        old_path,
        old_path.replace("\\", "/"),
        quote(old_path.replace("\\", "/"), safe="/:"),
    }
    new_fwd = new_path.replace("\\", "/")
    for cand in sorted(candidates, key=len, reverse=True):
        if cand in source:
            repl = new_path if cand == old_path else (
                quote(new_fwd, safe="/:") if "%" in cand else new_fwd)
            return source.replace(cand, repl)
    raise BackupError("Could not rewrite the data source:\n{}".format(source))


def user_overrides(layer):
    """Settings of the user that setDataSource() resets to what the file says:
    (CRS or None if it is the one of the file,
    [(band, use source nodata, nodata ranges)] of a raster)."""
    provider = layer.dataProvider()
    crs = layer.crs()
    if not crs.isValid() or (provider is not None and provider.crs() == crs):
        crs = None
    nodata = []
    if isinstance(layer, QgsRasterLayer) and provider is not None:
        nodata = [(band, provider.useSourceNoDataValue(band), provider.userNoDataValues(band))
                  for band in range(1, provider.bandCount() + 1)]
    return crs, nodata


def apply_overrides(layer, overrides):
    crs, nodata = overrides
    if crs is not None:
        layer.setCrs(crs)
    provider = layer.dataProvider()
    for band, use_source, ranges in nodata:
        if band <= provider.bandCount():
            provider.setUseSourceNoDataValue(band, use_source)
            provider.setUserNoDataValue(band, ranges)


def set_layer_source(layer, source, provider):
    """Change the data source but keep name, style, labels, joins, tree position."""
    options = QgsDataProvider.ProviderOptions()
    options.transformContext = QgsProject.instance().transformContext()
    layer.setDataSource(source, layer.name(), provider, options, False)
    layer.triggerRepaint()
    return layer.isValid()


def probe_source(layer, source, provider):
    """Open `source` in a throwaway layer of the same kind as `layer`.
    Returns (ok, reason). The real layer is not touched."""
    path = file_path_of(provider, source)
    if path is None:
        parts = decode_source(provider, source)
        missing = parts.get("path") or parts.get("dbname")
        if missing:
            return False, "file not found: {}".format(missing)
    ctx = QgsProject.instance().transformContext()
    try:
        if isinstance(layer, QgsRasterLayer):
            opts = QgsRasterLayer.LayerOptions(False, ctx)
            probe = QgsRasterLayer(source, "probe", provider, opts)
        else:
            opts = QgsVectorLayer.LayerOptions(ctx)
            opts.loadDefaultStyle = False
            probe = QgsVectorLayer(source, "probe", provider, opts)
        ok = probe.isValid()
        reason = "" if ok else (probe.error().summary() or "the data source could not be opened")
        del probe
    except Exception as e:  # pragma: no cover
        ok, reason = False, str(e)
    return ok, reason


# Outcome of switching one layer's data source
SWITCHED, SKIPPED, ROLLED_BACK, ROLLBACK_FAILED = "switched", "skipped", "rolled back", "rollback failed"
SwitchResult = namedtuple("SwitchResult", "layer status reason")


def apply_filter(layer, subset, old_fields):
    """Set the filter the layer had before its source was changed.
    Returns False if it does not work with the new data."""
    if layer.subsetString() == subset:
        return True
    # SQLite takes an unknown "field" for a text, so a GeoPackage would accept the filter
    for name in set(old_fields) - set(layer.dataProvider().fields().names()):
        if re.search(r"(?<!\w){}(?!\w)".format(re.escape(name)), subset, re.IGNORECASE):
            return False
    return layer.setSubsetString(subset)


def switch_source(layer, source, provider):
    """Point `layer` at `source` only if that source opens; if the live switch
    still fails, put the previous source back. The layer keeps the filter it has
    now, which may differ from the one in `source`. Returns a SwitchResult."""
    ok, reason = probe_source(layer, source, provider)
    if not ok:
        return SwitchResult(layer, SKIPPED, reason)
    old_src, old_prov = layer.source(), layer.providerType()
    overrides = user_overrides(layer)
    # a broken layer does not know its filter: it gets the one in `source`
    keep_filter = isinstance(layer, QgsVectorLayer) and layer.isValid()
    subset = layer.subsetString() if keep_filter else ""
    old_fields = layer.dataProvider().fields().names() if keep_filter else []
    if set_layer_source(layer, source, provider):
        if not keep_filter or apply_filter(layer, subset, old_fields):
            apply_overrides(layer, overrides)
            return SwitchResult(layer, SWITCHED, "")
        reason = "the layer's current filter does not work with this data: {}".format(subset)
    else:
        reason = layer.error().summary() or "the layer was invalid after switching"
    if set_layer_source(layer, old_src, old_prov):
        apply_overrides(layer, overrides)
    return SwitchResult(layer, ROLLED_BACK if layer.isValid() else ROLLBACK_FAILED, reason)


# --------------------------------------------------------------------------
# Backup
# --------------------------------------------------------------------------

# Files that belong to a dataset, by the extension of its main file.
# STEM sidecars share the stem (roads.shp -> roads.dbf); NAME sidecars append
# to the full file name (dem.tif -> dem.tif.aux.xml, data.gpkg -> data.gpkg-wal).
_WORLD = {".wld", ".prj"}
STEM_SIDECARS = {
    ".shp": {".shp", ".shx", ".dbf", ".prj", ".cpg", ".sbn", ".sbx", ".fbn", ".fbx",
             ".ain", ".aih", ".ixs", ".mxs", ".atx", ".qix", ".qpj"},
    ".tif": {".tfw", ".tifw", ".aux", ".rrd", ".ovr"} | _WORLD,
    ".tiff": {".tfw", ".tiffw", ".aux", ".rrd", ".ovr"} | _WORLD,
    ".img": {".ige", ".rrd", ".rde", ".aux"}, ".vrt": {".ovr"},
    ".jpg": {".jgw", ".jpgw"} | _WORLD, ".jpeg": {".jgw"} | _WORLD,
    ".png": {".pgw", ".pngw"} | _WORLD, ".jp2": {".j2w"} | _WORLD,
    ".gif": {".gfw"} | _WORLD, ".bmp": {".bpw"} | _WORLD, ".asc": {".prj"},
    ".csv": {".csvt", ".prj"}, ".txt": {".prj"},
    ".gml": {".xsd", ".gfs"}, ".tab": {".dat", ".map", ".id", ".ind"},
    ".mif": {".mid"}, ".geojson": {".prj"}, ".json": {".prj"},
}
COMMON_STEM_SIDECARS = {".qml", ".qmd"}          # QGIS style / metadata files
NAME_SIDECARS = {".aux.xml", ".xml", ".ovr", ".msk", ".aux"}
SQLITE_EXTS = {".gpkg", ".sqlite", ".db", ".spatialite", ".sqlite3"}
SQLITE_SIDECARS = {"-wal", "-shm", "-journal"}


def backup_candidates(main_path):
    """(files, extras): the dataset's own files, and other files in the folder
    that merely share its name (roads.pdf, roads.gpkg, roads.shp.notes...).
    Extras are only backed up when the user ticks them."""
    folder, main_name = os.path.split(main_path)
    stem, ext = os.path.splitext(main_name)
    stem_l, ext_l, main_l = stem.lower(), ext.lower(), main_name.lower()
    stem_ok = STEM_SIDECARS.get(ext_l, set()) | COMMON_STEM_SIDECARS | {ext_l}
    name_ok = set(NAME_SIDECARS) | (SQLITE_SIDECARS if ext_l in SQLITE_EXTS else set())
    files, extras = [], []
    for name in sorted(os.listdir(folder), key=str.lower):
        full = os.path.join(folder, name)
        if not os.path.isfile(full):
            continue
        low = name.lower()
        if low.endswith(".zip") and parse_backup_name(name):
            continue  # never put backups into a backup
        if low == main_l:
            files.append(full)
        elif low.startswith(main_l) and low[len(main_l):] in name_ok:
            files.append(full)
        elif os.path.splitext(low)[0] == stem_l and os.path.splitext(low)[1] in stem_ok:
            files.append(full)
        elif os.path.splitext(low)[0] == stem_l or low.startswith(stem_l + "."):
            extras.append(full)
    return files, extras


def companion_files(main_path):
    """The dataset's own files (see backup_candidates)."""
    return backup_candidates(main_path)[0]


def backup_zip_name(main_path, when=None, counter=None):
    """<folder>/<main file name>_<stamp>[_n].zip, e.g. roads.shp_20261214T120000.zip.
    The full file name keeps roads.shp and roads.gpkg backups apart."""
    when = when or datetime.datetime.now()
    folder, main_name = os.path.split(main_path)
    suffix = "_{}".format(counter) if counter else ""
    return os.path.join(folder, "{}_{}{}.zip".format(main_name, when.strftime(STAMP_FORMAT), suffix))


def _sqlite_snapshot(src_path, dst_path):
    """Consistent copy of a SQLite/GeoPackage file, including data that is
    still only in its -wal file. Returns False if it is not SQLite."""
    deadline = time.monotonic() + LOCK_TIMEOUT

    def check_lock(status, _remaining, _total):
        # backup() itself would retry forever while the file is locked
        if status in (5, 6) and time.monotonic() > deadline:  # SQLITE_BUSY, SQLITE_LOCKED
            raise BackupError("{} is locked by another program. Try again later.".format(src_path))

    uri = "file:{}?mode=ro".format(quote(src_path.replace("\\", "/"), safe="/:"))
    for connect in (lambda: sqlite3.connect(uri, uri=True), lambda: sqlite3.connect(src_path)):
        try:
            src = connect()
        except sqlite3.Error:
            continue
        try:
            dst = sqlite3.connect(dst_path)
            try:
                src.backup(dst, progress=check_lock)
            finally:
                dst.close()
            return True
        except sqlite3.Error:
            if os.path.exists(dst_path):
                os.remove(dst_path)
        finally:
            src.close()
    return False


def create_backup(layer, extra_files=()):
    """Zip the layer's data files next to the original. Returns the zip path.
    `extra_files` are same-name files the user chose to include as well."""
    main_path = layer_file_path(layer)
    if not main_path:
        raise BackupError("'{}' is not a file based layer.".format(layer.name()))
    files = companion_files(main_path)
    # A layer showing a restored copy is backed up next to its ORIGINAL file,
    # so the new zip shows up in the Restore menu with the others.
    base = base_file_path(layer) or main_path
    if not os.path.isdir(os.path.dirname(base)):
        base = main_path
    now = datetime.datetime.now()
    zip_path, n = backup_zip_name(base, now), 2
    while os.path.exists(zip_path):
        zip_path, n = backup_zip_name(base, now, n), n + 1

    main_name = os.path.basename(main_path)
    # temp folder next to the zip: a big GeoPackage snapshot then needs no
    # space on the system drive and is not copied across drives
    try:
        tmpdir = tempfile.mkdtemp(prefix=".lbr_tmp_", dir=os.path.dirname(zip_path))
    except OSError as e:
        raise BackupError("Could not create {}:\n{}".format(zip_path, e))
    try:
        sources = {os.path.basename(f): f for f in files}
        if os.path.splitext(main_name)[1].lower() in SQLITE_EXTS:
            snap = os.path.join(tmpdir, main_name)
            if _sqlite_snapshot(main_path, snap):
                sources[main_name] = snap
                # -wal/-shm/-journal content is already in the snapshot
                drop = {(main_name + suf).lower() for suf in SQLITE_SIDECARS}
                sources = {k: v for k, v in sources.items() if k.lower() not in drop}
        for f in extra_files:
            sources.setdefault(os.path.basename(f), f)
        manifest = {
            "plugin": "Layer Backup & Restore",
            "created": now.isoformat(timespec="seconds"),
            "main_file": main_name,
            "original_path": base,
            "backed_up_from": main_path,
            "provider": layer.providerType(),
            "source": layer.source(),
            "files": sorted(sources),
            "extra_files": sorted(os.path.basename(f) for f in extra_files),
        }
        try:
            # strict_timestamps=False: file dates before 1980 are stored as 1980
            with zipfile.ZipFile(zip_path, mode="w", compression=ZIP_COMPRESSION,
                                 strict_timestamps=False) as zf:
                for arcname in sorted(sources):
                    zf.write(sources[arcname], arcname)
                zf.writestr(MANIFEST_NAME, json.dumps(manifest, indent=2, ensure_ascii=False))
        except Exception as e:
            if os.path.exists(zip_path):
                try:
                    os.remove(zip_path)
                except OSError:
                    pass
            raise BackupError("Could not create {}:\n{}".format(zip_path, e))
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    return zip_path


# --------------------------------------------------------------------------
# Listing backups
# --------------------------------------------------------------------------

_STAMP_RE = r"(\d{8}T\d{4}(?:\d{2})?)(?:_(\d+))?\.zip$"


def _parse_stamp(s):
    fmt = STAMP_FORMAT if len(s) == 15 else "%Y%m%dT%H%M"
    try:
        return datetime.datetime.strptime(s, fmt)
    except ValueError:
        return None


def parse_backup_name(zip_name, prefix=None, legacy=False):
    """(datetime, counter) if `zip_name` looks like a backup, else None.
    New names:    <prefix>_<stamp>[_n].zip      (prefix = full data file name)
    legacy=True:  <prefix>[_]<stamp>[_n].zip    (prefix = stem; plugin 1.0.x and
                                                 the old 'Backup layer' plugin)"""
    head = re.escape(prefix) + ("_?" if legacy else "_") if prefix else ".*?_?"
    m = re.match(head + _STAMP_RE, zip_name, re.IGNORECASE)
    if not m:
        return None
    stamp = _parse_stamp(m.group(1))
    return (stamp, int(m.group(2) or 0)) if stamp else None


def _zip_holds(zip_path, main_name):
    """Does a legacy (stem-named) backup really contain this data file?"""
    man = read_manifest(zip_path)
    if man.get("main_file"):
        return man["main_file"].lower() == main_name.lower()
    try:
        with zipfile.ZipFile(zip_path) as zf:
            return any(os.path.basename(n).lower() == main_name.lower() for n in zf.namelist())
    except Exception:
        return False


def list_backups(main_path):
    """[(datetime, zip_path)] for a data file, newest first
    (same second: highest counter first)."""
    if not main_path:
        return []
    folder, main_name = os.path.split(main_path)
    if not os.path.isdir(folder):
        return []
    stem = os.path.splitext(main_name)[0]
    found = []
    for name in os.listdir(folder):
        if not name.lower().endswith(".zip"):
            continue
        full = os.path.join(folder, name)
        key = parse_backup_name(name, main_name)
        if key is None:
            key = parse_backup_name(name, stem, legacy=True)
            if key is None or not _zip_holds(full, main_name):
                continue
        found.append((key, full))
    found.sort(key=lambda t: (t[0][0], t[0][1], t[1].lower()), reverse=True)
    return [(key[0], path) for key, path in found]


def read_manifest(zip_path):
    try:
        with zipfile.ZipFile(zip_path) as zf:
            if MANIFEST_NAME in zf.namelist():
                return json.loads(zf.read(MANIFEST_NAME).decode("utf-8"))
    except Exception:
        pass
    return {}


def zip_stamp(zip_path, base_path=None):
    """Best guess at when a backup was made."""
    man = read_manifest(zip_path)
    if man.get("created"):
        try:
            return datetime.datetime.fromisoformat(man["created"])
        except ValueError:
            pass
    key = parse_backup_name(os.path.basename(zip_path))
    if key:
        return key[0]
    return datetime.datetime.fromtimestamp(os.path.getmtime(zip_path))


# --------------------------------------------------------------------------
# Finding layers that share a data file
# --------------------------------------------------------------------------

def layers_sharing_base(base_path):
    """All project layers whose original data file is `base_path`
    (whether they currently show the original or a restored copy)."""
    if not base_path:
        return []
    target = norm_path(base_path)
    result = []
    for lyr in QgsProject.instance().mapLayers().values():
        bp = base_file_path(lyr)
        if bp and norm_path(bp) == target:
            result.append(lyr)
    return result


def unsaved_layers(layer):
    """Layers with unsaved edits that read the same data file as `layer`
    (itself, its duplicates, other tables of the same GeoPackage)."""
    path = layer_file_path(layer)
    if not path:
        return []
    target, result = norm_path(path), []
    for lyr in QgsProject.instance().mapLayers().values():
        if isinstance(lyr, QgsVectorLayer) and lyr.isEditable() and lyr.isModified():
            other = layer_file_path(lyr)
            if other and norm_path(other) == target:
                result.append(lyr)
    return result


def check_not_editing(layers):
    busy = [l.name() for l in layers
            if isinstance(l, QgsVectorLayer) and l.isEditable()]
    if busy:
        raise BackupError("Stop editing these layers first:\n  " + "\n  ".join(busy))


# --------------------------------------------------------------------------
# Restore / revert
# --------------------------------------------------------------------------

def extract_backup(zip_path, base_path):
    """Extract a backup into <folder>/restored/<stem>_<stamp>[_n]/ and return
    the path of the main data file inside it."""
    folder, main_name = os.path.split(base_path)
    stem = os.path.splitext(main_name)[0]
    stamp = zip_stamp(zip_path, base_path)
    target = os.path.join(folder, RESTORED_DIR, "{}_{}".format(stem, stamp.strftime(STAMP_FORMAT)))
    final, n = target, 2
    while os.path.exists(final):
        final = "{}_{}".format(target, n)
        n += 1

    man = read_manifest(zip_path)
    try:
        with zipfile.ZipFile(zip_path) as zf:
            names = [n for n in zf.namelist() if n != MANIFEST_NAME and not n.endswith("/")]
            # main file: manifest > same name as the original > same extension
            wanted = man.get("main_file") or main_name
            main_in_zip = next((n for n in names if os.path.basename(n).lower() == wanted.lower()), None)
            if main_in_zip is None:
                ext = os.path.splitext(main_name)[1].lower()
                same_ext = [n for n in names if n.lower().endswith(ext)]
                if len(same_ext) == 1:
                    main_in_zip = same_ext[0]
            if main_in_zip is None:
                raise BackupError("'{}' does not contain a '{}' file.".format(
                    os.path.basename(zip_path), main_name))
            os.makedirs(final)
            for n in names:
                # flatten and guard against path traversal
                out = os.path.join(final, os.path.basename(n))
                with zf.open(n) as src, open(out, "wb") as dst:
                    shutil.copyfileobj(src, dst, 1024 * 1024)
    except BackupError:
        raise
    except Exception as e:
        if not isinstance(e, FileExistsError):  # then it is not our folder
            shutil.rmtree(final, ignore_errors=True)  # incomplete
        raise BackupError("Could not extract {}:\n{}".format(zip_path, e))
    return os.path.join(final, os.path.basename(main_in_zip)), stamp


def restore_layers(layers, zip_path, base_path):
    """Extract `zip_path` once and point every layer in `layers` to the copy.
    A layer is only switched if its new source opens; otherwise it keeps its
    current source and its restore/revert bookkeeping is left untouched.
    Returns (restored_main_path, stamp, problems): problems is a list of
    SwitchResult for every layer that was not switched."""
    check_not_editing(layers)
    new_main, stamp = extract_backup(zip_path, base_path)
    restored_dir = os.path.dirname(new_main)
    problems, switched = [], 0
    for lyr in layers:
        try:
            cur_path = layer_file_path(lyr) or base_path
            new_src = replace_path_in_source(lyr.providerType(), lyr.source(), cur_path, new_main)
        except BackupError as e:
            problems.append(SwitchResult(lyr, SKIPPED, str(e)))
            continue
        orig_src, orig_prov = original_source(lyr)
        res = switch_source(lyr, new_src, lyr.providerType())
        if res.status != SWITCHED:
            problems.append(res)
            continue
        switched += 1
        if not lyr.customProperty(PROP_ORIG_SOURCE):
            lyr.setCustomProperty(PROP_ORIG_SOURCE, orig_src)
            lyr.setCustomProperty(PROP_ORIG_PROVIDER, orig_prov)
        lyr.setCustomProperty(PROP_RESTORED_ZIP, zip_path)
        lyr.setCustomProperty(PROP_RESTORED_STAMP, stamp.isoformat(timespec="seconds"))
    if switched:
        QgsProject.instance().setDirty(True)
    else:
        shutil.rmtree(restored_dir, ignore_errors=True)  # nothing uses it
    return new_main, stamp, problems


def revert_layers(layers):
    """Point layers back to their original data source. A layer whose original
    cannot be opened keeps showing the restored copy and stays revertible.
    Returns the SwitchResults of the layers that were not reverted."""
    check_not_editing(layers)
    problems, switched = [], 0
    for lyr in layers:
        src = lyr.customProperty(PROP_ORIG_SOURCE)
        if not src:
            continue
        src, prov = original_source(lyr)
        res = switch_source(lyr, src, prov)
        if res.status != SWITCHED:
            problems.append(res)
            continue
        switched += 1
        for p in (PROP_ORIG_SOURCE, PROP_ORIG_PROVIDER, PROP_RESTORED_ZIP, PROP_RESTORED_STAMP):
            lyr.removeCustomProperty(p)
    if switched:
        QgsProject.instance().setDirty(True)
    return problems
