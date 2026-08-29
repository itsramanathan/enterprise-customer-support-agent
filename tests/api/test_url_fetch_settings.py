"""The §14.10 crawl settings, fail-closed at `Settings` construction
(TASK-0014.4). Same discipline as `test_knowledge_config_fields.py`: a
value outside its stated range is REFUSED, never clamped to the nearest
legal one — a clamped `KNOWLEDGE_CRAWL_MAX_REDIRECTS=50` would silently
run a 5-hop policy while its operator believed otherwise.

**Documented deviation from §14.10's letter, for .1's owner to accept or
revise.** §14.10 says an absent `KNOWLEDGE_CRAWL_CONTACT` "fails Settings
construction". Implemented literally that would make `Settings()` itself
unconstructible everywhere in this repo — the repo-root `.env` does not
set the variable, `.env`/`.env.example`/`tests/api/conftest.py` are
outside TASK-0014.4's `owned_paths`, and every one of the suite's many
`Settings(session_secret=...)` call sites would raise. This is the same
situation `test_knowledge_config_fields.py`'s docstring records for
`knowledge_embedding_provider` ("a documented deviation from the literal
'unset provider -> refuses to start' reading"), and it is resolved the
same way: the field defaults to `""`, and the requirement is enforced
where the contact is actually consumed — `crawl_user_agent`, which every
fetcher construction routes through, refuses an empty contact rather than
sending an unattributed crawler. The proof node §14.11 binds is named
`test_contact_is_required_for_the_user_agent`, not "...for Settings".
"""
from __future__ import annotations

import pytest

from enterprise_support_agent.adapters.knowledge.safe_http_fetcher import (
    crawl_user_agent,
    safe_http_fetcher_for,
)
from enterprise_support_agent.api.config import Settings

SECRET = "a" * 32


def _settings(**overrides: object) -> Settings:
    return Settings(session_secret=SECRET, **overrides)  # type: ignore[arg-type]


def test_crawl_settings_fail_closed() -> None:
    """Every §14.10 knob refuses outside its stated range, and the
    documented defaults are what an unconfigured deployment gets."""
    defaults = _settings()
    assert defaults.knowledge_crawl_user_agent == "EnterpriseSupportAgent-Crawler/1.0"
    assert defaults.knowledge_crawl_max_redirects == 5
    assert defaults.knowledge_crawl_max_body_bytes == 10_485_760
    assert defaults.knowledge_crawl_connect_timeout_s == 10
    assert defaults.knowledge_crawl_read_timeout_s == 20
    assert defaults.knowledge_crawl_sitemap_max_depth == 2

    # max_redirects must be 1..5 — refused, never clamped.
    with pytest.raises(ValueError, match="knowledge_crawl_max_redirects"):
        _settings(knowledge_crawl_max_redirects=0)
    with pytest.raises(ValueError, match="knowledge_crawl_max_redirects"):
        _settings(knowledge_crawl_max_redirects=50)

    with pytest.raises(ValueError, match="knowledge_crawl_max_body_bytes"):
        _settings(knowledge_crawl_max_body_bytes=0)

    with pytest.raises(ValueError, match="knowledge_crawl_connect_timeout_s"):
        _settings(knowledge_crawl_connect_timeout_s=0)
    with pytest.raises(ValueError, match="knowledge_crawl_read_timeout_s"):
        _settings(knowledge_crawl_read_timeout_s=-1)

    # sitemap depth must be 1..2 (§14.8).
    with pytest.raises(ValueError, match="knowledge_crawl_sitemap_max_depth"):
        _settings(knowledge_crawl_sitemap_max_depth=0)
    with pytest.raises(ValueError, match="knowledge_crawl_sitemap_max_depth"):
        _settings(knowledge_crawl_sitemap_max_depth=3)

    # A blank User-Agent is refused too: §14.10 states it non-empty, and an
    # empty UA is indistinguishable on the wire from an unattributed one.
    with pytest.raises(ValueError, match="knowledge_crawl_user_agent"):
        _settings(knowledge_crawl_user_agent="   ")


def test_contact_is_required_for_the_user_agent() -> None:
    """§14.10: the User-Agent is `f"{ua} (+{contact})"`, and an absent
    contact refuses rather than sending an unattributed crawler — "an
    unattributed crawler with no way to be contacted is what gets a
    netblock banned" (§14.7). Enforced at the one place the contact is
    consumed; see this module's docstring for why not at `Settings`."""
    with pytest.raises(ValueError, match="knowledge_crawl_contact"):
        crawl_user_agent(_settings())
    with pytest.raises(ValueError, match="knowledge_crawl_contact"):
        crawl_user_agent(_settings(knowledge_crawl_contact="   "))

    configured = _settings(knowledge_crawl_contact="ops@example.test")
    assert crawl_user_agent(configured) == (
        "EnterpriseSupportAgent-Crawler/1.0 (+ops@example.test)"
    )


def test_the_fetcher_factory_refuses_to_construct_without_a_contact() -> None:
    """Review defect D3, and the owner decision that resolves this
    module's documented deviation: the contact check stays in
    `crawl_user_agent`, but `safe_http_fetcher_for` calls it EAGERLY, so
    no fetcher object can exist without a contact. "Enforced at first
    use" would leave a constructed fetcher that fails only once a crawl is
    already running; enforced at construction, the misconfiguration
    surfaces where an operator can still act on it. §14.10's wording is
    being revised to "fails at fetcher construction; Settings stays
    lazy" by 0014.1's owner."""
    with pytest.raises(ValueError, match="knowledge_crawl_contact"):
        safe_http_fetcher_for(_settings())

    # And the same factory succeeds once the contact is configured — the
    # check must not be an unconditional refusal.
    fetcher = safe_http_fetcher_for(_settings(knowledge_crawl_contact="ops@example.test"))
    assert fetcher is not None


def test_env_var_names_are_the_contract_names(monkeypatch: pytest.MonkeyPatch) -> None:
    """The env names §14.10 enumerates are the names pydantic-settings
    actually reads — a field renamed without its env name changing would
    otherwise pass every other test in this file."""
    monkeypatch.setenv("KNOWLEDGE_CRAWL_USER_AGENT", "OtherCrawler/2.0")
    monkeypatch.setenv("KNOWLEDGE_CRAWL_CONTACT", "crawl@example.test")
    monkeypatch.setenv("KNOWLEDGE_CRAWL_MAX_REDIRECTS", "3")
    monkeypatch.setenv("KNOWLEDGE_CRAWL_MAX_BODY_BYTES", "4096")
    monkeypatch.setenv("KNOWLEDGE_CRAWL_CONNECT_TIMEOUT_S", "7")
    monkeypatch.setenv("KNOWLEDGE_CRAWL_READ_TIMEOUT_S", "9")
    monkeypatch.setenv("KNOWLEDGE_CRAWL_SITEMAP_MAX_DEPTH", "1")

    settings = _settings()
    assert settings.knowledge_crawl_user_agent == "OtherCrawler/2.0"
    assert settings.knowledge_crawl_contact == "crawl@example.test"
    assert settings.knowledge_crawl_max_redirects == 3
    assert settings.knowledge_crawl_max_body_bytes == 4096
    assert settings.knowledge_crawl_connect_timeout_s == 7
    assert settings.knowledge_crawl_read_timeout_s == 9
    assert settings.knowledge_crawl_sitemap_max_depth == 1
    assert crawl_user_agent(settings) == "OtherCrawler/2.0 (+crawl@example.test)"
