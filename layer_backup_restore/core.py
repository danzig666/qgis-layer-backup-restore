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
import zipfile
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


def original_source(layer):
    """(source, provider) the layer had before any restore by this plugin."""
    src = layer.customProperty(PROP_ORIG_SOURCE)
    if src:
        return src, layer.customProperty(PROP_ORIG_PROVIDER) or layer.providerType()
    return layer.source(), layer.providerType()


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


def set_layer_source(layer, source, provider):
    """Change the data source but keep name, style, labels, joins, tree position."""
    options = QgsDataProvider.ProviderOptions()
    options.transformContext = QgsProject.instance().transformContext()
    layer.setDataSource(source, layer.name(), provider, options, False)
    layer.triggerRepaint()
    return layer.isValid()


# --------------------------------------------------------------------------
# Backup
# --------------------------------------------------------------------------

def companion_files(main_path):
    """All files belonging to a data file: same stem (roads.shp/.dbf/.prj...)
    or starting with the full file name (x.gpkg-wal, x.tif.aux.xml, x.shp.xml)."""
    folder, main_name = os.path.split(main_path)
    stem = os.path.splitext(main_name)[0].lower()
    main_lower = main_name.lower()
    result = []
    for name in sorted(os.listdir(folder)):
        full = os.path.join(folder, name)
        if not os.path.isfile(full):
            continue
        low = name.lower()
        if os.path.splitext(low)[0] == stem or low.startswith(main_lower):
            if low.endswith(".zip") and backup_stamp(stem, name):
                continue  # never put old backups into a new backup
            result.append(full)
    return result


def backup_zip_name(main_path, when=None):
    when = when or datetime.datetime.now()
    folder, main_name = os.path.split(main_path)
    stem = os.path.splitext(main_name)[0]
    return os.path.join(folder, "{}_{}.zip".format(stem, when.strftime(STAMP_FORMAT)))


def create_backup(layer):
    """Zip the layer's data files next to the original. Returns the zip path."""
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
    zip_path = backup_zip_name(base, now)
    n = 2
    while os.path.exists(zip_path):
        zip_path = os.path.splitext(backup_zip_name(base, now))[0] + "_{}.zip".format(n)
        n += 1
    manifest = {
        "plugin": "Layer Backup & Restore",
        "created": now.isoformat(timespec="seconds"),
        "main_file": os.path.basename(main_path),
        "original_path": base,
        "backed_up_from": main_path,
        "provider": layer.providerType(),
        "source": layer.source(),
        "files": [os.path.basename(f) for f in files],
    }
    try:
        with zipfile.ZipFile(zip_path, mode="w", compression=ZIP_COMPRESSION) as zf:
            for f in files:
                zf.write(f, os.path.basename(f))
            zf.writestr(MANIFEST_NAME, json.dumps(manifest, indent=2, ensure_ascii=False))
    except Exception as e:
        if os.path.exists(zip_path):
            try:
                os.remove(zip_path)
            except OSError:
                pass
        raise BackupError("Could not create {}:\n{}".format(zip_path, e))
    return zip_path


# --------------------------------------------------------------------------
# Listing backups
# --------------------------------------------------------------------------

_STAMP_RE = r"_?(\d{8}T\d{4}(?:\d{2})?)(?:_\d+)?\.zip$"


def backup_stamp(stem, zip_name):
    """datetime of a backup zip named <stem>[_]YYYYMMDDTHHMM[SS].zip, or None.
    (Also matches the old 'Backup layer' plugin naming.)"""
    m = re.match(re.escape(stem) + _STAMP_RE, zip_name, re.IGNORECASE)
    if not m:
        return None
    s = m.group(1)
    fmt = STAMP_FORMAT if len(s) == 15 else "%Y%m%dT%H%M"
    try:
        return datetime.datetime.strptime(s, fmt)
    except ValueError:
        return None


def list_backups(main_path):
    """[(datetime, zip_path)] for a data file, newest first."""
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
        stamp = backup_stamp(stem, name)
        if stamp:
            found.append((stamp, os.path.join(folder, name)))
    found.sort(key=lambda t: t[0], reverse=True)
    return found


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
    if base_path:
        stem = os.path.splitext(os.path.basename(base_path))[0]
        st = backup_stamp(stem, os.path.basename(zip_path))
        if st:
            return st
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
        raise BackupError("Could not extract {}:\n{}".format(zip_path, e))
    return os.path.join(final, os.path.basename(main_in_zip)), stamp


def restore_layers(layers, zip_path, base_path):
    """Extract `zip_path` once and point every layer in `layers` to the copy.
    Returns (restored_main_path, stamp, failed_layer_names)."""
    check_not_editing(layers)
    new_main, stamp = extract_backup(zip_path, base_path)
    failed = []
    for lyr in layers:
        orig_src, orig_prov = original_source(lyr)
        cur_path = layer_file_path(lyr) or base_path
        new_src = replace_path_in_source(lyr.providerType(), lyr.source(), cur_path, new_main)
        if not lyr.customProperty(PROP_ORIG_SOURCE):
            lyr.setCustomProperty(PROP_ORIG_SOURCE, orig_src)
            lyr.setCustomProperty(PROP_ORIG_PROVIDER, orig_prov)
        lyr.setCustomProperty(PROP_RESTORED_ZIP, zip_path)
        lyr.setCustomProperty(PROP_RESTORED_STAMP, stamp.isoformat(timespec="seconds"))
        if not set_layer_source(lyr, new_src, lyr.providerType()):
            failed.append(lyr.name())
    QgsProject.instance().setDirty(True)
    return new_main, stamp, failed


def revert_layers(layers):
    """Point layers back to their original data source. Returns failed names."""
    check_not_editing(layers)
    failed = []
    for lyr in layers:
        src = lyr.customProperty(PROP_ORIG_SOURCE)
        if not src:
            continue
        prov = lyr.customProperty(PROP_ORIG_PROVIDER) or lyr.providerType()
        ok = set_layer_source(lyr, src, prov)
        for p in (PROP_ORIG_SOURCE, PROP_ORIG_PROVIDER, PROP_RESTORED_ZIP, PROP_RESTORED_STAMP):
            lyr.removeCustomProperty(p)
        if not ok:
            failed.append(lyr.name())
    QgsProject.instance().setDirty(True)
    return failed
