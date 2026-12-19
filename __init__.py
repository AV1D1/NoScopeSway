"""
Remove Scope Sway

The pawn's HealthPool is a struct. Its Data field is the live health
resource, and that resource's owner is the only manager this mod edits.
"""

from __future__ import annotations

import unrealsdk
from mods_base import (
    BoolOption,
    NestedOption,
    SliderOption,
    SpinnerOption,
    build_mod,
    get_pc,
    hook,
)
from unrealsdk.hooks import Block, Type, prevent_hooking_direct_calls
from unrealsdk.unreal import BoundFunction, UObject, WeakPointer, WrappedStruct

LOG = "[Remove Scope Sway]"
_ZOOMED = (1, 2)

remove_sway = BoolOption(
    "Remove Sway And Drift",
    True,
    description="While aiming down sights, hold your accuracy pool at zero.",
)
remove_recoil = BoolOption(
    "Remove Scoped Recoil",
    True,
    description="While aiming down sights, weapon kick and zoomed recoil scale are zero.",
)
constant_crosshair = BoolOption(
    "Constant Crosshair",
    True,
    description="Draw a fixed center crosshair while you are not aiming down sights.",
)
perfect_accuracy = BoolOption(
    "100% Accuracy",
    False,
    description="Set equipped weapon spread to zero and hold the accuracy pool at zero for 100% accuracy. Use 100% Accuracy Weapon Types to choose which guns this applies to.",
)
_ON_OFF = ["On", "Off"]


def _accuracy_type_spinner(name: str, weapon_label: str) -> SpinnerOption:
    return SpinnerOption(
        name,
        "On",
        _ON_OFF,
        wrap_enabled=True,
        description=(
            f"On: 100% Accuracy applies to {weapon_label}. "
            f"Off: {weapon_label} keep their normal spread and accuracy."
        ),
    )


accuracy_snipers = _accuracy_type_spinner("Snipers", "sniper rifles")
accuracy_assault = _accuracy_type_spinner("Assault Rifle", "assault rifles")
accuracy_smg = _accuracy_type_spinner("SMG", "SMGs")
accuracy_pistols = _accuracy_type_spinner("Pistols", "pistols")
accuracy_shotguns = _accuracy_type_spinner("Shotguns", "shotguns")
accuracy_launchers = _accuracy_type_spinner("Rocket Launchers", "rocket launchers")
accuracy_weapon_types = NestedOption(
    "100% Accuracy Weapon Types",
    [
        accuracy_snipers,
        accuracy_assault,
        accuracy_smg,
        accuracy_pistols,
        accuracy_shotguns,
        accuracy_launchers,
    ],
    display_name="» 100% Accuracy Weapon Types",
    description="Choose which weapon types the 100% Accuracy override applies to. This row is unavailable while 100% Accuracy is off.",
)
_WEAPON_TYPES_CAPTION = "» 100% Accuracy Weapon Types"
_weapon_types_list: WeakPointer = WeakPointer()
_weapon_types_event_id: int | None = None
_last_accuracy_menu_on: bool | None = None
_pending_accuracy_on: bool | None = None
_weapon_types_refresh_pending = False
_ACCURACY_TYPE_OPTIONS: dict[str, SpinnerOption] = {
    "sniper": accuracy_snipers,
    "assault": accuracy_assault,
    "smg": accuracy_smg,
    "pistol": accuracy_pistols,
    "shotgun": accuracy_shotguns,
    "launcher": accuracy_launchers,
}
crosshair_opacity = SliderOption(
    "Crosshair Opacity",
    80.0,
    0.0,
    100.0,
    step=1.0,
    is_integer=True,
    description="Opacity of the hip-fire crosshair. 0 is invisible and 100 is fully solid.",
)

_pawn: WeakPointer = WeakPointer()
_pools: list[WeakPointer] = []
_bounds: dict[str, tuple[float, float]] = {}
_spreads: dict[str, tuple[WeakPointer, float]] = {}
_spread_logged: set[str] = set()
_recoil: dict[tuple[str, str], tuple[WeakPointer, object]] = {}
_kick_logged: set[str] = set()
_kick_writes: list[tuple[WeakPointer, str, object]] = []
_recoil_weapon: WeakPointer = WeakPointer()
_zoom_reapplied = False
_logged = False
_was_zoomed = False
# SetZoomState on the owning player. Reading ZoomState alone is not enough
# once that byte is being replicated from the host.
_local_zoomed = False
_client_pin_logged = False

# Same fields text mods edit on the weapon type. ZoomedRecoilAnimScale is only
# the gun animation. The scope punch is WeaponKickUp/Down/Left/Right.
_KICK_FIELDS = (
    "WeaponKickUp",
    "WeaponKickDown",
    "WeaponKickLeft",
    "WeaponKickRight",
    "ZoomedRecoilAnimScale",
    "RecoilAnimScale",
    "bAlternativeKickEnabled",
)


