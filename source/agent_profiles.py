"""Request-local identity; no process-wide workspace or client switching."""
from contextvars import ContextVar
from contextlib import contextmanager
from dataclasses import replace
import hmac

identity = ContextVar('agentbox_profile', default='default')


@contextmanager
def use_profile(profile_id):
    token = identity.set(profile_id)
    try:
        yield
    finally:
        identity.reset(token)


def profiles(config):
    """Agent 1 (id "default") and the added agents, all with the same fields."""
    return config.agents()


def authenticate(config, token):
    for profile in profiles(config):
        if profile.get('enabled', True) and token and hmac.compare_digest(token.encode(), profile['token'].encode()):
            return profile['id']
    return None


def effective_config(config, profile_id):
    if profile_id == 'default':
        return config
    profile = next(p for p in config.agent_profiles if p['id'] == profile_id)
    return replace(config, **{key: profile[key] for key in
        ('workspace', 'access_mode', 'blender_host', 'blender_port', 'model')},
        bearer_token=profile['token'])
