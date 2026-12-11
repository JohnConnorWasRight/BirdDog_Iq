from __future__ import annotations

from pathlib import Path

# Snapshot for the optional offline sample: the generator has stopped, the ATS
# is back on utility, and the run latch is still sealed because reset was not pressed.
FAULT: dict[str, float] = {
    "EPO_OK": 1,
    "CRAH_Airflow_OK": 1,
    "ATS_On_Utility": 1,
    "Gen_Run_Latch": 1,
    "Generator_Running": 0,
    "Gen_Reset_PB": 0,
    "Chiller_Permissive": 0,
    "Chilled_Water_Flow_OK": 1,
    "Source_Stable_DN": 0,
    "Source_Stable": 0,
    "Chiller_Ready": 0,
    "Chiller_Start_Cmd": 1,
    "Chiller_Run_Cmd": 0,
}

SAMPLES: dict[str, dict[str, str]] = {
    "rockwell": {
        "file": "chiller_permissive.L5X",
        "label": "Optional sample · Rockwell L5X",
        "vendor": "rockwell",
    },
    "siemens-scl": {
        "file": "chiller_permissive.scl",
        "label": "Optional sample · Siemens SCL",
        "vendor": "siemens",
    },
    "siemens-simatic": {
        "file": "chiller_permissive.simatic.xml",
        "label": "Optional sample · Siemens SimaticML",
        "vendor": "siemens",
    },
    "schneider": {
        "file": "chiller_permissive.xef",
        "label": "Optional sample · Schneider XEF",
        "vendor": "schneider",
    },
    "codesys-st": {
        "file": "chiller_permissive.st",
        "label": "Optional sample · CODESYS ST",
        "vendor": "codesys",
    },
    "codesys-plcopen": {
        "file": "chiller_permissive.plcopen.xml",
        "label": "Optional sample · CODESYS PLCopen",
        "vendor": "codesys",
    },
    "codesys-exp": {
        "file": "chiller_permissive.exp",
        "label": "Optional sample · CODESYS EXP",
        "vendor": "codesys",
    },
}


def samples_dir() -> Path:
    return Path(__file__).resolve().parent / "samples"


def fault_history(end_ms: int) -> list[tuple[int, str, float]]:
    """Historian rows for the optional sample. A real plant never gets these."""
    rows: list[tuple[int, str, float]] = []
    step = 0
    ago = 12.0
    while ago >= 0:
        stamp = end_ms - int(ago * 60_000)
        row = {
            "EPO_OK": 1,
            "Chilled_Water_Flow_OK": 1,
            "Gen_Reset_PB": 0,
            "Chiller_Permissive": 0,
            "Source_Stable_DN": 0,
            "Source_Stable": 0,
            "Chiller_Ready": 0,
            "Chiller_Run_Cmd": 0,
            "CRAH_Airflow_OK": 1 if ago <= 8 else 0,
            "Generator_Running": 1 if 3 < ago <= 8 else 0,
            "Gen_Run_Latch": 1 if ago <= 8 else 0,
            "ATS_On_Utility": 1 if ago <= 3 else 0,
            "Chiller_Start_Cmd": 1 if ago <= 1 else 0,
        }
        for tag, value in row.items():
            rows.append((stamp, tag, float(value)))
        step += 1
        ago = 12 - step * 0.5
    return rows