def _enabled(option: BoolOption, default: bool = True) -> bool:
    try:
        return bool(option.value)
    except Exception:
        return default


def _spinner_on(option: SpinnerOption, default: bool = True) -> bool:
    try:
        return str(option.value) == "On"
    except Exception:
        return default


def _equipped_weapon(pc: UObject | None) -> UObject | None:
    if pc is None:
        return None
    try:
        weapon = pc.Pawn.Weapon
    except Exception:
        return None
    return weapon if weapon is not None else None


def _weapon_type_text(weapon: UObject) -> str:
    parts: list[str] = []
    try:
        weapon_type = weapon.DefinitionData.WeaponTypeDefinition
    except Exception:
        weapon_type = None
    if weapon_type is not None:
        for getter in (
            lambda: weapon_type._path_name(),
            lambda: str(weapon_type.Name),
            lambda: str(weapon_type),
            lambda: str(weapon_type.WeaponType),
        ):
            try:
                parts.append(str(getter()))
            except Exception:
                continue
    try:
        parts.append(str(weapon.Class.Name))
    except Exception:
        pass
    return " ".join(parts)


def _weapon_type_key(weapon: UObject | None) -> str | None:
    if weapon is None:
        return None
    text = _weapon_type_text(weapon)
    if not text:
        return None
    if "Sniper" in text:
        return "sniper"
    if "Shotgun" in text:
        return "shotgun"
    if "Launcher" in text or "Rocket" in text:
        return "launcher"
    if "AssaultRifle" in text or "Assault" in text:
        return "assault"
    if "SMG" in text or "SubMachine" in text:
        return "smg"
    if "Pistol" in text:
        return "pistol"
    return None


def _accuracy_override_for(weapon: UObject | None) -> bool:
    if not _enabled(perfect_accuracy, False):
        return False
    key = _weapon_type_key(weapon)
    option = _ACCURACY_TYPE_OPTIONS.get(key) if key is not None else None
    if option is None:
        return False
    return _spinner_on(option)


def _local_pc() -> UObject | None:
    try:
        return get_pc(possibly_loading=True)
    except TypeError:
        try:
            return get_pc()
        except Exception:
            return None
    except Exception:
        return None


def _is_local(pc: UObject | None) -> bool:
    if pc is None:
        return False
    try:
        if pc.IsLocalPlayerController():
            return True
    except Exception:
        pass
    return pc is _local_pc()


def _is_net_client(pc: UObject) -> bool:
    """NM_Client. The listen host and solo play are both authority for this pool."""
    try:
        return int(pc.WorldInfo.NetMode) == 3
    except Exception:
        return False


def _zoomed(pc: UObject | None) -> bool:
    if pc is None:
        return False
    try:
        if int(pc.Pawn.Weapon.ZoomState) in _ZOOMED:
            return True
    except Exception:
        pass
    return _local_zoomed and _is_local(pc)


def _is_object(value: object) -> bool:
    try:
        value.Class  # type: ignore[attr-defined]
        value.Outer  # type: ignore[attr-defined]
    except Exception:
        return False
    return True


def _class_name(obj: object) -> str:
    try:
        return str(obj.Class.Name)  # type: ignore[attr-defined]
    except Exception:
        return ""


def _key(obj: UObject) -> str:
    try:
        return obj._path_name()
    except Exception:
        try:
            return str(obj.Name)
        except Exception:
            return str(id(obj))


def _object_inside(value: object, depth: int = 0) -> UObject | None:
    """First unreal object stored on a struct, preferring the Data field."""
    if _is_object(value):
        return value  # type: ignore[return-value]
    if depth > 2:
        return None
    names: list[str] = []
    try:
        names = [name for name in dir(value) if not name.startswith("_")]
    except Exception:
        names = []
    for name in ("Data", "Pool", "ResourcePool"):
        if name not in names:
            names.insert(0, name)
    for name in names:
        if name.startswith("_"):
            continue
        try:
            child = getattr(value, name)
        except Exception:
            continue
        if callable(child):
            continue
        found = _object_inside(child, depth + 1)
        if found is not None:
            return found
    return None


def _manager_of(pool: UObject) -> UObject | None:
    obj: object = pool
    for _ in range(6):
        try:
            outer = obj.Outer  # type: ignore[attr-defined]
        except Exception:
            return None
        if outer is None or not _is_object(outer):
            return None
        if "Manager" in _class_name(outer):
            return outer
        obj = outer
    try:
        return pool.Outer
    except Exception:
        return None


