"""Unit tests for the Google OIDC login gate in app.py."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_core_calculations import load_app_symbols


class StopSentinel(RuntimeError):
    pass


class FakeUser(dict):
    def __init__(self, is_logged_in=False, **claims):
        super().__init__(claims)
        self.is_logged_in = is_logged_in


def _make_st(secrets=None, user=None):
    events = []

    def stop():
        events.append(("stop",))
        raise StopSentinel()

    def button(label, **kwargs):
        events.append(("button", label, kwargs.get("on_click")))
        return False

    st = SimpleNamespace(
        secrets=secrets if secrets is not None else {},
        user=user if user is not None else FakeUser(is_logged_in=False),
        subheader=lambda text: events.append(("subheader", text)),
        info=lambda text: events.append(("info", text)),
        warning=lambda text: events.append(("warning", text)),
        error=lambda text: events.append(("error", text)),
        button=button,
        login=lambda: events.append(("login",)),
        logout=lambda: events.append(("logout",)),
        stop=stop,
    )
    return st, events


def _load_gate(st_mock):
    import os
    import re

    ns = load_app_symbols(
        "get_app_secret",
        "_parse_allowed_user_emails",
        "_has_oidc_auth_config",
        "_read_oidc_claim",
        "enforce_google_login",
    )
    ns["os"] = os
    ns["re"] = re
    ns["st"] = st_mock
    return ns


def test_parse_allowed_user_emails_supports_list_and_string():
    st, _ = _make_st()
    ns = _load_gate(st)
    parse = ns["_parse_allowed_user_emails"]
    assert parse(None) == frozenset()
    assert parse("") == frozenset()
    assert parse([" Owner@Example.com ", "", "Second@example.com"]) == frozenset(
        {"owner@example.com", "second@example.com"}
    )
    assert parse("Owner@Example.com, second@example.com; third@example.com") == frozenset(
        {"owner@example.com", "second@example.com", "third@example.com"}
    )


def test_login_gate_noop_when_oidc_not_configured(monkeypatch):
    monkeypatch.delenv("allowed_user_emails", raising=False)
    monkeypatch.delenv("ALLOWED_USER_EMAILS", raising=False)
    st, events = _make_st(secrets={})
    ns = _load_gate(st)
    assert ns["enforce_google_login"]() is False
    assert events == []


def test_login_gate_fails_closed_when_auth_missing_allowlist(monkeypatch):
    monkeypatch.delenv("allowed_user_emails", raising=False)
    monkeypatch.delenv("ALLOWED_USER_EMAILS", raising=False)
    st, events = _make_st(secrets={"auth": {"client_id": "id", "client_secret": "sec"}})
    ns = _load_gate(st)
    with pytest.raises(StopSentinel):
        ns["enforce_google_login"]()
    assert events[0][0] == "error"
    assert events[-1][0] == "stop"


def test_login_gate_fails_closed_when_allowlist_missing_auth():
    st, events = _make_st(secrets={"allowed_user_emails": ["owner@example.com"]})
    ns = _load_gate(st)
    with pytest.raises(StopSentinel):
        ns["enforce_google_login"]()
    assert events[0][0] == "error"
    assert events[-1][0] == "stop"


def test_login_gate_prompts_unauthenticated_visitor():
    st, events = _make_st(
        secrets={
            "auth": {"client_id": "id"},
            "allowed_user_emails": ["owner@example.com"],
        },
        user=FakeUser(is_logged_in=False),
    )
    ns = _load_gate(st)
    with pytest.raises(StopSentinel):
        ns["enforce_google_login"]()
    buttons = [e for e in events if e[0] == "button"]
    assert len(buttons) == 1 and buttons[0][2] is st.login
    assert events[-1][0] == "stop"


@pytest.mark.parametrize(
    "user",
    [
        FakeUser(is_logged_in=True, email="stranger@example.com", email_verified=True),
        FakeUser(is_logged_in=True, email="owner@example.com", email_verified=False),
        FakeUser(is_logged_in=True, email=""),
    ],
)
def test_login_gate_blocks_unauthorized_or_unverified_account(user):
    st, events = _make_st(
        secrets={
            "auth": {"client_id": "id"},
            "allowed_user_emails": ["owner@example.com"],
        },
        user=user,
    )
    ns = _load_gate(st)
    with pytest.raises(StopSentinel):
        ns["enforce_google_login"]()
    assert any(e[0] == "warning" for e in events)
    buttons = [e for e in events if e[0] == "button"]
    assert len(buttons) == 1 and buttons[0][2] is st.logout
    assert events[-1][0] == "stop"


def test_login_gate_allows_verified_allowlisted_account(monkeypatch):
    monkeypatch.delenv("allowed_user_emails", raising=False)
    monkeypatch.delenv("ALLOWED_USER_EMAILS", raising=False)
    st, events = _make_st(
        secrets={
            "auth": {"client_id": "id"},
            "allowed_user_emails": "owner@example.com, backup@example.com",
        },
        user=FakeUser(is_logged_in=True, email=" OWNER@Example.COM ", email_verified=True),
    )
    ns = _load_gate(st)
    assert ns["enforce_google_login"]() is True
    assert events == []


def test_login_gate_runs_before_caches_sheets_shioaji_and_sidebar():
    source = (Path(__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8")
    gate_pos = source.index("_google_auth_enabled = enforce_google_login()")
    for marker in (
        "saved_config = load_config()",
        "apply_room_sheet_restore(GOOGLE_SCOPE_FIBO",
        "restore_shioaji_login()",
        "with st.sidebar:",
    ):
        assert gate_pos < source.index(marker), f"login gate must run before {marker}"
