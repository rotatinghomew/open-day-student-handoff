"""从交换记录 JSON 装配服务，可选地回放合成观测。"""

import json
from pathlib import Path

from .service import OpenDayService
from .store import Store


def build_service(reference, clock=None, ingest_observations=False):
    store = Store(reference)
    service = OpenDayService(store, clock=clock)
    if ingest_observations:
        for raw in reference.get("observations", []):
            payload = dict(raw)
            received = payload.pop("reported_at", None)
            service.ingest_observation(payload, received_at=received)
    return service


def build_from_file(path, clock=None, ingest_observations=False):
    reference = json.loads(Path(path).read_text(encoding="utf-8"))
    return build_service(reference, clock=clock,
                         ingest_observations=ingest_observations)