def _listed_pools(manager: UObject) -> list[UObject]:
    names: list[str] = []
    try:
        names = [name for name in dir(manager) if not name.startswith("_")]
    except Exception:
        names = []
    names.extend(("ResourcePools", "Pools", "AllResourcePools"))
    found: list[UObject] = []
    seen: set[str] = set()
    for name in names:
        try:
            value = getattr(manager, name)
            items = list(value)
        except Exception:
            continue
        for item in items:
            if not _is_object(item):
                continue
            key = _key(item)
            if key in seen:
                continue
            seen.add(key)
            found.append(item)
    return found


def _is_accuracy(pool: UObject) -> bool:
    try:
        definition = pool.Definition
    except Exception:
        return False
    texts: list[str] = []
    try:
        texts.append(str(definition.Name))
    except Exception:
        pass
    try:
        texts.append(definition._path_name())
    except Exception:
        pass
    if not texts:
        try:
            texts.append(str(definition))
        except Exception:
            return False
    text = " ".join(texts)
    return "Accuracy" in text and "OffHand" not in text


def _bind(pc: UObject) -> list[UObject]:
    global _pawn, _pools, _logged
    try:
        pawn = pc.Pawn
    except Exception:
        return []
    if pawn is None:
        _pawn = WeakPointer()
        _pools = []
        return []
    if pawn is _pawn() and _pools:
        live = [p for ref in _pools if (p := ref()) is not None]
        if live:
            return live

    _pawn = WeakPointer(pawn)
    _pools = []
    try:
        health = pawn.HealthPool
    except Exception:
        health = None

    health_pool = _object_inside(health) if health is not None else None
    manager = _manager_of(health_pool) if health_pool is not None else None
    candidates = _listed_pools(manager) if manager is not None else []
    if not candidates and health_pool is not None:
        try:
            owner = health_pool.Outer
        except Exception:
            owner = None
        if owner is not None:
            for pool in unrealsdk.find_all("ResourcePool", exact=False):
                try:
                    if pool.Outer is owner and _is_object(pool):
                        candidates.append(pool)
                except Exception:
                    continue

    matched = [pool for pool in candidates if _is_accuracy(pool)]
    _pools = [WeakPointer(pool) for pool in matched]
    if _logged:
        return matched
    _logged = True
    if health is not None:
        try:
            fields = [name for name in dir(health) if not name.startswith("_")]
        except Exception:
            fields = []
        unrealsdk.logging.info(f"{LOG} HealthPool fields: {fields}")
    if manager is None:
        unrealsdk.logging.info(f"{LOG} No resource manager on this character.")
        return matched
    names = []
    for pool in matched:
        try:
            names.append(str(pool.Definition.Name))
        except Exception:
            names.append(_key(pool))
    unrealsdk.logging.info(
        f"{LOG} Holding {len(matched)} accuracy pool(s) on {_key(manager)}: {names}",
    )
    return matched


def _hold_accuracy_pool(pc: UObject) -> None:
    for pool in _bind(pc):
        pool_key = _key(pool)
        if pool_key not in _bounds:
            try:
                _bounds[pool_key] = (float(pool.MinValue), float(pool.MaxValue))
            except Exception:
                _bounds[pool_key] = (0.0, 0.0)
        try:
            # Write only when the game has changed the value. A write every
            # frame keeps the resource system rebuilding the weapon.
            if pool.MinValue != 0.0:
                pool.MinValue = 0.0
            if pool.MaxValue != 0.0:
                pool.MaxValue = 0.0
            if pool.CurrentValue != 0.0:
                pool.CurrentValue = 0.0
        except Exception:
            continue


def _hold_sway(pc: UObject) -> None:
    if not _enabled(remove_sway):
        return
    _hold_accuracy_pool(pc)


def _hold_weapon_spread(weapon: UObject | None) -> None:
    if weapon is None:
        return
    try:
        current = weapon.Spread
    except Exception:
        return
    if not isinstance(current, (int, float)):
        return
    token = _key(weapon)
    if token not in _spreads:
        _spreads[token] = (WeakPointer(weapon), float(current))
    if current == 0.0:
        return
    try:
        weapon.Spread = 0.0
    except Exception:
        return
    if token not in _spread_logged:
        _spread_logged.add(token)
        unrealsdk.logging.info(f"{LOG} 100% Accuracy zeroed Spread ({current}) on {token}")


def _restore_spreads() -> None:
    for ref, original in list(_spreads.values()):
        weapon = ref()
        if weapon is None:
            continue
        try:
            weapon.Spread = original
        except Exception:
            continue
    _spreads.clear()


def _release_sway() -> None:
    for ref in _pools:
        pool = ref()
        if pool is None:
            continue
        saved = _bounds.get(_key(pool))
        if saved is None:
            continue
        try:
            pool.MinValue = saved[0]
            pool.MaxValue = saved[1]
        except Exception:
            continue
    _bounds.clear()


