"""Target-model facts the transform needs per PH-Navigator DataTable.

This is knowledge of the *target* document (row model, id prefix, option-list
keys, attachment-registry key), read from the code it names. It holds no
source column names; those live in the map file.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from features.heat_pumps.models import (
    HeatPumpIndoorEquipRow,
    HeatPumpIndoorUnitRow,
    HeatPumpOutdoorEquipRow,
    HeatPumpOutdoorUnitRow,
)
from features.project_document.document import (
    ApertureInstallTypeRow,
    ApplianceRow,
    ElectricHeaterRow,
    FanRow,
    HotWaterHeaterRow,
    HotWaterTankRow,
    ProjectDocumentTables,
    PumpRow,
    RoomRow,
    RowWithCustomFields,
    SpaceTypeRow,
    ThermalBridgeRow,
    VentilatorRow,
)

_HP_OPTION_KEYS = {
    "manufacturer": "heat_pumps.manufacturer",
    "system_family": "heat_pumps.system_family",
    "refrigerant": "heat_pumps.refrigerant",
    "model_type": "heat_pumps.model_type",
    "install_type": "heat_pumps.install_type",
}


@dataclass(frozen=True)
class TargetTable:
    """One FieldDef-capable target table.

    ``label`` is the validation label (the ``<label>.<field>`` option-list
    prefix and status key); ``path`` is the ``target_table_path`` a linked
    record field uses; ``asset_key`` is the table key in
    ``features.assets.registry``. ``equipment`` marks tables whose custom
    single-select option lists are keyed inconsistently in the target, so the
    transform maps custom selects there to short text instead.
    """

    name: str
    label: str
    path: tuple[str, ...]
    prefix: str
    row_model: type[RowWithCustomFields]
    envelope: Callable[[ProjectDocumentTables], Any]
    equipment: bool
    asset_key: str
    ulid_ids: bool = False
    option_keys: dict[str, str] = field(default_factory=dict)

    def option_key(self, field_key: str) -> str:
        return self.option_keys.get(field_key, f"{self.label}.{field_key}")

    def is_typed(self, field_key: str) -> bool:
        """Typed row column, as opposed to a value in ``custom_values``/``custom_links``."""
        return field_key in self.row_model.model_fields and field_key not in {"custom_values", "custom_links"}


TARGET_TABLES: dict[str, TargetTable] = {
    t.name: t
    for t in (
        TargetTable("rooms", "rooms", ("rooms",), "rm", RoomRow, lambda t: t.rooms, False, "rooms"),
        TargetTable(
            "space_types",
            "space_types",
            ("space_types",),
            "st",
            SpaceTypeRow,
            lambda t: t.space_types,
            False,
            "space_types",
        ),
        TargetTable(
            "thermal_bridges",
            "thermal_bridges",
            ("thermal_bridges",),
            "tb",
            ThermalBridgeRow,
            lambda t: t.thermal_bridges,
            False,
            "thermal_bridges",
            option_keys={"thermal_bridge_type": "thermal_bridges.type"},
        ),
        TargetTable(
            "aperture_install_types",
            "aperture_install_types",
            ("aperture_install_types",),
            "apit",
            ApertureInstallTypeRow,
            lambda t: t.aperture_install_types,
            False,
            "aperture_install_types",
        ),
        TargetTable(
            "ventilators",
            "ventilators",
            ("equipment", "ervs"),
            "vent",
            VentilatorRow,
            lambda t: t.equipment.ervs,
            True,
            "ventilators",
        ),
        TargetTable(
            "fans",
            "fans",
            ("equipment", "fans"),
            "fan",
            FanRow,
            lambda t: t.equipment.fans,
            True,
            "fans",
            option_keys={"fan_type": "fans.type"},
        ),
        TargetTable(
            "pumps",
            "pumps",
            ("equipment", "pumps"),
            "pmp",
            PumpRow,
            lambda t: t.equipment.pumps,
            True,
            "pumps",
        ),
        TargetTable(
            "hot_water_tanks",
            "hot_water_tanks",
            ("equipment", "hot_water_tanks"),
            "hwt",
            HotWaterTankRow,
            lambda t: t.equipment.hot_water_tanks,
            True,
            "hot_water_tanks",
            option_keys={"tank_type": "hot_water_tanks.type"},
        ),
        TargetTable(
            "hot_water_heaters",
            "hot_water_heaters",
            ("equipment", "hot_water_heaters"),
            "hwh",
            HotWaterHeaterRow,
            lambda t: t.equipment.hot_water_heaters,
            True,
            "hot_water_heaters",
            option_keys={"heater_type": "hot_water_heaters.type"},
        ),
        TargetTable(
            "appliances",
            "appliances",
            ("equipment", "appliances"),
            "appl",
            ApplianceRow,
            lambda t: t.equipment.appliances,
            True,
            "appliances",
            option_keys={"appliance_type": "appliances.type"},
        ),
        TargetTable(
            "electric_heaters",
            "electric_heaters",
            ("equipment", "electric_heaters"),
            "heatr",
            ElectricHeaterRow,
            lambda t: t.equipment.electric_heaters,
            True,
            "electric_heaters",
        ),
        TargetTable(
            "heat_pumps_outdoor_equip",
            "heat_pumps_outdoor_equip",
            ("equipment", "heat_pumps", "outdoor_equip"),
            "hpoe",
            HeatPumpOutdoorEquipRow,
            lambda t: t.equipment.heat_pumps.outdoor_equip,
            True,
            "heat_pump_outdoor_equip",
            ulid_ids=True,
            option_keys=_HP_OPTION_KEYS,
        ),
        TargetTable(
            "heat_pumps_indoor_equip",
            "heat_pumps_indoor_equip",
            ("equipment", "heat_pumps", "indoor_equip"),
            "hpie",
            HeatPumpIndoorEquipRow,
            lambda t: t.equipment.heat_pumps.indoor_equip,
            True,
            "heat_pump_indoor_equip",
            ulid_ids=True,
            option_keys=_HP_OPTION_KEYS,
        ),
        TargetTable(
            "heat_pumps_outdoor_units",
            "heat_pumps_outdoor_units",
            ("equipment", "heat_pumps", "outdoor_units"),
            "hpou",
            HeatPumpOutdoorUnitRow,
            lambda t: t.equipment.heat_pumps.outdoor_units,
            True,
            "heat_pump_outdoor_units",
            ulid_ids=True,
        ),
        TargetTable(
            "heat_pumps_indoor_units",
            "heat_pumps_indoor_units",
            ("equipment", "heat_pumps", "indoor_units"),
            "hpiu",
            HeatPumpIndoorUnitRow,
            lambda t: t.equipment.heat_pumps.indoor_units,
            True,
            "heat_pump_indoor_units",
            ulid_ids=True,
        ),
    )
}

TARGET_BY_PATH: dict[tuple[str, ...], TargetTable] = {t.path: t for t in TARGET_TABLES.values()}
