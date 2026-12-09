# Layer Backup & Restore — QGIS plugin

<img src="layer_backup_restore/icon.png" width="64" align="right" alt="icon">

Back up a file based layer to a timestamped zip, restore any backup straight from the layer's right-click menu, and revert to the original data in one click.

Works with **QGIS 3.32+ and QGIS 4 (Qt6)**.

## Features

Right-click a file based layer (Shapefile, GeoPackage, GeoTIFF, CSV, …) in the **Layers** panel:

| Entry | What it does |
|---|---|
| **Backup Layer Data (zip)** | Zips every file of the layer's data (`roads.shp/.dbf/.shx/.prj/.cpg…`, `x.gpkg` + `-wal/-shm`, `x.tif.aux.xml`, …) into `<name>_YYYYMMDDTHHMMSS.zip` next to the original. |
| **Restore Backup ▸** | Lists the backups, newest first (the one currently shown is ticked), plus *Browse for a backup zip…*. The chosen backup is extracted to `<folder>/restored/<name>_<timestamp>/` and the layer is switched to it. |
| **Revert to Original Data** | Shown only on layers that currently show a restored backup. Switches them back to the original data source. Restored copies stay on disk. |

- **Shared data sources:** if other layers in the project use the same data file (several layers of one GeoPackage, duplicated layers, …), you get a ticked list to choose which ones to switch, both when restoring and when reverting.
- **Nothing is lost:** style, labels, filters (subset strings), joins and the position in the layer tree are kept. The original files are never overwritten.
- **Survives reopening:** the original data source is stored in the layer's custom properties, so *Revert* still works after saving and reopening the project.
- **Safe:** restoring and reverting are refused while an affected layer is in edit mode.
- Backing up a layer that currently shows a restored copy saves the zip next to the **original** file, so it appears in *Restore Backup* with the others.
- Backups made by the older *Backup layer* plugin (`<name>YYYYMMDDTHHMM.zip`) are listed too.

The entries are registered with QGIS's custom layer action API, so they also appear when another plugin (for example *LayerColorPlugin*) builds the Layers panel menu itself.

The toolbar button and the *Plugins ▸ Layer Backup & Restore* menu do the same for the active layer.

## Installation

1. Download `layer_backup_restore-<version>.zip` from the [latest release](https://github.com/danzig666/qgis-layer-backup-restore/releases/latest).
2. In QGIS: **Plugins ▸ Manage and Install Plugins… ▸ Install from ZIP**, pick the zip and click **Install Plugin**.

Or copy the `layer_backup_restore` folder into your profile's `python/plugins` folder and enable it in the Plugin Manager.

## Tests

The tests run headless with the Python that ships with QGIS:

```
"C:\Program Files\QGIS 4.4.0\bin\python-qgis.bat" tests/test_core.py
"C:\Program Files\QGIS 4.4.0\bin\python-qgis.bat" tests/test_gui.py
```

They have been run on QGIS 4.4 and QGIS 3.44.

## Credits

Written by Abel Koszeghy.

A full rewrite inspired by [Backup layer](https://github.com/jkall/qgis-bkuplyr-plugin) by Josef Källgården.

## License

GNU General Public License v2 or later. See [LICENSE](LICENSE).
