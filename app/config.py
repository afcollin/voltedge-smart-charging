"""Konfiguration via miljøvariabler (12-factor: konfigurationen ligger i miljøet, ikke i koden).

Hvert miljø (dev, staging, production) har sine egne værdier og hemmeligheder:
lokalt i .env, i CI som GitHub Secrets og i Azure som Key Vault-referencer.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    environment: Literal["dev", "test", "staging", "production"] = "dev"
    database_url: str = "sqlite:///./local.db"

    # To nøgler (mindste privilegium): ladestandere kan kun melde sessioner, målinger og fejl.
    # Driften kan oprette ladesteder, lave prognoser og læse events. Ingen standardværdier: fail closed.
    device_api_key: str = Field(min_length=8)
    operator_api_key: str = Field(min_length=8)

    notify_webhook_url: str | None = None
    log_level: str = "INFO"
    # Maks. kald pr. minut pr. klient på /api/v1. 0 slår begrænsningen fra.
    rate_limit_per_minute: int = Field(default=300, ge=0)
    # /metrics til Prometheus. Slået fra som standard, så driftsdata ikke udstilles offentligt i Azure.
    metrics_enabled: bool = False

    # Belastningsprognosen
    model_path: str = "models/load_forecast.joblib"
    weather_api_enabled: bool = False  # True: Open-Meteo. False: danske normaltemperaturer
    peak_threshold_ratio: float = Field(default=0.9, ge=0.5, le=1.0)
    peak_session_cap_kw: float = Field(default=11.0, ge=1.4, le=350.0)

    # Demodata: indlæser ladesteder og seks ugers historik, hvis databasen er tom
    seed_demo_data: bool = False
    demo_data_dir: str = "data/demo"

    @model_validator(mode="after")
    def keys_must_differ(self) -> Settings:
        if self.device_api_key == self.operator_api_key:
            raise ValueError("DEVICE_API_KEY og OPERATOR_API_KEY skal være forskellige")
        return self