def _recoil_targets(weapon: UObject) -> list[UObject]:
    targets = [weapon]
    for chain in (
        ("DefinitionData", "WeaponTypeDefinition"),
        ("DefinitionData", "FiringModeDefinition"),
        ("Definition",),
    ):
        obj: object = weapon
        ok = True
        for name in chain:
            try:
                obj = getattr(obj, name)
            except Exception:
                ok = False
                break
        if ok and _is_object(obj):
            targets.append(obj)  # type: ignore[arg-type]
    return targets


def _kick_field(name: str) -> bool:
    if "Curve" in name or any(part in name for part in ("Time", "Delay", "Length")):
        return False
    if name == "WeaponKickSpeed":
        return True
    if "Speed" in name:
        return False
    return name in _KICK_FIELDS or name.startswith("WeaponKick") or name == "Recoil"


def _cleared_value(name: str, current: object) -> object | None:
    if isinstance(current, bool):
        return False
    if isinstance(current, (int, float)):
        # Any kick that still gets through returns on the same frame.
        if name == "WeaponKickSpeed":
            return 100000.0
        return 0.0
    return None


def _part_objects(weapon: UObject) -> list[UObject]:
    parts: list[UObject] = []
    try:
        data = weapon.DefinitionData
        names = [name for name in dir(data) if not name.startswith("_")]
    except Exception:
        return parts
    seen: set[str] = set()
    for name in names:
        try:
            value = getattr(data, name)
        except Exception:
            continue
        if not _is_object(value):
            continue
        key = _key(value)
        if key in seen:
            continue
        seen.add(key)
        parts.append(value)
    return parts


def _is_impulse_attribute(effect: object) -> bool:
    try:
        name = str(effect.AttributeToModify.Name)  # type: ignore[attr-defined]
    except Exception:
        return False
    if "RecoilReduction" in name:
        return False
    return "AccuracyImpulse" in name or "WeaponKick" in name


def _flatten_curve(target: UObject, name: str) -> str | None:
    try:
        curve = getattr(target, name)
        points = list(curve.Points)
    except Exception:
        return None
    if not points:
        return None
    token = (_key(target), name)
    if token not in _recoil:
        saved = []
        for point in points:
            saved.append(
                (float(point.OutVal), float(point.ArriveTangent), float(point.LeaveTangent)),
            )
        _recoil[token] = (WeakPointer(target), ("curve", saved))
    for point in points:
        point.OutVal = 0.0
        point.ArriveTangent = 0.0
        point.LeaveTangent = 0.0
    try:
        curve.Points = points
        setattr(target, name, curve)
    except Exception:
        return None
    return f"{name} ({len(points)} points)"


def _restore_curve(target: UObject, name: str, saved: list[tuple[float, float, float]]) -> None:
    try:
        curve = getattr(target, name)
        points = list(curve.Points)
    except Exception:
        return
    for point, (out_val, arrive, leave) in zip(points, saved):
        point.OutVal = out_val
        point.ArriveTangent = arrive
        point.LeaveTangent = leave
    try:
        curve.Points = points
        setattr(target, name, curve)
    except Exception:
        return


def _zero_impulse_effects(owner: UObject) -> list[str]:
    notes: list[str] = []
    for list_name in (
        "WeaponAttributeEffects",
        "ZoomWeaponAttributeEffects",
        "ExternalAttributeEffects",
        "ZoomExternalAttributeEffects",
        "AttributeEffects",
    ):
        try:
            effects = list(getattr(owner, list_name))
        except Exception:
            continue
        changed = False
        for index, effect in enumerate(effects):
            if not _is_impulse_attribute(effect):
                continue
            try:
                modifier = effect.BaseModifierValue
                constant = float(modifier.BaseValueConstant)
                scale = float(modifier.BaseValueScaleConstant)
            except Exception:
                continue
            token = (_key(owner), f"{list_name}[{index}]")
            if token not in _recoil:
                _recoil[token] = (WeakPointer(owner), ("effect", list_name, index, constant, scale))
            modifier.BaseValueConstant = 0.0
            modifier.BaseValueScaleConstant = 0.0
            effect.BaseModifierValue = modifier
            effects[index] = effect
            changed = True
            try:
                attr_name = str(effect.AttributeToModify.Name)
            except Exception:
                attr_name = list_name
            notes.append(f"{attr_name} {constant}")
        if not changed:
            continue
        try:
            setattr(owner, list_name, effects)
        except Exception:
            continue
    return notes


def _reapply_zoom(weapon: UObject) -> None:
    """Zoom bonuses were copied when you aimed in. Apply the zeroed impulse again."""
    global _zoom_reapplied
    if _zoom_reapplied:
        return
    _zoom_reapplied = True
    try:
        weapon.RemoveAllZoomWeaponAttributeEffects()
        weapon.ApplyAllZoomWeaponAttributeEffects()
    except Exception:
        return


