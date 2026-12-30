"""Provider package with lazy public re-exports.

Importing a provider submodule initialises this package first. Eagerly importing
every implementation here would let a submodule that asks for a base class or a
sibling re-enter the package while it is still initialising, so the public names
are resolved on first access instead.
"""

from importlib import import_module

_EXPORTS = {
    "PLAN_STEPS": ("arm.providers.base", "PLAN_STEPS"),
    "BuildResult": ("arm.providers.base", "BuildResult"),
    "Provider": ("arm.providers.base", "Provider"),
    "ProviderError": ("arm.providers.base", "ProviderError"),
    "DryRunProvider": ("arm.providers.dry_run", "DryRunProvider"),
    "GeminiProvider": ("arm.providers.gemini", "GeminiProvider"),
    "OpenCodeProvider": ("arm.providers.opencode", "OpenCodeProvider"),
    "RegistryProvider": ("arm.providers.registry_provider", "RegistryProvider"),
}

__all__ = list(_EXPORTS)


def __getattr__(name: str):
    try:
        module_name, attribute = _EXPORTS[name]
    except KeyError:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from None
    value = getattr(import_module(module_name), attribute)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
