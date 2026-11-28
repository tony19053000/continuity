"""C9-03 acceptance: no code path can report an attested state without a
verified document.

`03_SECURITY_ACCESS.md` §7's rule is the one claim in this product that would be
easiest to make and hardest to catch. Nobody is going to notice a page that says
"TEE Verified" until it matters, and by then it will have been believed for
months.

So it is asserted two ways. Behaviourally: every route into
`attestation_state()` is tried, and only a real verifier accepting a real
document reaches `VERIFIED`. Structurally: over the module's source, so a future
path that returns the state from somewhere else fails here rather than shipping.
"""

from __future__ import annotations

import ast
import inspect
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from backend.security import attestation
from backend.security.attestation import (
    AttestationDocument,
    AttestationState,
    AttestationUnavailable,
    VerificationResult,
    attestation_state,
    describe,
    install_verifier,
)

MODULE = Path("backend/security/attestation.py")

#: Phrases that assert a hardware-backed state. Deliberately phrases rather than
#: the bare word "attested" — a variable named `attested` is not a claim, and a
#: scan that flagged it would be trained away rather than obeyed.
CLAIMS = (
    "tee verified",
    "tee: verified",
    "hardware attested",
    "hardware-attested",
    "enclave verified",
    "attestation verified",
    "running in an enclave",
)


@pytest.fixture(autouse=True)
def _no_verifier():
    """Every test starts from the real state: nothing installed."""
    install_verifier(None)
    yield
    install_verifier(None)


def _document(**overrides: object) -> AttestationDocument:
    defaults: dict[str, object] = {
        "raw": b"a plausible-looking document",
        "pcrs": {"PCR0": "7fb5" * 24, "PCR1": "235c" * 24, "PCR2": "0f0a" * 24},
        "issued_at": datetime.now(UTC),
        "module_id": "i-0123456789abcdef0-enc0123456789abcdef",
        "source": "test",
    }
    defaults.update(overrides)
    return AttestationDocument(**defaults)  # type: ignore[arg-type]


class _AlwaysAccepts:
    """A verifier that accepts anything — the strongest thing an attacker gets."""

    def verify(self, document: AttestationDocument) -> VerificationResult:
        return VerificationResult(
            state=AttestationState.VERIFIED, reason="accepted", document=document
        )


class _AlwaysRejects:
    def verify(self, document: AttestationDocument) -> VerificationResult:
        return VerificationResult(
            state=AttestationState.UNVERIFIABLE,
            reason="the signature did not check out",
            document=document,
        )


# --- The default, which is the current truth ------------------------------


def test_with_nothing_configured_the_state_is_not_configured() -> None:
    assert attestation_state() is AttestationState.NOT_CONFIGURED
    assert describe()["state"] == "not_configured"
    assert describe()["verifier_installed"] is False


def test_a_document_alone_is_not_an_attestation() -> None:
    """The case that matters. Having a document proves nothing about it."""
    assert attestation_state(_document()) is AttestationState.PENDING


def test_a_document_that_arrived_and_failed_is_not_the_same_as_none() -> None:
    """Collapsing the two would hide an enclave that is failing."""
    install_verifier(_AlwaysRejects())

    assert attestation_state(_document()) is AttestationState.UNVERIFIABLE
    assert attestation_state(None) is AttestationState.NOT_CONFIGURED


# --- Everything that must not reach VERIFIED ------------------------------


def test_a_verifier_alone_cannot_produce_a_verified_state() -> None:
    """Even the most permissive verifier needs a document to accept."""
    install_verifier(_AlwaysAccepts())

    assert attestation_state(None) is AttestationState.NOT_CONFIGURED
    assert describe()["state"] == "not_configured"


@pytest.mark.parametrize(
    ("overrides", "because"),
    [
        ({"pcrs": {}}, "missing measurements"),
        ({"pcrs": {"PCR0": "7fb5" * 24}}, "an incomplete measurement set"),
        ({"issued_at": None}, "no issue time"),
        (
            {"issued_at": datetime.now(UTC) - timedelta(hours=1)},
            "a document from an hour ago",
        ),
    ],
)
def test_a_malformed_or_stale_document_never_verifies(
    overrides: dict[str, object], because: str
) -> None:
    """Checked before the verifier, so a permissive one cannot wave them past."""
    install_verifier(_AlwaysAccepts())

    state = attestation_state(_document(**overrides))

    assert state is AttestationState.UNVERIFIABLE, because


def test_a_debug_mode_enclave_never_verifies() -> None:
    """AWS is explicit: a debug-mode enclave emits all-zero PCRs, and such a
    document cannot be used for cryptographic attestation.

    It is the most plausible way a false claim would actually happen — someone
    runs `nitro-cli run-enclave --debug-mode` to get it working, sees a real
    document with real structure, and ships. Rejected here rather than left to
    a verifier to remember.
    """
    install_verifier(_AlwaysAccepts())

    debug = _document(pcrs={"PCR0": "0" * 96, "PCR1": "0" * 96, "PCR2": "0" * 96})

    assert attestation_state(debug) is AttestationState.UNVERIFIABLE


def test_the_only_route_to_verified_is_a_real_document_a_verifier_accepted() -> None:
    install_verifier(_AlwaysAccepts())

    assert attestation_state(_document()) is AttestationState.VERIFIED


# --- Structural: no second route may appear -------------------------------


