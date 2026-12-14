"""Runtime data container stored on ``entry.runtime_data``.

Every platform reads its collaborators from here. Fields are filled in by
``__init__.async_setup_entry``; classes live in their own modules.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry

if TYPE_CHECKING:  # avoid import cycles
    from .controller import OpcomController
    from .coordinator import OpcomPriceCoordinator
    from .ledger import OpcomLedger
    from .settings import OpcomSettings


@dataclass
class OpcomRuntime:
    settings: "OpcomSettings"
    prices: "OpcomPriceCoordinator"
    controller: "OpcomController"
    ledger: "OpcomLedger"


type OpcomConfigEntry = ConfigEntry[OpcomRuntime]