def _hold_recoil(pc: UObject) -> None:
    if not _enabled(remove_recoil):
        return
    try:
        weapon = pc.Pawn.Weapon
    except Exception:
        return
    if weapon is None:
        return
    for target in _recoil_targets(weapon):
        names = list(_KICK_FIELDS)
        try:
            names.extend(name for name in dir(target) if _kick_field(name))
        except Exception:
            pass
        changed: list[str] = []
        for name in dict.fromkeys(names):
            if not _kick_field(name):
                continue
            try:
                current = getattr(target, name)
            except Exception:
                continue
            cleared = _cleared_value(name, current)
            if cleared is None:
                continue
            token = (_key(target), name)
            if token not in _recoil:
                _recoil[token] = (WeakPointer(target), current)
            _kick_writes.append((WeakPointer(target), name, cleared))
            if current == cleared:
                continue
            try:
                setattr(target, name, cleared)
            except Exception:
                continue
            changed.append(f"{name} {current}")
        try:
            extra_names = [name for name in dir(target) if "Curve" in name and ("Recoil" in name or "Kick" in name)]
        except Exception:
            extra_names = ["RecoilAnimScaleCurve"]
        for name in dict.fromkeys(extra_names):
            note = _flatten_curve(target, name)
            if note is not None:
                changed.append(note)
        target_key = _key(target)
        if changed and target_key not in _kick_logged:
            _kick_logged.add(target_key)
            unrealsdk.logging.info(f"{LOG} Scoped kick cleared on {target_key}: {', '.join(changed)}")

    impulse_notes: list[str] = []
    for part in _part_objects(weapon):
        impulse_notes.extend(_zero_impulse_effects(part))
    if impulse_notes:
        _reapply_zoom(weapon)
        weapon_key = _key(weapon)
        if weapon_key not in _kick_logged:
            _kick_logged.add(weapon_key)
            unrealsdk.logging.info(f"{LOG} Scoped impulse cleared: {', '.join(impulse_notes)}")


def _maintain_recoil() -> None:
    """Re-apply only the plain numbers. Curves and parts were set once."""
    for ref, name, cleared in _kick_writes:
        target = ref()
        if target is None:
            continue
        try:
            if getattr(target, name) != cleared:
                setattr(target, name, cleared)
        except Exception:
            continue


def _restore_recoil_now(_pc: UObject | None = None) -> None:
    global _zoom_reapplied, _recoil_weapon
    for (_key_name, name), (ref, original) in list(_recoil.items()):
        target = ref()
        if target is None:
            continue
        if isinstance(original, tuple) and original and original[0] == "curve":
            _restore_curve(target, name, original[1])
            continue
        if isinstance(original, tuple) and original and original[0] == "effect":
            _list_name, index, constant, scale = original[1], original[2], original[3], original[4]
            try:
                effects = list(getattr(target, _list_name))
                effect = effects[index]
                modifier = effect.BaseModifierValue
                modifier.BaseValueConstant = constant
                modifier.BaseValueScaleConstant = scale
                effect.BaseModifierValue = modifier
                effects[index] = effect
                setattr(target, _list_name, effects)
            except Exception:
                continue
            continue
        try:
            setattr(target, name, original)
        except Exception:
            continue
    _recoil.clear()
    _kick_writes.clear()
    _recoil_weapon = WeakPointer()
    _zoom_reapplied = False


def _copy_rotation(destination: object, source: object) -> None:
    destination.Pitch = source.Pitch  # type: ignore[attr-defined]
    destination.Yaw = source.Yaw  # type: ignore[attr-defined]
    destination.Roll = source.Roll  # type: ignore[attr-defined]


def _pin_pov(camera: UObject, holder_name: str, control: object) -> None:
    """Write the aim back onto a camera struct. The SDK copies structs by value."""
    holder = getattr(camera, holder_name)
    pov = holder.POV
    _copy_rotation(pov.Rotation, control)
    holder.POV = pov
    setattr(camera, holder_name, holder)


def _pin_client_view(pc: UObject | None) -> None:
    """
    Accuracy pools are simulated on the host and replicated down. Writing
    CurrentValue on a joined client gets replaced, so the scope starts drifting
    again. The rendered view is local: pin it to the control rotation after the
    game has added that drift. Players who did not install the mod have no copy
    of this code, and the host's copy cannot reach their camera.
    """
    global _client_pin_logged
    if pc is None or not _enabled(remove_sway) or not _is_net_client(pc):
        return
    if not _is_local(pc) or not _zoomed(pc):
        return
    try:
        control = pc.Rotation
        camera = pc.PlayerCamera
    except Exception:
        return
    if control is None or camera is None:
        return
    wrote = False
    for name in ("ViewTarget", "CameraCache"):
        try:
            _pin_pov(camera, name, control)
            wrote = True
        except Exception:
            continue
    if not wrote or _client_pin_logged:
        return
    _client_pin_logged = True
    unrealsdk.logging.info(
        f"{LOG} Joined session: scoped view is pinned on this client. "
        "Each player needs the mod; the host cannot pin someone else's camera.",
    )


