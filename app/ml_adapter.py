"""Adapter, der indlæser den trænede belastningsmodel og opfylder porten LoadForecastModel.

Modelfilen laves af træningspipelinen i ml/ og er en joblib-fil med en ordbog:

    {
        "pipeline": <scikit-learn-model med predict()>,
        "version": "lf-2026-12-10",          # vises i API-svaret og i events
        "features": [...],                    # skal være lig app.domain.forecasting.FEATURES
        "metrics": {"mae_kw": ..., ...},      # evaluering på testdata (dokumenteret i modelkortet)
    }

joblib bruger pickle, så kun modelfiler fra vores eget repository/image må indlæses (aldrig fra brugere).
Mangler filen, eller passer featurekontrakten ikke, returneres None, og prognosen bruger fallback.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from app.domain.forecasting import FEATURES, LoadForecastModel

logger = logging.getLogger(__name__)


class JoblibLoadForecastModel:
    def __init__(self, pipeline: Any, version: str) -> None:
        self._pipeline = pipeline
        self.version = version

    def predict(self, rows: Sequence[Sequence[float]]) -> Sequence[float]:
        return [float(value) for value in self._pipeline.predict(rows)]


def load_model(path: str | Path) -> LoadForecastModel | None:
    path = Path(path)
    if not path.exists():
        logger.info("Ingen ML-model fundet – prognoser bruger fallback", extra={"path": str(path)})
        return None
    try:
        import joblib  # importeres først her, så API'et kan køre uden ML-pakkerne

        bundle = joblib.load(path)
        if tuple(bundle["features"]) != FEATURES:
            raise ValueError("Modellens features matcher ikke FEATURES i app/domain/forecasting.py")
        model = JoblibLoadForecastModel(bundle["pipeline"], str(bundle["version"]))
        logger.info("ML-model indlæst", extra={"model_version": model.version})
        return model
    except Exception:  # en defekt modelfil må ikke forhindre API'et i at starte
        logger.exception("Kunne ikke indlæse ML-modellen – prognoser bruger fallback")
        return None
