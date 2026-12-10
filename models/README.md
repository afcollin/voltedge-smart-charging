# Trænede modeller

`load_forecast.joblib` laves med `python -m ml.train --gem-model` og indlæses af `app/ml_adapter.py`, når API'et
starter. Mangler filen, bruger prognosen fallback (sæsonbaseret gennemsnit). `/health` viser, hvilken version der
kører.

Formål, resultater og begrænsninger står i [docs/modelkort.md](../docs/modelkort.md). Kontrakten for filen står i
docstringen i `app/ml_adapter.py`.
