from dataclasses import dataclass
from pathlib import Path


@dataclass
class AppConfig:
    app_name: str
    root: Path
    values: list
