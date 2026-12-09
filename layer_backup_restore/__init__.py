# -*- coding: utf-8 -*-
"""
Layer Backup & Restore - a QGIS plugin.

Author:  Abel Koszeghy
License: GNU GPL v2 or later (see LICENSE)

A full rewrite inspired by the "Backup layer" plugin
(C) 2015 Josef Källgården, https://github.com/jkall/qgis-bkuplyr-plugin
"""


def classFactory(iface):  # noqa: N802 (QGIS API name)
    from .plugin import LayerBackupRestore
    return LayerBackupRestore(iface)
