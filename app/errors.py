"""Exceptions métier. Chaque refus de politique porte un code stable, utilisé
par le journal d'audit et par les tests."""


class EntrepreneurError(Exception):
    """Erreur de base."""


class PolicyViolation(EntrepreneurError):
    """Opération refusée par une règle indépendante du modèle IA."""

    def __init__(self, code: str, message: str, **details):
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message
        self.details = details


class InsufficientFunds(PolicyViolation):
    def __init__(self, message: str, **details):
        super().__init__("insufficient_funds", message, **details)


class PermissionDenied(PolicyViolation):
    def __init__(self, message: str, **details):
        super().__init__("permission_denied", message, **details)


class EmergencyStop(PolicyViolation):
    def __init__(self, message: str = "Arrêt d'urgence actif : aucune opération autonome autorisée."):
        super().__init__("emergency_stop", message)


class DuplicateTransaction(PolicyViolation):
    def __init__(self, message: str, **details):
        super().__init__("duplicate_transaction", message, **details)


class ValidationError(PolicyViolation):
    def __init__(self, message: str, **details):
        super().__init__("validation_error", message, **details)


class ConfigError(EntrepreneurError):
    """Configuration invalide ou interdite."""


class EnvironmentMismatch(EntrepreneurError):
    """Tentative d'utiliser une base d'un autre environnement (live/simulation/test)."""


class LLMUnavailable(EntrepreneurError):
    """L'API du modèle est indisponible ou a renvoyé une erreur."""


class LLMNotConfigured(EntrepreneurError):
    """Aucune clé API / aucun client IA configuré."""
