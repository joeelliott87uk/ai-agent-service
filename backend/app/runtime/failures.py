from dataclasses import dataclass

# How long to wait before each retry of a request that failed for a reason that usually passes by itself.
# After the last one the run is paused, with its work saved, instead of failed.
RETRY_DELAYS = (5, 20, 60)

CREDIT_CODES = {"insufficient_quota", "billing_hard_limit_reached", "billing_not_active", "insufficient_funds"}
CONNECTION_WORDS = ("connect", "timeout", "timed out", "remoteprotocol", "readerror", "network", "disconnected")


@dataclass(frozen=True)
class Failure:
    kind: str  # credits, rate_limit, unavailable, auth or unknown
    text: str  # what to tell the user, in a sentence
    retry: bool  # worth trying again after a short wait


def status_of(error):
    status = getattr(error, "status_code", None)

    if status is None:
        status = getattr(getattr(error, "response", None), "status_code", None)

    if status is None:  # some libraries carry the HTTP status as a number called code, with no response attached
        code = getattr(error, "code", None)
        status = code if isinstance(code, int) and not isinstance(code, bool) and 400 <= code <= 599 else None

    return status if isinstance(status, int) else None


def classify_failure(error):
    """Turns whatever a model provider raised into something the run can act on, without needing to import any provider."""
    status = status_of(error)
    code = str(getattr(error, "code", "") or "").lower()
    name = type(error).__name__.lower()
    message = str(error).lower()

    if status == 402 or code in CREDIT_CODES or "insufficient_quota" in message or "credit balance is too low" in message:
        return Failure("credits", "The model provider says the account is out of credit or over its spending limit. Top up or raise the limit.", False)

    if status in (401, 403):
        return Failure("auth", "The model provider rejected the API key. Check the key in the .env file.", False)

    if status == 429:
        return Failure("rate_limit", "The model provider is rate limiting requests, or the quota is used up. Check usage and billing.", True)

    if status is not None and status >= 500:
        return Failure("unavailable", f"The model provider is having problems (error {status}).", True)

    if isinstance(error, (ConnectionError, TimeoutError)) or any(word in name or word in message for word in CONNECTION_WORDS):
        return Failure("unavailable", "The connection to the model provider failed. Check the internet connection.", True)

    # Anything else is a bug or something unforeseen: it is raised, not paused, and never shown to the user as text
    return Failure("unknown", "The model request failed unexpectedly. The server log has the details.", False)