def _apply(pc: UObject | None) -> None:
    global _was_zoomed, _recoil_weapon
    zoomed = _zoomed(pc)
    weapon = _equipped_weapon(pc)
    accuracy_on = _accuracy_override_for(weapon)
    if pc is not None and (accuracy_on or (zoomed and _enabled(remove_sway))):
        _hold_accuracy_pool(pc)
    elif _bounds:
        _release_sway()

    if accuracy_on:
        _hold_weapon_spread(weapon)
    elif _spreads:
        _restore_spreads()

    if not zoomed:
        if _was_zoomed:
            _restore_recoil_now(pc)
        _was_zoomed = False
        return
    _was_zoomed = True
    if not _enabled(remove_recoil):
        if _recoil_weapon() is not None:
            _restore_recoil_now(pc)
        return
    try:
        weapon = pc.Pawn.Weapon  # type: ignore[union-attr]
    except Exception:
        weapon = None
    if weapon is None:
        return
    # dir() and part rewrites are once per equipped gun, not once per frame.
    if weapon is not _recoil_weapon():
        _kick_writes.clear()
        _hold_recoil(pc)  # type: ignore[arg-type]
        _recoil_weapon = WeakPointer(weapon)
        return
    _maintain_recoil()


@hook("Engine.PlayerController:PlayerCalcView", Type.PRE)
def on_calc_view(
    caller: UObject,
    _args: WrappedStruct,
    _ret: object,
    _func: BoundFunction,
) -> None:
    _apply(caller)


@hook("Engine.PlayerController:PlayerCalcView", Type.POST)
def on_calc_view_post(
    caller: UObject,
    args: WrappedStruct,
    _ret: object,
    _func: BoundFunction,
) -> None:
    """Drop sway that PlayerCalcView already wrote, before the camera caches it."""
    if caller is None or not _is_net_client(caller) or not _zoomed(caller):
        return
    if not _enabled(remove_sway):
        return
    try:
        control = caller.Rotation
    except Exception:
        return
    for name in ("CameraRotation", "out_CamRot"):
        try:
            rotation = getattr(args, name)
        except Exception:
            continue
        try:
            _copy_rotation(rotation, control)
            setattr(args, name, rotation)
        except Exception:
            continue
        return


@hook("Engine.Camera:UpdateCamera", Type.POST)
def on_camera_update(
    caller: UObject,
    _args: WrappedStruct,
    _ret: object,
    _func: BoundFunction,
) -> None:
    try:
        _pin_client_view(getattr(caller, "PCOwner", None))
    except Exception:
        return


@hook("WillowGame.WillowWeapon:SetZoomState", Type.POST)
def on_set_zoom_state(
    caller: UObject,
    args: WrappedStruct,
    _ret: object,
    _func: BoundFunction,
) -> None:
    global _local_zoomed
    try:
        pawn = caller.Instigator
    except Exception:
        return
    local = _local_pc()
    if local is None or getattr(local, "Pawn", None) is not pawn:
        return
    try:
        state = int(args.NewZoomState)
    except Exception:
        try:
            state = int(caller.ZoomState)
        except Exception:
            return
    _local_zoomed = state in _ZOOMED


def _is_local_weapon(weapon: UObject) -> UObject | None:
    local = _local_pc()
    if local is None:
        return None
    try:
        pawn = local.Pawn
    except Exception:
        return None
    if pawn is None:
        return None
    try:
        if getattr(weapon, "Instigator", None) is pawn or getattr(pawn, "Weapon", None) is weapon:
            return local
    except Exception:
        return None
    return None


@hook("WillowGame.WillowWeapon:BeginFire", Type.PRE)
def on_begin_fire(
    caller: UObject,
    _args: WrappedStruct,
    _ret: object,
    _func: BoundFunction,
) -> None:
    if not _accuracy_override_for(caller):
        return
    local = _is_local_weapon(caller)
    if local is None:
        return
    _hold_accuracy_pool(local)
    _hold_weapon_spread(caller)


@hook("WillowGame.WillowWeapon:ApplyAllZoomWeaponAttributeEffects", Type.POST)
@hook("WillowGame.WillowWeapon:RemoveAllZoomWeaponAttributeEffects", Type.POST)
def on_zoom_attribute_effects(
    caller: UObject,
    _args: WrappedStruct,
    _ret: object,
    _func: BoundFunction,
) -> None:
    if not _accuracy_override_for(caller):
        return
    if _is_local_weapon(caller) is None:
        return
    _hold_weapon_spread(caller)


