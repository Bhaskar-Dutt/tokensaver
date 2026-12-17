"""The one spend guard every paid provider call passes."""

from tokensaver.providers.base import PaidProviderDisabled, Provider
from tokensaver.settings import Settings

REFUSAL = "paid providers are disabled while MAX_SPEND_USD=0"


def ensure_spend_allowed(provider: Provider, settings: Settings) -> None:
    """Refuse a paid provider while MAX_SPEND_USD is 0. Unpaid providers always pass.

    Above 0 the call is allowed: a real-money cap comes with the first real paid adapter.
    """
    if provider.paid and settings.max_spend_usd <= 0:
        raise PaidProviderDisabled(REFUSAL)
