import copy
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.core.config import load_risk, load_strategy  # noqa: E402


@pytest.fixture
def scfg():
    return copy.deepcopy(load_strategy())


@pytest.fixture
def rcfg():
    return copy.deepcopy(load_risk())
