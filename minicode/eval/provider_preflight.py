"""Offline service-contract admission; configuration is not capability proof."""
from datetime import date
import re
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from minicode.runtime.experiment_budget import PriceSnapshot


class ProviderContract(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True, strict=True)
    verified: bool = False
    source: str
    provider: str
    model: str
    base_url: str
    billing_provider: str
    resolved_model: str
    usage_schema: str
    output_limit_parameter: str
    reasoning_in_output: bool
    cached_in_input: bool
    context_window_tokens: int = Field(ge=1)
    max_output_tokens: int = Field(ge=1)
    input_bound_source: str


class PricingApproval(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True, strict=True)
    verified: bool = False
    source: str
    provider: str
    model: str
    base_url: str
    billing_provider: str
    price_version: str
    price_source: str
    billing_unit: str
    no_additional_charges: bool = False


def known(value):
    return (isinstance(value, str) and bool(value.strip())
        and value.strip().upper() not in {'UNKNOWN', 'MISSING', 'TODO', 'TBD', 'NOT_VERIFIED',
            'REQUIRES_EXPLICIT_MODEL', 'PLACEHOLDER'})


def parameter_check(config):
    """Never echo URLs or configuration errors containing potential secrets."""
    if not known(config.model) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]*', config.model):
        return dict(status='FAIL', evidence='provider_model_missing_or_invalid')
    try:
        url = urlsplit(config.base_url)
        host = (url.hostname or '').lower()
        port = url.port
        if (url.scheme != 'https' or not host or url.username is not None or url.password is not None
                or '?' in config.base_url or '#' in config.base_url
                or any(c.isspace() for c in config.base_url) or '\\' in config.base_url
                or host.endswith(('.invalid', '.example', '.test', '.localhost'))
                or host in {'localhost', 'example.com', 'example.org', 'example.net'}
                or host.endswith(('.example.com', '.example.org', '.example.net'))
                or url.path not in {'', '/', '/v1', '/v1/', '/coding/v1', '/coding/v1/'}) :
            raise ValueError()
        if config.provider == 'kimi_code' and (host != 'api.kimi.com'
                or port not in {None, 443} or url.path.rstrip('/') != '/coding/v1'):
            raise ValueError()
        if config.provider not in {'claude', 'kimi_code'}:
            raise ValueError()
        if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', config.api_key_env):
            raise ValueError()
    except (ValueError, TypeError):
        return dict(status='FAIL', evidence='provider_endpoint_or_adapter_invalid')
    contract = config.provider_contract
    if contract is None or not contract.verified or not all(known(v) for v in (
            contract.source, contract.billing_provider, contract.resolved_model)):
        return dict(status='NOT_VERIFIED', evidence='provider_model_mapping_contract_missing')
    if any(getattr(contract, key) != getattr(config, key) for key in ('provider', 'model', 'base_url')):
        return dict(status='FAIL', evidence='provider_contract_identity_mismatch')
    return dict(status='PASS', evidence=contract.source, scope='REVIEWED_SERVICE_CONTRACT_ONLY')


def usage_check(config):
    contract = config.provider_contract
    if parameter_check(config)['status'] != 'PASS' or contract is None:
        return dict(status='NOT_VERIFIED', evidence='provider_usage_contract_missing')
    if (contract.usage_schema != 'openai_compatible' or not contract.reasoning_in_output
            or not contract.cached_in_input or contract.output_limit_parameter != 'max_tokens'):
        return dict(status='FAIL', evidence='provider_usage_contract_unsupported')
    return dict(status='PASS', evidence=contract.source)


def token_contract_verified(config):
    c = config.provider_contract
    return bool(usage_check(config)['status'] == 'PASS' and c is not None
        and config.request_bound_verified and config.request_input_tokens_upper_bound
        and known(config.request_bound_source) and config.request_bound_source == c.input_bound_source
        and config.max_output_tokens_per_request <= c.max_output_tokens
        and config.request_input_tokens_upper_bound + config.max_output_tokens_per_request <= c.context_window_tokens
        and config.request_input_tokens_upper_bound + config.max_output_tokens_per_request
            <= min(config.max_total_tokens_per_trial, config.total_max_tokens))


def price_check(config):
    try:
        if config.price_snapshot is None:
            raise ValueError('price_snapshot_missing')
        p = PriceSnapshot(**config.price_snapshot)
        if (p.provider != config.provider or p.model != config.model or p.currency != 'USD'
                or p.reasoning_rule != 'included_in_output'):
            raise ValueError('price_identity_currency_or_usage_mismatch')
        # Ledger's legacy fallback for cache is not proof of a complete price.
        if p.cached_per_million is None or 'reasoning_rule' not in config.price_snapshot:
            raise ValueError('complete_cache_or_reasoning_price_missing')
        if date.fromisoformat(p.effective_date) > date.today():
            raise ValueError('price_not_effective')
        approval = config.pricing_approval
        if (approval is None or not approval.verified or not known(approval.source)
                or parameter_check(config)['status'] != 'PASS'):
            return dict(status='NOT_VERIFIED', evidence='price_contract_not_reviewed')
        if (any(getattr(approval, k) != getattr(config, k) for k in ('provider', 'model', 'base_url'))
                or approval.billing_provider != config.provider_contract.billing_provider
                or not known(approval.billing_provider) or not known(p.source) or not known(p.version)
                or approval.price_version != p.version or approval.price_source != p.source
                or approval.billing_unit != 'per_million_tokens' or not approval.no_additional_charges):
            raise ValueError('price_contract_mismatch_or_additional_charges')
        if usage_check(config)['status'] != 'PASS':
            raise ValueError('provider_usage_contract_unsupported')
        return dict(status='PASS', evidence=approval.source, price_version=p.version,
            scope='LOCAL_ESTIMATED_AND_REPORTED_USAGE_COST_ONLY')
    except (ValueError, TypeError):
        return dict(status='FAIL', evidence='complete_supported_price_snapshot_required')
