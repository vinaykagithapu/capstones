import dataclasses
from pathlib import Path

import pytest

from app.agent import build_agent
from app.config import load_config


@pytest.fixture()
def agent(tmp_path: Path):
    config = dataclasses.replace(load_config(), trace_dir=tmp_path / "traces")
    return build_agent(config)


@pytest.fixture()
def config(tmp_path: Path):
    return dataclasses.replace(load_config(), trace_dir=tmp_path / "traces")