@hook("WillowGame.WillowPlayerController:PlayerTick", Type.POST)
def on_player_tick(
    caller: UObject,
    _args: WrappedStruct,
    _ret: object,
    _func: BoundFunction,
) -> None:
    _apply(caller)
    try:
        _pin_client_view(caller)
    except Exception:
        return


def _flag(obj: object, name: str) -> bool:
    try:
        return bool(getattr(obj, name))
    except Exception:
        return False


def _call_bool(obj: object, name: str) -> bool:
    try:
        return bool(getattr(obj, name)())
    except Exception:
        return False


def _hud_visible(pc: UObject) -> bool:
    try:
        if pc.WorldInfo.Pauser is not None:
            return False
    except Exception:
        pass
    try:
        pawn = pc.Pawn
    except Exception:
        pawn = None
    if pawn is None:
        return False
    if (
        _flag(pc, "bCinematicMode")
        or _flag(pc, "bStatusMenuOpen")
        or _flag(pc, "bViewingThirdPersonMenu")
        or _flag(pc, "bUsingVendingMachine")
        or _flag(pc, "bStopgapBlockForDeferredMovies")
        or _flag(pawn, "bViewingStatusMenu")
        or _call_bool(pc, "IsPauseMenuOpen")
    ):
        return False
    try:
        hud = pc.myHUD
    except Exception:
        hud = None
    if hud is not None:
        if not _flag(hud, "bShowHUD"):
            return False
        try:
            if hud.HUDMovie is None:
                return False
        except Exception:
            pass
    else:
        try:
            if pc.GetHUDMovie() is None:
                return False
        except Exception:
            pass
    try:
        ui = pc.GFxUIManager
    except Exception:
        ui = None
    if ui is not None:
        if _call_bool(ui, "IsBlockingMoviePlaying"):
            return False
        try:
            if int(ui.ModalGameMenuCount()) > 0:
                return False
        except Exception:
            pass
    return True


def _show_crosshair(pc: UObject | None) -> bool:
    if not _enabled(constant_crosshair):
        return False
    try:
        if float(crosshair_opacity.value) <= 0.0:
            return False
    except Exception:
        return False
    if pc is None or _zoomed(pc):
        return False
    return _hud_visible(pc)


def _draw_crosshair(canvas: UObject) -> None:
    try:
        opacity = float(crosshair_opacity.value)
    except Exception:
        opacity = 80.0
    alpha = int(max(0.0, min(100.0, opacity)) / 100.0 * 255.0)
    if alpha <= 0:
        return
    cx = float(canvas.SizeX) * 0.5 + 2.0
    cy = float(canvas.SizeY) * 0.5 + 1.0
    gap = 6.0
    arm = 14.0
    color = unrealsdk.make_struct("Color", R=255, G=255, B=255, A=alpha)
    segments = (
        (cx - gap - arm, cy, cx - gap, cy),
        (cx + gap, cy, cx + gap + arm, cy),
        (cx, cy - gap - arm, cx, cy - gap),
        (cx, cy + gap, cx, cy + gap + arm),
    )
    draw_line = getattr(canvas, "Draw2DLine", None)
    if not callable(draw_line):
        return
    for x1, y1, x2, y2 in segments:
        draw_line(x1, y1, x2, y2, color)


@hook("WillowGame.WillowGameViewportClient:PostRender", Type.POST)
def on_crosshair_post_render(
    _caller: UObject,
    args: WrappedStruct,
    _ret: object,
    _func: BoundFunction,
) -> None:
    try:
        pc = get_pc(possibly_loading=True)
    except TypeError:
        pc = get_pc()
    except Exception:
        return
    if not _show_crosshair(pc):
        return
    canvas = getattr(args, "Canvas", None)
    if canvas is None:
        return
    try:
        _draw_crosshair(canvas)
    except Exception as ex:
        unrealsdk.logging.warning(f"{LOG} Crosshair draw failed: {ex!r}")


def on_enable() -> None:
    global _logged, _pawn, _pools, _was_zoomed, _zoom_reapplied, _recoil_weapon
    global _local_zoomed, _client_pin_logged
    _logged = False
    _pawn = WeakPointer()
    _pools = []
    _bounds.clear()
    _spreads.clear()
    _spread_logged.clear()
    _recoil.clear()
    _kick_writes.clear()
    _kick_logged.clear()
    _recoil_weapon = WeakPointer()
    _zoom_reapplied = False
    _was_zoomed = False
    _local_zoomed = False
    _client_pin_logged = False
    unrealsdk.logging.info(f"{LOG} Enabled.")


def _weapon_types_caption(caption: object) -> bool:
    try:
        return str(caption).strip() == _WEAPON_TYPES_CAPTION
    except Exception:
        return False


def _accuracy_on_for_menu() -> bool:
    if _pending_accuracy_on is not None:
        return _pending_accuracy_on
    return _enabled(perfect_accuracy, False)


