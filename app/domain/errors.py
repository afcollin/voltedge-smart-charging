"""Brud på forretningsregler i Load Management. API'et oversætter dem til HTTP-statuskoder."""

from __future__ import annotations


class DomainError(Exception):
    """Basisklasse for brud på forretningsregler."""


class InvalidValue(DomainError):
    """En værdi kan ikke være fysisk korrekt, fx negativ effekt eller en breddegrad over 90."""


class SiteNotFound(DomainError):
    """Der findes intet ladested med det angivne id."""


class SiteAlreadyExists(DomainError):
    """Et ladested med samme id er allerede registreret."""


class ChargePointNotFound(DomainError):
    """Ladestanderen hører ikke til ladestedet."""


class ChargePointUnavailable(DomainError):
    """Ladestanderen er i brug eller i fejl og kan ikke starte en ny session."""


class SessionNotFound(DomainError):
    """Der er ingen aktiv ladesession med det angivne id på ladestedet."""


class SiteAtCapacity(DomainError):
    """Nettilslutningen kan ikke give en ny session minimumseffekten uden at overskride kapaciteten."""
