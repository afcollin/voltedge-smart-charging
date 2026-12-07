# Trænede modeller

`load_forecast.joblib` laves af træningspipelinen i `ml/` (se issue om ML-modellen) og indlæses af
`app/ml_adapter.py`, når API'et starter. Mangler filen, bruger prognosen fallback (sæsonbaseret gennemsnit).

Kontrakten for filen står i docstringen i `app/ml_adapter.py`.
