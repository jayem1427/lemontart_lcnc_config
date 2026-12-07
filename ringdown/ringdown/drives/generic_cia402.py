"""Fallback profile for any CiA402 servo drive in CSP.

Only standard objects are used, so monitoring, arming, jogging and test moves
work. There is no gain map: vendor gain objects are not standardised, so
tuning reports "no gain map for this drive" until a real profile is added
(see docs/ADDING_A_DRIVE.md).
"""

from __future__ import annotations

from ..contracts import PdoEntry
from .base import DiInput, DriveProfile, standard_cia402_params


class GenericCia402(DriveProfile):
    id = "generic-cia402"
    name = "Generic CiA402 drive (monitor and jog only)"

    vendor_id = None
    product_codes = ()

    rx_pdos = (
        PdoEntry(0x6040, 0, 16, "controlword"),
        PdoEntry(0x607A, 0, 32, "target_position"),
        PdoEntry(0x6060, 0, 8, "modes_of_operation"),
    )
    tx_pdos = (
        PdoEntry(0x6041, 0, 16, "statusword"),
        PdoEntry(0x6061, 0, 8, "modes_display"),
        PdoEntry(0x6064, 0, 32, "position_actual"),
        PdoEntry(0x606C, 0, 32, "velocity_actual"),
        PdoEntry(0x6077, 0, 16, "torque_actual"),
        PdoEntry(0x60F4, 0, 32, "following_error"),
        PdoEntry(0x60FD, 0, 32, "digital_inputs"),
    )
    startup_sdos = ()

    params = tuple(standard_cia402_params())
    tuning = None

    # CiA402 0x60FD: bit 0 negative limit, 1 positive limit, 2 home switch,
    # bits 16.. manufacturer inputs.
    di_inputs = (
        DiInput(0, "NEG LIMIT"),
        DiInput(1, "POS LIMIT"),
        DiInput(2, "HOME"),
        DiInput(16, "DI1"),
        DiInput(17, "DI2"),
        DiInput(18, "DI3"),
        DiInput(19, "DI4"),
    )

    notes = (
        "Standard objects only. Add a drive profile with a gain map to tune "
        "this drive."
    )

    def match(self, vendor_id: int, product_code: int, revision: int = 0) -> int:
        return 1  # lowest score: any specific profile wins


PROFILE = GenericCia402()
