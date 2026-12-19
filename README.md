# Remove Scope Sway

Optional aim-down-sights sway and drift removal, optional scoped recoil removal, and a fixed hip-fire crosshair. CoD4 Promod sniper style.

In co-op, each player who wants a steady scope needs this installed, including people who joined.

Requires the [Willow2 Python SDK](https://github.com/bl-sdk/willow2-mod-manager) (`mods_base`) for Borderlands 2, The Pre-Sequel, and Assault on Dragon Keep.

## Install

1. Download `RemoveScopeSway.sdkmod` from the [latest release](https://github.com/AV1D1/RemoveScopeSway/releases/latest).
2. Put it in the game's `sdk_mods` folder.
3. Enable **Remove Scope Sway** in the mod menu.

## Options

- **Remove Sway And Drift** — while aiming down sights, hold your accuracy pool at zero.
- **Remove Scoped Recoil** — while aiming down sights, weapon kick and zoomed recoil scale are zero.
- **Constant Crosshair** — draw a fixed center crosshair while you are not aiming down sights.
- **100% Accuracy** — set equipped weapon spread to zero and hold the accuracy pool at zero for 100% accuracy on the weapon types selected below.
- **» 100% Accuracy Weapon Types** — choose which weapon types the 100% Accuracy override applies to: Snipers, Assault Rifle, SMG, Pistols, Shotguns, and Rocket Launchers. Each type has an On/Off spinner. This row is grayed out while 100% Accuracy is off.
- **Crosshair Opacity** — 0 is invisible and 100 is fully solid.

## Changelog

### v4.8.2
- Added a `100% Accuracy Weapon Types` menu so the override can be limited to Snipers, Assault Rifle, SMG, Pistols, Shotguns, and Rocket Launchers individually
- Grayed out the weapon-types row while `100% Accuracy` option is off, including immediately after the spinner changes
- Improved the mod name in the mod menu (`RemoveScopeSway` > `Remove Scope Sway`)

### v4.8.1
- Fixed a bug where turning off `100% Accuracy` or disabling the mod mid-play could crash the game

### v4.8
- Changed the mod name to RemoveScopeSway instead of NoScopeSway
- Added 100% Accuracy override toggle
- Fixed the constant-crosshair option to be HUD-aware and not display all the time, even in menus
- Fixed the constant-crosshair alignment

## Credits

Original mod by [AV1D1](https://github.com/AV1D1).

The Nexus page is [Remove Scope Sway](https://www.nexusmods.com/borderlands2/mods/733).