def test_verified_is_returned_from_exactly_one_function() -> None:
    """A future path that produced the state elsewhere would fail here.

    The behavioural tests above cover the routes that exist today. This covers
    the one that gets added next year by someone who has not read §7.
    """
    tree = ast.parse(MODULE.read_text())

    producers: set[str] = set()
    for function in ast.walk(tree):
        if not isinstance(function, ast.FunctionDef):
            continue
        for node in ast.walk(function):
            if not isinstance(node, ast.Attribute) or node.attr != "VERIFIED":
                continue
            if not (isinstance(node.value, ast.Name) and node.value.id == "AttestationState"):
                continue
            producers.add(function.name)

    # `verify` compares against it; `VerificationResult.verified` is the one
    # place the word is decided. Nothing else may name it.
    assert producers <= {"verify", "verified"}, (
        f"a new path can report an attested state: {sorted(producers)}"
    )


def test_no_setting_or_environment_variable_can_assert_attestation() -> None:
    """The state comes from a document, never from configuration."""
    source = MODULE.read_text()

    assert "os.environ" not in source
    assert "getenv" not in source
    assert "Settings" not in source


def test_attestation_state_takes_only_a_document() -> None:
    """No flag, no override, no `force=True` waiting to be discovered."""
    signature = inspect.signature(attestation_state)

    assert list(signature.parameters) == ["document"]


def test_no_verifier_ships_in_this_repository() -> None:
    """Honest by absence.

    A verifier written without an enclave to produce a real document would be
    tested only against inputs its author invented — a signature check that has
    never checked a signature. Its absence is the accurate state, and it is the
    reason `verify()` refuses everything.
    """
    implementations = [
        name
        for name, value in vars(attestation).items()
        if isinstance(value, type)
        and hasattr(value, "verify")
        and name != "AttestationVerifier"
    ]

    assert implementations == []


# --- The executor half ----------------------------------------------------


def test_the_confidential_executor_refuses_rather_than_falling_back(
    tmp_path: Path,
) -> None:
    """A silent downgrade is the dangerous failure.

    A deployment that asked for confidential execution and quietly received
    process isolation would believe something untrue about where its credentials
    are used, with no way to notice.
    """
    from backend.observability.execution_audit import NullExecutionAudit
    from backend.shared.execution import (
        ConfidentialExecutionProvider,
        NitroEnclaveExecutor,
        select_executor,
    )

    executor = select_executor(
        tmp_path, audit=NullExecutionAudit(), confidential=True
    )

    assert isinstance(executor, NitroEnclaveExecutor)
    assert isinstance(executor, ConfidentialExecutionProvider)


async def test_the_confidential_executor_cannot_attest(tmp_path: Path) -> None:
    from backend.observability.execution_audit import NullExecutionAudit
    from backend.shared.execution import CommandSpec, EnclaveUnavailable, NitroEnclaveExecutor

    executor = NitroEnclaveExecutor(audit=NullExecutionAudit())

    with pytest.raises(AttestationUnavailable):
        await executor.attest()

    with pytest.raises(EnclaveUnavailable):
        await executor.run(
            CommandSpec(
                argv=["git", "status"],
                cwd=tmp_path,
                timeout_seconds=5,
                env={"PATH": "/usr/bin"},
                max_output_bytes=1024,
            )
        )


def test_the_development_executor_is_still_fully_functional_and_not_confidential(
    tmp_path: Path,
) -> None:
    """C9-03's other half: the abstraction must not break what works."""
    from backend.observability.execution_audit import NullExecutionAudit
    from backend.shared.execution import (
        ConfidentialExecutionProvider,
        DevelopmentIsolatedExecutor,
        active_executor_name,
        select_executor,
    )

    executor = select_executor(tmp_path, audit=NullExecutionAudit())

    assert isinstance(executor, DevelopmentIsolatedExecutor)
    # It cannot attest, so it must not satisfy the confidential protocol —
    # otherwise a caller could ask it for proof it cannot give.
    assert not isinstance(executor, ConfidentialExecutionProvider)
    assert active_executor_name(executor) == "DevelopmentIsolatedExecutor"


def test_the_posture_surface_never_says_verified_without_a_document() -> None:
    """The row a person actually reads."""
    from backend.api.routers.security import _attestation_label

    assert _attestation_label("not_configured") == "Not Configured"
    assert _attestation_label("pending") == "Not Verified"
    assert _attestation_label("unverifiable") == "Verification Failed"
    assert _attestation_label("verified") == "Verified"
    # Anything unrecognised falls back to the weakest claim, not the strongest.
    assert _attestation_label("something new") == "Not Configured"


def test_nothing_anywhere_claims_attestation_in_words() -> None:
    """§7 forbids the claim, not just the state.

    A hardcoded "TEE Verified" in a component would satisfy every test above and
    still be the exact lie the rule exists to prevent.
    """
    for root in (Path("backend"), Path("apps/web/components"), Path("apps/web/app")):
        for path in root.rglob("*"):
            if path.suffix not in {".py", ".tsx", ".ts"} or not path.is_file():
                continue
            if path.name in {"attestation.py", "test_attestation_honesty.py"}:
                continue
            text = path.read_text(errors="replace").lower()
            for claim in CLAIMS:
                assert claim not in text, f"{path} claims attestation: {claim!r}"