def _refresh_weapon_types_row() -> None:
    the_list = _weapon_types_list()
    if the_list is None:
        return
    selected = None
    try:
        selected = int(the_list.GetSelectedIndex())
    except Exception:
        selected = None
    try:
        the_list.Refresh()
    except Exception as ex:
        unrealsdk.logging.warning(f"{LOG} Could not refresh the weapon types menu row: {ex!r}")
        return
    if selected is None:
        return
    try:
        the_list.SetSelectedIndex(selected)
    except Exception:
        return


def _request_weapon_types_refresh() -> None:
    """Queue a redraw for after the spinner finishes changing."""
    global _weapon_types_refresh_pending
    _weapon_types_refresh_pending = True


def _sync_weapon_types_row(accuracy_on: bool) -> None:
    """Redraw the weapon types row to match the current 100% Accuracy state."""
    global _pending_accuracy_on
    if _last_accuracy_menu_on is not None and accuracy_on == _last_accuracy_menu_on:
        return
    _pending_accuracy_on = accuracy_on
    try:
        _refresh_weapon_types_row()
    finally:
        _pending_accuracy_on = None


def _on_accuracy_changed(_option: BoolOption, _now_enabled: bool) -> None:
    # Refreshing here rebuilds the list while the spinner click is still in
    # progress, so the first press often fails to stick.
    _request_weapon_types_refresh()


@hook("WillowGame.WillowScrollingList:AddListItem", Type.PRE)
def on_add_list_item(
    caller: UObject,
    args: WrappedStruct,
    _ret: object,
    _func: BoundFunction,
) -> type[Block] | None:
    global _weapon_types_list, _weapon_types_event_id, _last_accuracy_menu_on
    try:
        caption = args.Caption
    except Exception:
        return None
    if not _weapon_types_caption(caption):
        return None
    try:
        event_id = int(args.EventID)
    except Exception:
        return None
    _weapon_types_list = WeakPointer(caller)
    _weapon_types_event_id = event_id
    _last_accuracy_menu_on = _accuracy_on_for_menu()
    if _last_accuracy_menu_on:
        return None
    b_new = False
    try:
        b_new = bool(args.bNew)
    except Exception:
        pass
    try:
        with prevent_hooking_direct_calls():
            caller.AddListItem(event_id, str(caption), True, b_new)
    except Exception as ex:
        unrealsdk.logging.warning(f"{LOG} Could not gray out the weapon types menu row: {ex!r}")
        return None
    return Block


@hook(
    "WillowGame.WillowScrollingListDataProviderKeyboardMouseOptions:HandleClick",
    Type.PRE,
)
def on_options_click(
    _caller: UObject,
    args: WrappedStruct,
    _ret: object,
    _func: BoundFunction,
) -> tuple[type[Block], bool] | None:
    if _accuracy_on_for_menu():
        return None
    try:
        event_id = int(args.EventID)
        the_list = args.TheList
    except Exception:
        return None
    if _weapon_types_event_id is None or event_id != _weapon_types_event_id:
        return None
    if the_list is not _weapon_types_list():
        return None
    return Block, True


@hook(
    "WillowGame.WillowScrollingListDataProviderOptionsBase:HandleSpinnerChange",
    Type.POST_UNCONDITIONAL,
)
def on_options_spinner_change(
    _caller: UObject,
    _args: WrappedStruct,
    _ret: object,
    _func: BoundFunction,
) -> None:
    # The mod menu blocks HandleSpinnerChange, so a normal POST hook never runs.
    # Defer the redraw until the next options tick so the spinner can finish.
    if _last_accuracy_menu_on is None:
        return
    if _enabled(perfect_accuracy, False) == _last_accuracy_menu_on:
        return
    _request_weapon_types_refresh()


@hook("WillowGame.OptionsGFxMovie:OnTick", Type.POST)
def on_options_tick(
    _caller: UObject,
    _args: WrappedStruct,
    _ret: object,
    _func: BoundFunction,
) -> None:
    global _weapon_types_refresh_pending
    if not _weapon_types_refresh_pending:
        return
    _weapon_types_refresh_pending = False
    _sync_weapon_types_row(_enabled(perfect_accuracy, False))


def on_disable() -> None:
    global _pawn, _pools, _was_zoomed, _local_zoomed, _weapon_types_refresh_pending
    _weapon_types_refresh_pending = False
    _release_sway()
    _restore_spreads()
    _restore_recoil_now()
    _pawn = WeakPointer()
    _pools = []
    _was_zoomed = False
    _local_zoomed = False
    unrealsdk.logging.info(f"{LOG} Disabled.")


perfect_accuracy.on_change_anytime = _on_accuracy_changed

mod = build_mod(
    options=[
        constant_crosshair,
        crosshair_opacity,
        perfect_accuracy,
        accuracy_weapon_types,
        remove_recoil,
        remove_sway,
    ],
)
