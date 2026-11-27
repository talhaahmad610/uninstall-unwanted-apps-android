# Upstream dataset attribution

`uad_lists.json` is a verbatim copy of the package catalog from:

- Project: Universal Android Debloater (UAD)
- Repository: https://github.com/0x192/universal-android-debloater
- File: `resources/assets/uad_lists.json`
- License: GPL-3.0-or-later (see the root `LICENSE` file of this repository)

We treat this file as an **immutable upstream layer**. Do not edit it by hand.
Local changes belong in `data/overrides.json` and `data/guardlist.json`.

The conversion from the UAD schema into our internal `PackageRule` model is
implemented in `adbtidy/database.py` (`PackageDatabase._rule_from_uad`).
