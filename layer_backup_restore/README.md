# Layer Backup & Restore (QGIS 3.32+ / QGIS 4)

Requires QGIS 3.32 or newer; works with Qt5 and Qt6 builds. The right-click entries are registered with QGIS's custom layer action API, so they also show up when another plugin replaces the Layers panel menu.

Author: Abel Koszeghy

Right-click a file based layer in the Layers panel:

| Entry | What it does |
|---|---|
| **Backup Layer Data (zip)** | Zips the data file and its own sidecar files, chosen by format, into `<file name>_YYYYMMDDTHHMMSS.zip` next to it (e.g. `roads.shp_20261214T120000.zip`). Same-name files that are not part of the dataset are offered in a dialog, unticked. GeoPackage/SQLite files are zipped from a consistent snapshot. |
| **Restore Backup ▸** | Lists the backups (newest first, the one shown now is ticked) plus *Browse for a backup zip…*. The zip is extracted to `<folder>/restored/<name>_<timestamp>/` and the layer is switched to it. If other layers in the project use the same data file (e.g. several layers of one GeoPackage, or duplicated layers) you are asked which ones to switch. Style, labels, joins and tree position are kept. Original files are never overwritten. |
| **Revert to Original Data** | Only shown on layers that show a restored backup. Switches them (again asking if there are several) back to the original source. Restored copies stay on disk. |

The toolbar button / *Plugins ▸ Layer Backup & Restore* menu does the same for the active layer.

Backups made by the old *Backup layer* plugin (`<name>YYYYMMDDTHHMM.zip`) are listed too.

Backing up a layer that currently shows a restored copy zips that copy, but saves the zip next to the **original** file, so it appears in *Restore Backup* with the others.

Layer filters (subset strings), GeoPackage layer names and delimited-text options are kept when switching sources.

The original source of a restored layer is stored in the layer's custom properties, so *Revert* still works after saving and reopening the project.

## Credits
Full rewrite inspired by [Backup layer](https://github.com/jkall/qgis-bkuplyr-plugin) by Josef Källgården (GPL v2+).

## License
GNU GPL v2 or later.
